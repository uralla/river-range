#!/usr/bin/env python3
"""Add diagnostic basin and settlement tiles to an existing rank comparison."""
import argparse
import fcntl
from functools import lru_cache
from heapq import heapify, heappop, heappush
import json
from pathlib import Path
import subprocess
import tempfile
import zipfile

from osgeo import gdal, ogr, osr
from places import load
from publish_viewer import FILES, stage_viewer, publish_viewer

MAXZOOM = 8
MINZOOM = 5
BOUNDS = (-180, 41, 180, 82)
LAYERS = {"macro": 5, "sub": 6}
PLACE_ZOOMS = (5, 6, 7, 8, 9, 10, 11, 12)


# Distances are compared on the translucent colors actually seen over a neutral
# relief background. Keep the macro layer's palette and tones independent.
SUB_PALETTE = ("#4d8a33", "#a04d9e", "#c06b2a", "#377ead",
               "#daac25", "#158b82", "#8759b7", "#d65a6d")
SUB_OPACITY = .47


def oklab(color):
    def linear(channel):
        v = (int(channel, 16) * SUB_OPACITY + 222 * (1-SUB_OPACITY)) / 255
        return v / 12.92 if v <= .04045 else ((v + .055) / 1.055) ** 2.4

    r, g, b = (linear(color[i:i+2]) for i in (1, 3, 5))
    l = (.4122214708*r + .5363325363*g + .0514459929*b) ** (1/3)
    m = (.2119034982*r + .6806995451*g + .1073969566*b) ** (1/3)
    s = (.0883024619*r + .2817188376*g + .6299787005*b) ** (1/3)
    return (.2104542553*l + .7936177850*m - .0040720468*s,
            1.9779984951*l - 2.4285922050*m + .4505937099*s,
            .0259040371*l + .7827717662*m - .8086757660*s)


def color_neighbors(graph):
    labs = list(map(oklab, SUB_PALETTE))
    distances = [[round(sum((x-y)**2 for x, y in zip(a, b)), 12) for b in labs] for a in labs]
    tones = range(len(labs))
    colors = {}
    seen = {key: set() for key in graph}
    heap = [(0, -len(ns), key) for key, ns in graph.items()]
    heapify(heap)

    def preference(tone, used):
        return tuple(sorted(distances[tone][n] for n in used))

    while heap:
        sat, degree, key = heappop(heap)
        if key in colors or -sat != len(seen[key]):
            continue
        available = [tone for tone in tones if tone not in seen[key]]
        if not available:
            raise ValueError(f"Недостаточно цветов для соседей суббассейна {key}")
        tone = max(available, key=lambda x: (preference(x, seen[key]), -x))
        colors[key] = tone
        for other in graph[key]:
            if other not in colors and tone not in seen[other]:
                seen[other].add(tone)
                heappush(heap, (-len(seen[other]), -len(graph[other]), other))

    # Improve the weakest contrasts after both ends of each edge are known.
    order = sorted(graph, key=lambda key: (-len(graph[key]), key))
    for _ in range(3):
        changed = False
        for key in order:
            used = [colors[n] for n in graph[key]]
            current = colors[key]
            best = max((x for x in tones if x not in used),
                       key=lambda x: (preference(x, used), x == current, -x))
            if best != current:
                colors[key] = best
                changed = True
        if not changed:
            break
    if any(colors[key] == colors[n] for key, ns in graph.items() for n in ns):
        raise ValueError("Соседним суббассейнам назначен одинаковый цвет")
    return colors


def has_segment(geometry):
    if geometry is None or geometry.IsEmpty():
        return False
    kind = ogr.GT_Flatten(geometry.GetGeometryType())
    if kind in (ogr.wkbLineString, ogr.wkbMultiLineString):
        return geometry.Length() > 0
    return kind == ogr.wkbGeometryCollection and any(
        has_segment(geometry.GetGeometryRef(i)) for i in range(geometry.GetGeometryCount())
    )


def shared_edges(layer):
    # Work on full source boundaries once, before clipping/simplifying tiles.
    rows = {f.GetFID(): (f["id"], f.GetGeometryRef().GetEnvelope()) for f in layer}
    graph = {key: set() for key, _ in rows.values()}

    @lru_cache(maxsize=1024)
    def boundary(fid):
        feature = layer.GetFeature(fid)
        return feature.GetGeometryRef().Boundary()

    try:
        for index, (fid, (key, (xmin, xmax, ymin, ymax))) in enumerate(sorted(rows.items()), 1):
            layer.SetSpatialFilterRect(xmin, ymin, xmax, ymax)
            candidates = [other.GetFID() for other in layer if other.GetFID() > fid]
            left = boundary(fid)
            for other_fid in candidates:
                right = boundary(other_fid)
                if has_segment(left.Intersection(right)):
                    neighbor = rows[other_fid][0]
                    graph[key].add(neighbor)
                    graph[neighbor].add(key)
            if index % 5000 == 0:
                print(f"Общие границы суббассейнов: {index}/{len(rows)}", flush=True)
    finally:
        layer.SetSpatialFilter(None)
    return graph


