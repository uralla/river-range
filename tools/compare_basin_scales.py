#!/usr/bin/env python3
"""Compare fine and independent coarse rank outputs at the same river positions."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from dataclasses import dataclass
import json
from pathlib import Path

from osgeo import ogr, osr
from display_basins import ANCHORS

LOOKUP = Path(__file__).resolve().parents[1] / "data-reference/south-ural-display-basins.json"


@dataclass
class Segment:
    fid: int
    start: int
    end: int
    shape: object
    rank: int
    distance: float
    status: str
    braid: int | None


def transform(layer, epsg=32640):
    source = layer.GetSpatialRef()
    if source is None or source.GetAuthorityCode(None) != "4326":
        raise ValueError("Для пилота ожидаются слои ЕPSG:4326")
    source = source.Clone()
    source.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    target = osr.SpatialReference()
    target.ImportFromEPSG(epsg)
    target.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    return osr.CoordinateTransformation(source, target)


def probe(feature, tx, downstream):
    if feature is None:
        return None
    geom = feature.GetGeometryRef()
    if geom is None or geom.IsEmpty():
        return None
    if ogr.GT_Flatten(geom.GetGeometryType()) == ogr.wkbMultiLineString:
        if geom.GetGeometryCount() != 1:
            return None
        geom = geom.GetGeometryRef(0)
    if ogr.GT_Flatten(geom.GetGeometryType()) != ogr.wkbLineString:
        return None
    line = geom.Clone()
    line.Transform(tx)
    length = line.Length()
    if length <= .2:
        return None
    step = min(5., length / 2)
    return line.Value(step if downstream else length - step)


def match(point, candidates):
    if point is None:
        return None, "fine_geometry_unusable"
    distances = sorted(((s.shape.Distance(point), s.fid, s) for s in candidates))
    if not distances or distances[0][0] > 2:
        return None, "no_coarse_match"
    if len(distances) > 1 and distances[1][0] <= distances[0][0] + .1:
        return None, "ambiguous_coarse_match"
    return distances[0][2], None


def values(s):
    return {"fid": s.fid, "rank": s.rank, "network_km_at_segment_end": s.distance,
            "rank_status": s.status, "braid_id": s.braid}


def relation(a, b):
    if a.status != "normal" or b.status != "normal" or a.braid is not None or b.braid is not None:
        return "review_cycle_or_braid"
    if a.fid != b.fid and a.end != b.start:
        return "review_coarse_not_joined"
    if a.rank > b.rank or a.distance > b.distance + 1e-8:
        return "review_coarse_rank_or_length_drop"
    return "continuous_in_coarse"


def run(fine_path, audit_path, coarse_path, group):
    ogr.UseExceptions()
    groups = json.loads(LOOKUP.read_text(encoding="utf-8"))["assignments"]
    points = []
    skipped = 0
    for f in json.loads(audit_path.read_text(encoding="utf-8"))["features"]:
        properties = f["properties"]
        outs = properties["outgoing"]
        ins = properties["incoming"]
        if len(ins) != 1 or properties["kind"] not in ("cross_basin_rank_drop", "cross_basin_latent_reset"):
            continue  # This pass compares two sides of one way, not confluence totals.
        if groups.get(ins[0]["basin_id"]) != group or groups.get(outs["basin_id"]) != group:
            skipped += 1
            continue
        if ins[0]["osm_way_id"] == outs["osm_way_id"]:
            points.append(f)
    if not points:
        raise ValueError("Отчёт не содержит точек внутри выбранного крупного бассейна")
    wanted = {f["properties"]["outgoing"]["osm_way_id"] for f in points}
    raw = ogr.Open(str(coarse_path), 0)
    layer = raw.GetLayerByName("osm_segments")
    if layer is None:
        raise ValueError("Нужен промежуточный 01-ranked.gpkg, слой osm_segments")
    coarse_tx = transform(layer)
    ways = defaultdict(list)
    for f in layer:
        key = f["osm_id"]
        if key not in wanted or f["river_index"] is None or f["upstream_unique_km"] is None:
            continue
        geom = f.GetGeometryRef()
        if geom is None:
            continue
        shape = geom.Clone()
        shape.Transform(coarse_tx)
        ways[key].append(Segment(f.GetFID(), f["node_from"], f["node_to"], shape,
                                 f["river_index"], f["upstream_unique_km"], f["rank_status"], f["braid_id"]))
    fine_db = ogr.Open(str(fine_path), 0)
    fine = fine_db.GetLayerByName("ranked_baseline")
    if fine is None:
        raise ValueError("Нужен слой ranked_baseline исходного тестового GeoPackage")
    fine_tx = transform(fine)
    counts, result = Counter(), []
    for f in points:
        p = f["properties"]
        a0, b0 = p["incoming"][0], p["outgoing"]
        candidates = ways[b0["osm_way_id"]]
        a, err_a = match(probe(fine.GetFeature(a0["fid"]), fine_tx, False), candidates)
        b, err_b = match(probe(fine.GetFeature(b0["fid"]), fine_tx, True), candidates)
        status = err_a or err_b or relation(a, b)
        counts[status] += 1
        result.append({"type": "Feature", "geometry": f["geometry"],
                       "properties": {**p, "basin_scale_check": status,
                                      "coarse_upstream": values(a) if a else None,
                                      "coarse_downstream": values(b) if b else None}})
    return {"type": "FeatureCollection", "group": group, "summary": dict(counts),
            "excluded_outside_group": skipped, "features": result}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fine", type=Path)
    parser.add_argument("audit", type=Path)
    parser.add_argument("coarse", type=Path)
    parser.add_argument("report", type=Path)
    parser.add_argument("--group", choices=ANCHORS, default="belaya")
    args = parser.parse_args()
    try:
        report = run(args.fine, args.audit, args.coarse, args.group)
        with args.report.open("x", encoding="utf-8") as file:
            json.dump(report, file, ensure_ascii=False, indent=2)
            file.write("\n")
        print(json.dumps(report["summary"], ensure_ascii=False))
        for f in report["features"]:
            p = f["properties"]
            if p["outgoing"]["osm_way_id"] == "34561443":
                a, b = p["coarse_upstream"], p["coarse_downstream"]
                print("Инзер:", f["geometry"]["coordinates"],
                      f'мелкий {p["incoming"][0]["rank"]} → {p["outgoing"]["rank"]};',
                      f'крупный {a["rank"] if a else "?"} → {b["rank"] if b else "?"};',
                      p["basin_scale_check"])
    except (OSError, ValueError, RuntimeError) as err:
        parser.exit(1, f"Сверка остановлена: {err}\n")


if __name__ == "__main__":
    main()
