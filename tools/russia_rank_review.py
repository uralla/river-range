#!/usr/bin/env python3
"""Find likely rank resets at L08 boundaries in the national baseline."""
import argparse
from collections import Counter
import json
from pathlib import Path

from osgeo import ogr


def endpoint(geom, last=False):
    if not geom or geom.IsEmpty():
        return None
    kind = ogr.GT_Flatten(geom.GetGeometryType())
    if kind == ogr.wkbMultiLineString and geom.GetGeometryCount() == 1:
        geom = geom.GetGeometryRef(0)
        kind = ogr.GT_Flatten(geom.GetGeometryType())
    if kind != ogr.wkbLineString or geom.GetPointCount() < 2:
        return None
    return tuple(geom.GetPoint(geom.GetPointCount() - 1 if last else 0)[:2])


def audit(path, min_rank=9, min_drop=3, *, full=False):
    db = ogr.Open(str(path), 0)
    if db is None:
        raise ValueError(f"Не удалось открыть {path}")
    layer = db.GetLayerByName("osm_segments")
    fields = ("osm_id", "name", "basin_id", "river_index", "waterway")
    if layer is None or any(layer.GetLayerDefn().GetFieldIndex(k) < 0 for k in fields):
        raise ValueError("Ожидается слой osm_segments с OSM ID, бассейнами и рангами")

    def read(high_only=False):
        where = "waterway = 'river' AND osm_id IS NOT NULL"
        if high_only:
            where += f" AND river_index >= {min_rank}"
        if layer.SetAttributeFilter(where) != ogr.OGRERR_NONE:
            raise ValueError("Не удалось отфильтровать слой")
        layer.ResetReading()
        yield from layer

    def edge(feature):
        return {
            "fid": feature.GetFID(), "name": feature["name"],
            "basin": feature["basin_id"], "rank": int(feature["river_index"] or 0),
        }

    # Keep only candidate coordinates in memory, even on a national run.
    by_cut = {}
    for feat in read(high_only=True):
        xy = endpoint(feat.GetGeometryRef(), last=True)
        if xy is not None and feat["osm_id"] and feat["basin_id"]:
            by_cut.setdefault((str(feat["osm_id"]), xy), [0, 0, None, None])

    for feat in read():
        way = feat["osm_id"]
        if not way:
            continue
        geom = feat.GetGeometryRef()
        for side in (0, 1):
            # side 0 is an edge ending here; side 1 is an edge starting here.
            key = (str(way), endpoint(geom, last=(side == 0)))
            hit = by_cut.get(key)
            if hit is not None:
                hit[side] += 1
                if hit[side] == 1:
                    hit[side + 2] = edge(feat)

    stats = Counter()
    best = {}
    for (way, xy), (ends, starts, up, down) in by_cut.items():
        if not starts:
            continue
        if ends != 1 or starts != 1:
            stats["ambiguous_same_way"] += 1
            continue
        if not up["basin"] or not down["basin"] or up["basin"] == down["basin"]:
            continue
        stats["unambiguous_cross_basin"] += 1
        drop = up["rank"] - down["rank"]
        if drop < min_drop or down["rank"] < 1:
            continue
        stats["candidate_drops"] += 1
        props = {"osm_way_id": way, "upstream": up, "downstream": down, "drop": drop}
        feature = {"type": "Feature", "geometry": {"type": "Point", "coordinates": xy},
                   "properties": props}
        name = (up["name"] or down["name"] or "").strip()
        key = ("name", name.casefold()) if name else ("way", way)
        if full:
            key = (way, xy)
        ordering = (-drop, -up["rank"], not bool(name), xy, way)
        if key not in best or ordering < best[key][0]:
            best[key] = (ordering, feature)
    ordered = sorted(best.values(), key=lambda entry: entry[0])
    selected = [entry[1] for entry in (ordered if full else ordered[:10])]
    return {"type": "FeatureCollection", "features": selected,
            "stats": {"checked_upstream_endpoints": len(by_cut), **stats},
            "criteria": {"min_upstream_rank": min_rank, "min_rank_drop": min_drop,
                         "limit": None if full else 10, "same_osm_way_only": True, "exact_xy": True}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ranked", type=Path)
    parser.add_argument("report", type=Path, help="Новый GeoJSON, не перезаписывается")
    parser.add_argument("--min-rank", type=int, default=9)
    parser.add_argument("--min-drop", type=int, default=3)
    args = parser.parse_args()
    if args.min_rank < 1 or args.min_drop < 1:
        parser.error("Пороги должны быть положительными")
    try:
        if args.report.exists():
            raise ValueError(f"Файл уже существует: {args.report}")
        data = audit(args.ranked, args.min_rank, args.min_drop)
        with args.report.open("x", encoding="utf-8") as file:
            json.dump(data, file, ensure_ascii=False, indent=2)
            file.write("\n")
    except (OSError, ValueError, RuntimeError) as error:
        parser.exit(1, f"Проверка не завершена: {error}\n")
    print(json.dumps(data["stats"], ensure_ascii=False))
    for f in data["features"]:
        x, y = f["geometry"]["coordinates"]
        p = f["properties"]
        before, after = p["upstream"], p["downstream"]
        print(f'{before["name"] or after["name"] or "Без названия"}: '
              f'{before["rank"]} → {after["rank"]} · {y:.6f}, {x:.6f} · OSM {p["osm_way_id"]}')
    print(f"Отчёт: {args.report}")


if __name__ == "__main__":
    main()
