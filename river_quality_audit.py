#!/usr/bin/env python3
"""Read-only quality pass for a South Ural pilot GeoPackage (system GDAL Python)."""
import argparse
from collections import Counter, defaultdict
from dataclasses import dataclass
import json
import math
from pathlib import Path

from osgeo import ogr


@dataclass
class Edge:
    fid: int
    name: str
    way: str
    basin: str
    kind: str
    rank: int
    length: float
    start: int
    end: int
    points: list


def lines(geom):
    if geom is None or geom.IsEmpty():
        return []
    kind = ogr.GT_Flatten(geom.GetGeometryType())
    if kind == ogr.wkbLineString:
        return [[tuple(p[:2]) for p in geom.GetPoints()]]
    if kind == ogr.wkbMultiLineString:
        return [v for i in range(geom.GetGeometryCount())
                for v in lines(geom.GetGeometryRef(i))]
    return []


def location(line, point):
    """Unique position on a raw way, with only rounding-scale tolerance."""
    x, y = point
    hits = set()
    for i, ((ax, ay), (bx, by)) in enumerate(zip(line, line[1:])):
        dx, dy = bx - ax, by - ay
        size = dx * dx + dy * dy
        if not size:
            continue
        if x < min(ax, bx) - 1e-8 or x > max(ax, bx) + 1e-8:
            continue
        if y < min(ay, by) - 1e-8 or y > max(ay, by) + 1e-8:
            continue
        t = min(1., max(0., ((x-ax)*dx + (y-ay)*dy) / size))
        if math.hypot(ax+t*dx-x, ay+t*dy-y) <= 1e-8:
            hits.add(round(i+t, 7))
    return next(iter(hits)) if len(hits) == 1 else None


def proves_direction(line, upstream, downstream, point):
    values = [location(line, p) for p in (upstream, point, downstream)]
    return None not in values and values[0] < values[1] < values[2]


def info(edge):
    return {"fid": edge.fid, "name": edge.name, "osm_way_id": edge.way,
            "basin_id": edge.basin, "rank": edge.rank, "network_km": edge.length}


def run(file):
    ogr.UseExceptions()
    db = ogr.Open(str(file), 0)
    ranked, raw = db.GetLayerByName("ranked_baseline"), db.GetLayerByName("waterways")
    if any(v is None or v.GetSpatialRef() is None or
           v.GetSpatialRef().GetAuthorityCode(None) != "4326" for v in (ranked, raw)):
        raise ValueError("Нужны слои ranked_baseline и waterways в EPSG:4326")
    by_cut = defaultdict(lambda: ([], []))
    by_node = defaultdict(lambda: ([], []))
    for f in ranked:
        v = f.items()
        if v["river_index"] is None:
            continue
        parts = lines(f.GetGeometryRef())
        e = Edge(f.GetFID(), v["name"], v["osm_id"], v["basin_id"], v["waterway"],
                 v["river_index"], v["upstream_unique_km"], v["node_from"], v["node_to"],
                 parts[0] if len(parts) == 1 else [])
        by_node[e.end][0].append(e)
        by_node[e.start][1].append(e)
        if e.way and e.basin and len(e.points) >= 2:
            by_cut[e.way, e.points[-1]][0].append(e)
            by_cut[e.way, e.points[0]][1].append(e)
    candidates = []
    for (way, point), (ins, outs) in by_cut.items():
        if len(ins) != 1 or len(outs) != 1:
            continue
        a, b = ins[0], outs[0]
        if a.end != b.start and a.basin != b.basin and a.rank > b.rank:
            candidates.append((way, point, a, b))
    wanted = {way for way, *_ in candidates}
    source = defaultdict(list)
    for f in raw:
        way = f["osm_id"]
        if way in wanted:
            source[way].extend(lines(f.GetGeometryRef()))
    counts, features = Counter(), []
    for way, point, a, b in candidates:
        node_counts = tuple(map(len, (*by_node[a.end], *by_node[b.start])))
        if node_counts != (1, 0, 0, 1):
            evidence = "review_node_degree"
        elif a.name != b.name or a.kind != b.kind:
            evidence = "review_identity"
        elif len(source[way]) != 1 or not proves_direction(source[way][0],
                                                           a.points[-2], b.points[1], point):
            evidence = "review_raw_direction"
        else:
            evidence = "same_directed_osm_way"
        counts[evidence] += 1
        features.append({"type": "Feature", "geometry": {"type": "Point", "coordinates": point},
                         "properties": {"kind": "cross_basin_rank_drop", "evidence": evidence,
                                        "rank_drop": a.rank-b.rank, "incoming": [info(a)],
                                        "outgoing": info(b)}})
    for ins, outs in by_node.values():
        if len(ins) < 2 or len(outs) != 1 or outs[0].rank >= max(x.rank for x in ins):
            continue
        b = outs[0]
        if not b.points:
            continue
        counts["review_confluence"] += 1
        features.append({"type": "Feature",
                         "geometry": {"type": "Point", "coordinates": b.points[0]},
                         "properties": {"kind": "confluence_rank_drop",
                                        "evidence": "review_confluence",
                                        "rank_drop": max(x.rank for x in ins)-b.rank,
                                        "incoming": [info(a) for a in ins], "outgoing": info(b)}})
    features.sort(key=lambda f: (-f["properties"]["rank_drop"], f["geometry"]["coordinates"]))
    return {"type": "FeatureCollection", "summary": dict(counts), "features": features}



def make_trial(catalog, report):
    seen = {(str(c["osm_way_id"]), tuple(round(v, 9) for v in c["coordinates"]))
            for river in catalog["rivers"] for c in river["checks"]}
    trials = []
    for f in report["features"]:
        props = f["properties"]
        if props["evidence"] != "same_directed_osm_way":
            continue
        a = props["incoming"][0]
        at = f["geometry"]["coordinates"]
        key = (str(a["osm_way_id"]), tuple(round(v, 9) for v in at))
        if key in seen:
            continue
        seen.add(key)
        trials.append({"id": "quality-trial-" + str(len(trials)+1),
                       "name": a["name"] or "Без названия", "reference": None,
                       "checks": [{"kind": "confirmed_continuation", "coordinates": at,
                                   "osm_way_id": a["osm_way_id"],
                                   "evidence": "automated_trial_same_directed_osm_way"}]})
    return {**catalog, "experimental": True, "rivers": [*catalog["rivers"], *trials]}


def save_json(path, data):
    with path.open("x", encoding="utf-8") as file:
        json.dump(data, file, ensure_ascii=False, indent=2)
        file.write("\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("report", type=Path, help="Новый файл GeoJSON, не перезаписывается")
    parser.add_argument("--trial-catalog", type=Path, help="Справочник только для отдельного пробного пересчёта")
    parser.add_argument("--catalog", type=Path,
                        default=Path(__file__).with_name("data-reference")/"south-ural-rivers.json")
    args = parser.parse_args()
    try:
        report = run(args.source)
        trial = None
        if args.trial_catalog:
            trial = make_trial(json.loads(args.catalog.read_text(encoding="utf-8")), report)
            if args.trial_catalog.exists() or args.trial_catalog.resolve() == args.report.resolve():
                raise FileExistsError(args.trial_catalog)
        save_json(args.report, report)
        if trial is not None:
            save_json(args.trial_catalog, trial)
        print(json.dumps(report["summary"], ensure_ascii=False))
    except (OSError, ValueError, RuntimeError) as err:
        parser.exit(1, f"Проверка остановлена: {err}\n")


if __name__ == "__main__":
    main()