def color_subbasins(layer):
    graph = shared_edges(layer)
    colors = color_neighbors(graph)
    ids = [f.GetFID() for f in layer]
    layer.StartTransaction()
    for fid in ids:
        feature = layer.GetFeature(fid)
        feature["tone"] = colors[feature["id"]]
        layer.SetFeature(feature)
    layer.CommitTransaction()
    print(f"Суббассейны: {len(graph)}; общих границ: {sum(map(len, graph.values())) // 2}; совпадений цвета: 0",
          flush=True)


def projection():
    wgs = osr.SpatialReference()
    wgs.ImportFromEPSG(4326)
    wgs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    return wgs


def add_basins(db, macro, sub, seam=None):
    for mode, paths in (("macro", [macro]), ("sub", sub)):
        dest = db.CreateLayer(mode, projection(), ogr.wkbMultiPolygon)
        dest.CreateField(ogr.FieldDefn("id", ogr.OFTString))
        dest.CreateField(ogr.FieldDefn("tone", ogr.OFTInteger))
        seen = set()
        dest.StartTransaction()
        for path in paths:
            src = ogr.Open(str(path))
            if src is None or src.GetLayerCount() != 1:
                raise ValueError(f"Нужен однослойный файл водосборов: {path}")
            layer = src.GetLayer()
            srs = layer.GetSpatialRef()
            if srs:
                srs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
            if not srs or not srs.IsSame(projection()) or layer.FindFieldIndex("HYBAS_ID", 1) < 0:
                raise ValueError(f"Нужны HYBAS_ID и EPSG:4326: {path}")
            layer.SetSpatialFilterRect(*BOUNDS)
            for record in layer:
                ident = int(record["HYBAS_ID"])
                if ident in seen:
                    raise ValueError(f"Повтор HYBAS_ID {ident}: {path}")
                shape = record.GetGeometryRef()
                if shape is None or shape.IsEmpty():
                    continue
                if ogr.GT_Flatten(shape.GetGeometryType()) not in (ogr.wkbPolygon, ogr.wkbMultiPolygon):
                    raise ValueError(f"Ожидался полигон: {path}, {ident}")
                feature = ogr.Feature(dest.GetLayerDefn())
                feature["id"] = str(ident)
                feature["tone"] = (ident ^ (ident >> 9) ^ (ident >> 17)) % 8
                feature.SetGeometry(ogr.ForceToMultiPolygon(shape.Clone()))
                dest.CreateFeature(feature)
                seen.add(ident)
        dest.CommitTransaction()
        if not seen:
            raise ValueError(f"Нет границ для слоя {mode}")
        if seam is not None:
            from seam_context import stitch
            seam[mode] = stitch(db, dest, mode, seam["links"], shared_edges(dest), color_neighbors)
        elif mode == "sub":
            color_subbasins(dest)
        print(f"{mode}: {len(seen)} бассейнов", flush=True)


def add_places(db, places):
    if not places:
        raise ValueError("Нет населённых пунктов")
    layers = {}
    for zoom in PLACE_ZOOMS:
        layer = db.CreateLayer(f"p{zoom}", projection(), ogr.wkbPoint)
        for key, kind in (("name", ogr.OFTString), ("size", ogr.OFTString), ("priority", ogr.OFTInteger)):
            layer.CreateField(ogr.FieldDefn(key, kind))
        layers[zoom] = layer
    db.StartTransaction()
    counts = dict.fromkeys(PLACE_ZOOMS, 0)
    for name, lon, lat, size, zoom, pop in places:
        layer = layers[zoom]
        item = ogr.Feature(layer.GetLayerDefn())
        point = ogr.Geometry(ogr.wkbPoint)
        point.AddPoint_2D(lon, lat)
        item.SetGeometry(point)
        item["name"], item["size"], item["priority"] = name, size, zoom * 10_000_000 - pop
        layer.CreateFeature(item)
        counts[zoom] += 1
    db.CommitTransaction()
    return [zoom for zoom, count in counts.items() if count]


