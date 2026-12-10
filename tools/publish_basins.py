#!/usr/bin/env python3
"""Publish clipped HydroBASINS for the pilot, independently of river ranks and tiles."""
import argparse
from collections import defaultdict
import fcntl
import hashlib
import json
from pathlib import Path
import tempfile

from osgeo import gdal, ogr, osr
from display_basins import ANCHORS, SOURCE, group

BOUNDS = (50.2, 50.2, 64.45, 56.55)
MACRO = {"belaya": "#176b87", "kama": "#357858", "ural": "#925e35", "other": "#75838a"}
PALETTE = ("#9fbbdd", "#d9b795", "#a9c8a9", "#cbb4db",
           "#e1c98d", "#a0c9cc", "#dfb3b0", "#b9c68a")


def polygon_parts(geometry):
    gtype = ogr.GT_Flatten(geometry.GetGeometryType())
    if gtype == ogr.wkbPolygon and not geometry.IsEmpty() and geometry.GetArea() > 0:
        yield geometry
    elif gtype in (ogr.wkbGeometryCollection, ogr.wkbMultiPolygon):
        for part in geometry:
            yield from polygon_parts(part)


def adjacency(polygons):
    order = sorted(polygons)
    borders = {key: polygons[key].Boundary() for key in order}
    env = {key: polygons[key].GetEnvelope() for key in order}
    neighbors = {key: set() for key in order}
    for i, a in enumerate(order):
        ax0, ax1, ay0, ay1 = env[a]
        for b in order[i+1:]:
            bx0, bx1, by0, by1 = env[b]
            if ax0 > bx1 or ax1 < bx0 or ay0 > by1 or ay1 < by0:
                continue
            if not borders[a].Intersects(borders[b]):
                continue
            shared = borders[a].Intersection(borders[b])
            if shared.GetDimension() == 1 and shared.Length() > .00001:
                neighbors[a].add(b)
                neighbors[b].add(a)
    return neighbors


def colour(neighbors):
    result = {}
    pending = set(neighbors)
    while pending:
        def priority(key):
            return len({result[n] for n in neighbors[key] if n in result}), len(neighbors[key]), -key
        key = max(pending, key=priority)
        occupied = {result[n] for n in neighbors[key] if n in result}
        result[key] = next(c for c in PALETTE if c not in occupied)
        pending.remove(key)
    return result


def overlay(path):
    ogr.UseExceptions()
    ds = ogr.Open(str(path), 0)
    if ds is None or ds.GetLayerCount() != 1:
        raise ValueError("Нужен однослойный HydroBASINS Europe v1c, уровень 08")
    layer = ds.GetLayer(0)
    srs = layer.GetSpatialRef()
    if not srs or srs.GetAuthorityCode(None) != "4326":
        raise ValueError("Нужны границы HydroBASINS в EPSG:4326")
    nxt = {int(f["HYBAS_ID"]): int(f["NEXT_DOWN"]) for f in layer}
    if not set(ANCHORS.values()) <= nxt.keys():
        raise ValueError("Не совпадают контрольные ID HydroBASINS Europe v1c level 08")
    w, s, e, n = BOUNDS
    clip = ogr.CreateGeometryFromWkt(f"POLYGON (({w} {s},{e} {s},{e} {n},{w} {n},{w} {s}))")
    layer.SetSpatialFilterRect(*BOUNDS)
    pieces, groups = {}, {}
    batches = defaultdict(lambda: ogr.Geometry(ogr.wkbMultiPolygon))
    for f in layer:
        key = int(f["HYBAS_ID"])
        source = f.GetGeometryRef()
        geom = source.Intersection(clip)
        item = ogr.Geometry(ogr.wkbMultiPolygon)
        label = group(nxt, key) or "other"
        for p in polygon_parts(geom):
            item.AddGeometry(p)
            batches[label].AddGeometry(p)
        if not item.IsEmpty():
            pieces[key] = item
            groups[key] = label
    if not set(ANCHORS).issubset(batches):
        raise ValueError("Не найдены все крупные бассейны пилота")
    shades = colour(adjacency(pieces))
    sub = [(pieces[key], shades[key]) for key in sorted(pieces)]
    macro = {}
    for key, batch in sorted(batches.items()):
        merged = batch.UnionCascaded()
        if merged.IsEmpty() or not merged.IsValid():
            raise ValueError(f"Не удалось собрать внешний контур: {key}")
        macro[key] = merged
    return macro, sub


