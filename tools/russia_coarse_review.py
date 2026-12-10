#!/usr/bin/env python3
"""Independent large-catchment check of a national baseline rank sample."""
import argparse
from collections import Counter, defaultdict
from math import floor
import json
from pathlib import Path
import subprocess

from osgeo import ogr
from coarse_basin import prepare
from compare_basin_scales import Segment, match, probe, relation, transform, values


def controls(report, names):
    wanted = {name.casefold() for name in names}
    result = []
    for f in json.loads(report.read_text(encoding="utf-8"))["features"]:
        p = f["properties"]
        name = p["upstream"]["name"] or p["downstream"]["name"] or ""
        if name.strip().casefold() in wanted:
            result.append(f)
    if {((f["properties"]["upstream"]["name"] or f["properties"]["downstream"]["name"])
         .strip().casefold()) for f in result} != wanted:
        raise ValueError("Не все выбранные реки найдены в отчёте первого прохода")
    return result


def outlet_for(network, seeds):
    def trace(seed):
        seen = set()
        current = seed
        while current:
            if current in seen or current not in network:
                raise ValueError(f"Цикл или отсутствующий NEXT_DOWN от {seed}: {current}")
            seen.add(current)
            lower = network[current]
            if not lower:
                return current
            current = lower
    roots = {trace(seed) for seed in seeds}
    if len(roots) != 1:
        raise ValueError(f"Выбранные точки не сходятся к одному выходу: {sorted(roots)}")
    return roots.pop()


def choose_hydro(paths, seeds):
    matches = []
    for path in paths:
        db = ogr.Open(str(path), 0)
        if db is None or db.GetLayerCount() != 1:
            raise ValueError(f"Ожидается один слой HydroBASINS: {path}")
        layer = db.GetLayer(0)
        if not {"HYBAS_ID", "NEXT_DOWN"} <= {f.GetName() for f in layer.schema}:
            raise ValueError(f"Нет HYBAS_ID или NEXT_DOWN: {path}")
        data = {int(f["HYBAS_ID"]): int(f["NEXT_DOWN"] or 0) for f in layer}
        if seeds <= data.keys():
            matches.append((path, data))
    if len(matches) != 1:
        raise ValueError("Все контрольные суббассейны должны быть в одном входном слое")
    hydro, data = matches[0]
    return hydro, outlet_for(data, seeds)


def compare(fine_path, coarse_path, points, epsg):
    db = ogr.Open(str(coarse_path), 0)
    fine_db = ogr.Open(str(fine_path), 0)
    layer = db.GetLayerByName("osm_segments") if db else None
    fine = fine_db.GetLayerByName("osm_segments") if fine_db else None
    if layer is None or fine is None:
        raise ValueError("Ожидаются оба ранговых слоя osm_segments")
    def code(point):
        if epsg is not None:
            return epsg
        lon = point["geometry"]["coordinates"][0]
        return 32600 + max(1, min(60, floor((lon + 180) / 6) + 1))

    wanted = defaultdict(set)
    for point in points:
        key = str(point["properties"]["osm_way_id"])
        if not key.isascii() or not key.isdecimal():
            raise ValueError(f"Недопустимый ID OSM: {key}")
        wanted[key].add(code(point))
    zones = {zone for ids in wanted.values() for zone in ids}
    coarse_tx = {zone: transform(layer, zone) for zone in zones}
    fine_tx = {zone: transform(fine, zone) for zone in zones}
    ways = defaultdict(list)
    ids = ", ".join(f"'{key}'" for key in sorted(wanted))
    if layer.SetAttributeFilter(f"osm_id IN ({ids})") != ogr.OGRERR_NONE:
        raise ValueError("Не удалось отфильтровать контрольные OSM way")
    for f in layer:
        key = str(f["osm_id"])
        if key not in wanted or f["river_index"] is None or f["upstream_unique_km"] is None:
            continue
        geom = f.GetGeometryRef()
        if geom is None or geom.IsEmpty():
            continue
        for zone in wanted[key]:
            shape = geom.Clone()
            shape.Transform(coarse_tx[zone])
            ways[key, zone].append(Segment(f.GetFID(), f["node_from"], f["node_to"], shape,
                                         f["river_index"], f["upstream_unique_km"],
                                         f["rank_status"], f["braid_id"]))
    counts, result = Counter(), []
    for f in points:
        p = f["properties"]
        up, down = p["upstream"], p["downstream"]
        key = str(p["osm_way_id"])
        a0, b0 = fine.GetFeature(up["fid"]), fine.GetFeature(down["fid"])
        if not all(v is not None and str(v["osm_id"]) == key for v in (a0, b0)):
            raise ValueError(f"Контрольный FID не совпадает с исходным OSM way {key}")
        zone = code(f)
        a, err_a = match(probe(a0, fine_tx[zone], False), ways[key, zone])
        b, err_b = match(probe(b0, fine_tx[zone], True), ways[key, zone])
        status = err_a or err_b or relation(a, b)
        counts[status] += 1
        props = {**p, "basin_scale_check": status,
                 "coarse_upstream": values(a) if a else None,
                 "coarse_downstream": values(b) if b else None}
        result.append({**f, "properties": props})
    return {"type": "FeatureCollection", "summary": dict(counts), "features": result}


def main():
    ogr.UseExceptions()
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--sample", required=True, type=Path)
    p.add_argument("--river", action="append", help="Если не указано, сверить все точки отчёта")
    ops = p.add_subparsers(dest="mode", required=True)
    prep = ops.add_parser("prepare")
    prep.add_argument("raw", type=Path)
    prep.add_argument("output", type=Path)
    prep.add_argument("--hydro", action="append", type=Path, required=True)
    check = ops.add_parser("compare")
    check.add_argument("fine", type=Path)
    check.add_argument("coarse", type=Path)
    check.add_argument("output", type=Path)
    check.add_argument("--epsg", type=int, help="По умолчанию северная зона UTM по долготе точки")
    args = p.parse_args()
    try:
        points = (controls(args.sample, args.river) if args.river else
                  json.loads(args.sample.read_text(encoding="utf-8"))["features"])
        if not 1 <= len(points) <= 10:
            raise ValueError("В отчёте должно быть от 1 до 10 точек")
        if args.mode == "prepare":
            seeds = {int(f["properties"][side]["basin"]) for f in points
                     for side in ("upstream", "downstream")}
            if 0 in seeds:
                raise ValueError("Нельзя использовать необозначенный суббассейн")
            hydro, outlet = choose_hydro(args.hydro, seeds)
            print(f"HydroBASINS: {hydro.name}; общий выход: {outlet}", flush=True)
            prepare(hydro, args.raw, args.output, "Крупный водосбор", outlet)
        else:
            report = compare(args.fine, args.coarse, points, args.epsg)
            with args.output.open("x", encoding="utf-8") as file:
                json.dump(report, file, ensure_ascii=False, indent=2)
                file.write("\n")
            for f in report["features"]:
                v = f["properties"]
                a, b = v["coarse_upstream"], v["coarse_downstream"]
                print(f'{v["upstream"]["name"] or v["downstream"]["name"] or v["osm_way_id"]}: L08 {v["upstream"]["rank"]} → '
                      f'{v["downstream"]["rank"]}; крупный {a["rank"] if a else "?"} → '
                      f'{b["rank"] if b else "?"}; {v["basin_scale_check"]}')
            print(f'Отчёт: {args.output}')
    except (OSError, RuntimeError, ValueError, subprocess.CalledProcessError) as err:
        p.exit(1, f"Независимая сверка остановлена: {err}\n")


if __name__ == "__main__":
    main()