def publish(root, macro, sub, cache, previews=(), *, seam=None):
    gdal.UseExceptions()
    ogr.UseExceptions()
    osr.UseExceptions()
    root = root.resolve(strict=True)
    previews = tuple(dict.fromkeys(p.resolve(strict=True) for p in previews))
    for preview in previews:
        ready = json.loads((preview / "current.json").read_text())
        if preview == root or not ready.get("basin_clip") or not (preview / "assets/maplibre-gl.js").is_file():
            raise ValueError(f"Не готов предпросмотр бассейна: {preview}")
    with (root.parent / (root.name + ".build.lock")).open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        current = json.loads((root / "current.json").read_text())
        if (current.get("audit_kind") != "rank-comparison" and not (seam and current.get("basin_clip"))) or not (root / "assets/maplibre-gl.js").is_file():
            raise ValueError("Укажите каталог уже открывающейся карты сверки, не главную карту.")
        with tempfile.TemporaryDirectory(prefix=".qa-context-", dir=root.parent) as tmp:
            stage = Path(tmp)
            data = stage / "context.gpkg"
            db = ogr.GetDriverByName("GPKG").CreateDataSource(str(data))
            try:
                print("Подготавливаю границы из обоих расчётов…", flush=True)
                add_basins(db, macro, sub, seam)
                print("Подготавливаю населённые пункты GeoNames…", flush=True)
                cache.mkdir(parents=True, exist_ok=True)
                places = load(cache, False, bounds=BOUNDS, countries=("RU", "KZ"))
                zooms = add_places(db, places)
            finally:
                db = None
            print(f"Ориентиров: {len(places)}. Строю только тайлы границ и городов…", flush=True)
            tiles = stage / "tiles"
            config = {name: {"minzoom": zoom} for name, zoom in LAYERS.items()}
            if seam:
                config.update({name+"_border": {"minzoom": z} for name,z in LAYERS.items()})
            config.update({f"p{zoom}": {"minzoom": min(zoom, MAXZOOM)} for zoom in zooms})
            subprocess.run(["ogr2ogr", "-f", "MVT", str(tiles), str(data), *config,
                            "-spat", *map(str, BOUNDS), "-dsco", "FORMAT=DIRECTORY",
                            "-dsco", "TILE_EXTENSION=mvt", "-dsco", "COMPRESS=NO",
                            "-dsco", f"MINZOOM={MINZOOM}", "-dsco", f"MAXZOOM={MAXZOOM}",
                            "-dsco", "SIMPLIFICATION=1", "-dsco", "SIMPLIFICATION_MAX_ZOOM=0",
                            "-dsco", "MAX_SIZE=2097152", "-dsco", "MAX_FEATURES=200000",
                            "-dsco", "CONF=" + json.dumps(config)], check=True)
            meta = json.loads((tiles / "metadata.json").read_text())
            available = {x["id"] for x in json.loads(meta["json"])["vector_layers"]}
            if set(config) - available or not next(tiles.glob(f"{MAXZOOM}/*/*.mvt"), None):
                raise ValueError("В тайлах отсутствует один из слоёв контекста.")
            release = "ctx-" + stage.name.rsplit("-", 1)[1].lower().replace("_", "x")
            versioned = root / release
            (tiles / "metadata.json").unlink()  # No local paths in the HTTP output.
            stage_viewer(stage)
            manifest = stage / "qa-context.json"
            manifest.write_text(json.dumps({"seamBorders": bool(seam), "release": release, "maxzoom": MAXZOOM, "placeZooms": zooms,
                                            "subbasinPalette": SUB_PALETTE, "subbasinOpacity": SUB_OPACITY}) + "\n")
            tiles.rename(versioned)
            # Local previews may already share the old manifest by symlink, so link the new data first.
            for preview in previews:
                (preview / release).symlink_to(versioned, target_is_directory=True)
            for name in (*FILES[:-1], manifest.name, FILES[-1]):
                (stage / name).replace(root / name)
    for preview in previews:
        with tempfile.TemporaryDirectory(prefix=".qa-context-link-", dir=preview.parent) as tmp:
            link = Path(tmp) / "qa-context.json"
            link.symlink_to(root / link.name)
            link.replace(preview / link.name)
        publish_viewer(preview)
    print("Границы и населённые пункты опубликованы. Речные тайлы не менялись.", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--macro", type=Path, required=True)
    parser.add_argument("--sub", type=Path, nargs="+", required=True)
    parser.add_argument("--places-cache", type=Path, required=True)
    parser.add_argument("--also-root", action="append", type=Path, default=[], help="Подключить те же слои в готовом предпросмотре бассейна")
    args = parser.parse_args()
    try:
        publish(args.root, args.macro, args.sub, args.places_cache, args.also_root)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError, zipfile.BadZipFile) as error:
        parser.exit(1, f"Слои карты не опубликованы: {error}\n")


if __name__ == "__main__":
    main()
