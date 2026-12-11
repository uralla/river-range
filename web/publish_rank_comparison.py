#!/usr/bin/env python3
"""Publish a separate map for a completed national rank comparison."""
import argparse
import fcntl
import json
import math
from pathlib import Path
import re
import subprocess
import sys
import tempfile

from osgeo import ogr, osr

HERE = Path(__file__).resolve().parent
RANKED = Path("01-ranked/01-ranked.gpkg")
LAYER = "osm_segments"


def rectangles(report):
    features = report.get("features", [])
    if report.get("type") != "FeatureCollection" or not 1 <= len(features) <= 10:
        raise ValueError("Нужен compare.geojson с 1–10 точками.")
    for f in features:
        geom = f["geometry"]
        lon, lat = geom["coordinates"]
        if geom["type"] != "Point" or not -180 <= lon <= 180 or not -85 <= lat <= 85:
            raise ValueError("Точка вне допустимого охвата карты.")
        dy = .14
        dx = dy / max(.25, math.cos(math.radians(lat)))
        south, north = max(-85.05, lat-dy), min(85.05, lat+dy)
        west, east = lon-dx, lon+dx
        yield max(-180, west), south, min(180, east), north
        if west < -180:
            yield west+360, south, 180, north
        if east > 180:
            yield -180, south, east-360, north


def windows_geometry(boxes):
    merged = None
    for w, s, e, n in boxes:
        geom = ogr.CreateGeometryFromWkt(f"POLYGON (({w} {s},{e} {s},{e} {n},{w} {n},{w} {s}))")
        merged = geom if merged is None else merged.Union(geom)
    return merged


def lines(geom):
    kind = ogr.GT_Flatten(geom.GetGeometryType())
    if kind == ogr.wkbLineString and not geom.IsEmpty():
        yield geom
    elif kind in (ogr.wkbGeometryCollection, ogr.wkbMultiLineString):
        for i in range(geom.GetGeometryCount()):
            yield from lines(geom.GetGeometryRef(i))


def crop(source, target, boxes):
    db = ogr.Open(str(source))
    layer = db.GetLayerByName(LAYER) if db else None
    if layer is None:
        raise ValueError(f"Нет слоя {LAYER}: {source}")
    ref = layer.GetSpatialRef().Clone()
    ref.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    wgs = osr.SpatialReference()
    wgs.ImportFromEPSG(4326)
    wgs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    identical = bool(wgs.IsSame(ref))
    backward = None if identical else osr.CoordinateTransformation(wgs, ref)
    forward = None if identical else osr.CoordinateTransformation(ref, wgs)
    mask = windows_geometry(boxes)
    ds = ogr.GetDriverByName("GPKG").CreateDataSource(str(target))
    out = ds.CreateLayer(LAYER, wgs, ogr.wkbMultiLineString)
    for field in layer.schema:
        out.CreateField(field)
    seen = set()
    skipped_wrap = 0
    ds.StartTransaction()
    for box in boxes:
        layer.SetSpatialFilterRect(*(box if identical else backward.TransformBounds(*box, 21)))
        for row in layer:
            fid = row.GetFID()
            if fid in seen:
                continue
            seen.add(fid)
            g = row.GetGeometryRef()
            if g is None or g.IsEmpty():
                continue
            g = g.Clone()
            if forward is not None:
                g.Transform(forward)
            w, e, _, _ = g.GetEnvelope()
            if e - w > 180:
                skipped_wrap += 1
                continue
            clipped = g.Intersection(mask)
            if clipped is None:
                continue
            multi = ogr.Geometry(ogr.wkbMultiLineString)
            for part in lines(clipped):
                multi.AddGeometry(part)
            if multi.IsEmpty():
                continue
            item = ogr.Feature(out.GetLayerDefn())
            item.SetFrom(row)
            item.SetGeometry(multi)
            out.CreateFeature(item)
    ds.CommitTransaction()
    count = out.GetFeatureCount()
    out = ds = None
    if not count:
        raise ValueError(f"Нет речных линий вокруг точек: {source}")
    print(f"{target.stem}: {count} участков в окнах проверки", flush=True)
    if skipped_wrap:
        print(f"Пропущено линий с пересечением антимеридиана: {skipped_wrap}", flush=True)


def publish(run, root, slug, full=False):
    ogr.UseExceptions()
    report = run / "compare.geojson"
    if report.stat().st_size > 16 * 1024 * 1024:
        raise ValueError("Отчёт больше 16 МиБ.")
    boxes = list(rectangles(json.loads(report.read_text(encoding="utf-8"))))
    root = root.resolve(strict=True)
    if not (root / "current.json").is_file():
        raise ValueError("Не найден каталог действующей карты.")
    destination = root / slug
    with (root.parent / f".{slug}.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if destination.exists() or destination.is_symlink():
            raise ValueError(f"Просмотр уже существует: {destination}. Используйте другое имя.")
        with tempfile.TemporaryDirectory(prefix=f".{slug}-", dir=root.parent) as tmp:
            work = Path(tmp)
            cache = root.parent / "map-cache"
            if cache.is_dir():
                (work / "map-cache").symlink_to(cache.resolve(), target_is_directory=True)
            served = work / "public"
            for step in (("coarse",) if full else ("fine", "coarse")):
                ranked = run / step / RANKED
                if full:
                    print("Строю карту всего покрытия крупного расчёта, без обрезки вокруг точек.", flush=True)
                    source = ranked
                else:
                    source = work / f"{step}.gpkg"
                    print(f"Подготавливаю слой: {step}", flush=True)
                    crop(ranked, source, boxes)
                subprocess.run([sys.executable, "-u", str(HERE / "build.py"), str(source),
                                "--layer", LAYER, "--root", str(served), "--release", step,
                                "--rank-comparison", str(report), "--maxzoom", "12",
                                *(["--full-network"] if full else [])], check=True)
            served.rename(destination)
    print(f"Карта сверки готова: /{slug}/", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--slug", required=True)
    parser.add_argument("--full", action="store_true", help="Вся сеть крупного расчёта, без вырезок")
    args = parser.parse_args()
    if not re.fullmatch(r"qa-[a-z0-9][a-z0-9-]{0,50}", args.slug):
        parser.error("--slug должен начинаться с qa- и состоять из ASCII-букв, цифр и дефисов.")
    try:
        publish(args.run.resolve(strict=True), args.root, args.slug, full=args.full)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as err:
        parser.exit(1, f"Карта сверки не опубликована: {err}\n")


if __name__ == "__main__":
    main()