def rasterize(shapes, path):
    gdal.UseExceptions()
    wgs = osr.SpatialReference()
    wgs.ImportFromEPSG(4326)
    wgs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    mercator = osr.SpatialReference()
    mercator.ImportFromEPSG(3857)
    mercator.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    transform = osr.CoordinateTransformation(wgs, mercator)
    w, s, e, n = BOUNDS
    minx, miny, _ = transform.TransformPoint(w,s)
    maxx, maxy, _ = transform.TransformPoint(e,n)
    width = 3072
    height = round(width * (maxy-miny)/(maxx-minx))
    mem = gdal.GetDriverByName("MEM").Create("", width, height, 1, gdal.GDT_Byte)
    mem.SetGeoTransform((minx, (maxx-minx)/width, 0, maxy, 0, -(maxy-miny)/height))
    mem.SetProjection(mercator.ExportToWkt())
    vector = ogr.GetDriverByName("Memory").CreateDataSource("")
    layer = vector.CreateLayer("basins", mercator)
    layer.CreateField(ogr.FieldDefn("palette", ogr.OFTInteger))
    colors = sorted({color for _, color in shapes})
    codes = {c: i for i,c in enumerate(colors, 1)}
    palette = gdal.ColorTable()
    palette.SetColorEntry(0, (0,0,0,0))
    for color, code in codes.items():
        rgb = tuple(int(color[i:i+2],16) for i in (1,3,5))
        palette.SetColorEntry(code, (*rgb,255))
    for geometry, color in shapes:
        shape = geometry.Clone()
        shape.Transform(transform)
        f = ogr.Feature(layer.GetLayerDefn())
        f.SetField("palette", codes[color])
        f.SetGeometry(shape)
        layer.CreateFeature(f)
    band = mem.GetRasterBand(1)
    band.SetRasterColorTable(palette)
    band.SetRasterColorInterpretation(gdal.GCI_PaletteIndex)
    band.SetNoDataValue(0)
    if gdal.RasterizeLayer(mem, [1], layer, options=["ATTRIBUTE=palette"]) != 0:
        raise ValueError("Не удалось отрисовать водоразделы")
    gdal.GetDriverByName("PNG").CreateCopy(str(path), mem, options=["ZLEVEL=8"]).FlushCache()


def publish(root, macro, sub):
    root = root.resolve()
    with (root.parent / (root.name + ".build.lock")).open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if not (root / "current.json").is_file():
            raise ValueError("Сначала соберите хотя бы один речной выпуск")
        with tempfile.TemporaryDirectory(prefix=".map-basins-", dir=root.parent) as tmp:
            directory = Path(tmp)
            images = {}
            for mode, shapes in (("macro", [(geo, MACRO[key]) for key,geo in macro.items()]), ("sub", sub)):
                candidate = directory / (mode + ".png")
                rasterize(shapes, candidate)
                data = candidate.read_bytes()
                ident = hashlib.sha256(data).hexdigest()[:16]
                images[mode] = f"basins-{mode}-{ident}.png"
                candidate.replace(root / images[mode])
            w,s,e,n = BOUNDS
            metadata = {"source": SOURCE, "groups": sorted(macro), "images": images,
                        "coordinates": [[w,n],[e,n],[e,s],[w,s]]}
            candidate = directory / "basin-overlay.json"
            candidate.write_text(json.dumps(metadata, ensure_ascii=False) + "\n", encoding="utf-8")
            candidate.replace(root / candidate.name)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("hydrobasins", type=Path)
    parser.add_argument("--root", type=Path, required=True)
    args = parser.parse_args()
    try:
        macro, sub = overlay(args.hydrobasins)
        publish(args.root, macro, sub)
    except (OSError, ValueError, RuntimeError, StopIteration) as error:
        parser.exit(1, f"Границы не опубликованы: {error}\n")
    print("Суббассейнов:", len(sub))


if __name__ == "__main__":
    main()
