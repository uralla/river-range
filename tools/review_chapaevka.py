#!/usr/bin/env python3
"""Read out the causes of high ranks around the Chapaevka/Volga floodplain."""
import argparse
from collections import Counter, defaultdict
from pathlib import Path

from osgeo import ogr, osr

AREA = (49.28, 52.93, 50.03, 53.23)
TARGETS = {"волга", "чапаевка"}


def evidence(row):
    if row["raw"] is None:
        return "raw-unknown"
    if row["rank"] is not None and row["rank"] > row["raw"]:
        return "raised-after-raw"
    if row["raw"] >= 14:
        return "high-in-raw"
    return "local"


def label(row):
    if not row:
        return "—"
    km = f"{row['km']:.1f} км" if row["km"] is not None else "—"
    return (f"{row['name']} · OSM {row['osm']} · raw={row['raw']} → итог={row['rank']} · "
            f"группа={row['braid']} · {km} · {row['status']}")


def inspect(path):
    ogr.UseExceptions()
    db = ogr.Open(str(path), 0)
    layer = db.GetLayerByName("osm_segments") if db else None
    if not layer:
        raise ValueError(f"Нет слоя osm_segments: {path}")
    names = {field.GetName() for field in layer.schema}
    required = {"waterway","name","osm_id","river_index","raw_index","braid_id",
                "rank_status","upstream_unique_km","node_from","node_to"}
    if not required <= names:
        raise ValueError(f"Нет полей: {sorted(required-names)}")
    srs = layer.GetSpatialRef()
    wgs = osr.SpatialReference()
    wgs.ImportFromEPSG(4326)
    if srs is None or srs.GetAuthorityCode(None) != "4326":
        raise ValueError("Ожидается слой в EPSG:4326")
    layer.SetSpatialFilterRect(*AREA)
    rows, incoming = [], defaultdict(list)
    for f in layer:
        if f["waterway"] != "river" or f["river_index"] is None:
            continue
        shape = f.GetGeometryRef()
        if shape is None or shape.IsEmpty():
            continue
        low, high, south, north = shape.GetEnvelope()
        name = (f["name"] or "").strip()
        row = dict(name=name or "Без названия", normalized=name.casefold(), osm=f["osm_id"],
                   rank=int(f["river_index"]), raw=f["raw_index"], braid=f["braid_id"],
                   km=f["upstream_unique_km"], source=f["node_from"], target=f["node_to"],
                   status=f["rank_status"], lon=(low+high)*.5, lat=(south+north)*.5)
        rows.append(row)
        if row["target"] is not None:
            incoming[row["target"]].append(row)
    if not rows:
        raise ValueError("Нет речных участков в окне проверки")
    return rows, incoming


def report(rows, incoming):
    groups = defaultdict(list)
    for row in rows:
        groups[(row["normalized"], evidence(row))].append(row)
    print(f"Участков рек в окне: {len(rows)}")
    print("По типу:", dict(Counter(evidence(row) for row in rows)))
    active = Counter(row["braid"] for row in rows if row["braid"])
    print("Крупнейшие группы (только сегменты внутри окна):", active.most_common(5))
    print("Контрольные участки: raw — ранг до выравнивания, итог — после.")
    order = {"local":0, "high-in-raw":1, "raised-after-raw":2, "raw-unknown":3}
    seen = set()
    for name in ("волга", "чапаевка", ""):
        for reason in order:
            values = groups.get((name, reason), [])
            if not values:
                continue
            row = max(values, key=lambda a: (
                (a["rank"] - a["raw"]) if reason == "raised-after-raw" else 0,
                a["rank"], a["km"] or 0))
            ident = (row["osm"], row["rank"], row["raw"])
            if ident in seen:
                continue
            if len(seen) == 10:
                return
            seen.add(ident)
            print(f"  {len(seen)}. {label(row)} · район {row['lat']:.5f}, {row['lon']:.5f}")
            preds = incoming.get(row["source"], [])
            preds = [p for p in preds if p is not row]
            if preds:
                best = max(preds, key=lambda x: (x["raw"] or -1, x["rank"]))
                print(f"     Вход в узел {row['source']} ({len(preds)} в окне): {label(best)}")
    joins = Counter((up["normalized"], row["normalized"]) for row in rows
                    if row["normalized"] in TARGETS for up in incoming.get(row["source"], [])
                    if up["normalized"] in TARGETS and up["normalized"] != row["normalized"])
    print("Прямые переходы именованных линий:", dict(joins))
    print("Отсутствие прямого перехода не исключает связи через другие протоки.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ranked", type=Path)
    try:
        args = parser.parse_args()
        report(*inspect(args.ranked))
    except (OSError, RuntimeError, ValueError) as err:
        parser.exit(1, f"Сверка остановлена: {err}\n")


if __name__ == "__main__":
    main()
