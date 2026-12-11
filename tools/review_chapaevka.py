#!/usr/bin/env python3
"""Read out the causes of high ranks around the Chapaevka/Volga floodplain."""
import argparse
from collections import Counter, defaultdict, deque
from pathlib import Path
import sqlite3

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
        first = shape
        while first.GetGeometryCount():
            first = first.GetGeometryRef(0)
        start = first.GetPoint(0)[:2] if first.GetPointCount() else None
        name = (f["name"] or "").strip()
        row = dict(name=name or "Без названия", normalized=name.casefold(), osm=f["osm_id"],
                   fid=f.GetFID(), rank=int(f["river_index"]), raw=f["raw_index"], braid=f["braid_id"],
                   km=f["upstream_unique_km"], source=f["node_from"], target=f["node_to"],
                   status=f["rank_status"], start=start, lon=(low+high)*.5, lat=(south+north)*.5)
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


def cycle_trace(edges, targets):
    """Find a shortest upstream witness, not a reconstruction of actual flow."""
    by_id, incoming, loop_out = {}, defaultdict(list), defaultdict(list)
    for edge in edges:
        fid, source, target, status, *_ = edge
        by_id[fid] = edge
        incoming[target].append(fid)
        if status == "cycle_component":
            loop_out[source].append(fid)
    seeds = sorted(fid for fid in targets if fid in by_id)
    queue = deque(seeds)
    downstream = {fid: None for fid in seeds}
    entry = None
    while queue and entry is None:
        fid = queue.popleft()
        for candidate in incoming[by_id[fid][1]]:
            if candidate in downstream:
                continue
            downstream[candidate] = fid
            if by_id[candidate][3] == "cycle_component":
                entry = candidate
                break
            queue.append(candidate)
    if entry is None:
        return [], []
    path = []
    cursor = entry
    while cursor is not None:
        path.append(by_id[cursor])
        cursor = downstream[cursor]

    # Reconstruct a real directed loop containing the identified edge.
    _, source, target, *_ = by_id[entry]
    loop_queue = deque([target])
    parents = {target: None}
    while loop_queue and source not in parents:
        node = loop_queue.popleft()
        for fid in loop_out[node]:
            nxt = by_id[fid][2]
            if nxt not in parents:
                parents[nxt] = fid
                loop_queue.append(nxt)
    if source not in parents:
        return path, []
    back = []
    node = source
    while parents[node] is not None:
        edge = by_id[parents[node]]
        back.append(edge)
        node = edge[1]
    return path, [by_id[entry], *reversed(back)]


def trace_report(path, rows):
    targets = {row["fid"] for row in rows
               if row["normalized"] == "чапаевка" and (row["raw"] or 0) >= 14
               and row["status"] == "downstream_of_cycle"}
    if not targets:
        print("Нет высоких участков Чапаевки с флагом downstream_of_cycle.")
        return
    with sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True) as db:
        edges = db.execute("""SELECT fid,node_from,node_to,rank_status,osm_id,name,raw_index,
                               river_index,braid_id FROM osm_segments WHERE waterway='river'
                               AND rank_status IN ('cycle_component','downstream_of_cycle')
                               AND node_from IS NOT NULL AND node_to IS NOT NULL
                               ORDER BY fid""").fetchall()
    connection, loop = cycle_trace(edges, targets)
    print(f"Целей Чапаевки: {len(targets)} · отмеченных дуг в графе: {len(edges)}")
    if not connection:
        print("По отмеченным связям путь к циклу не найден. Причина высокого ранга не установлена.")
        return
    ds = ogr.Open(str(path), 0)
    layer = ds.GetLayerByName("osm_segments")

    def show(edge):
        fid, _, _, status, way, name, raw, rank, group = edge
        feature = layer.GetFeature(fid)
        geometry = feature.GetGeometryRef() if feature is not None else None
        where = ""
        if geometry is not None and not geometry.IsEmpty():
            lon, _, lat, _ = geometry.GetEnvelope()
            # Coordinates lie on the geometry rather than at an arbitrary bbox corner.
            first = geometry
            while first.GetGeometryCount():
                first = first.GetGeometryRef(0)
            if first.GetPointCount():
                lon, lat, *_ = first.GetPoint(0)
            where = f" · https://www.openstreetmap.org/#map=14/{lat:.6f}/{lon:.6f}"
        print(f"  {name or 'Без названия'} · https://www.openstreetmap.org/way/{way} "
              f"· {raw}→{rank} · группа {group} · {status}{where}")

    print(f"Кратчайший путь по узлам от компоненты цикла до Чапаевки: {len(connection)-1} переходов.")
    for edge in (connection if len(connection) <= 4 else connection[:3]+connection[-1:]):
        show(edge)
    if loop:
        print(f"Найден замкнутый направленный путь: {len(loop)} сегментов. Первые {min(len(loop),6)}:")
        for edge in loop[:6]:
            show(edge)
    else:
        print("Компонента отмечена как циклическая, замкнутый путь не восстановлен.")
    print("Это свидетельство топологии расчёта, а не доказательство ошибочного направления или вклада стока.")

def entry_candidates(rows, incoming, depth=30):
    """Trace backwards locally until a real junction is seen, not a remote cycle."""
    targets = [row for row in rows if row["normalized"] == "чапаевка" and (row["raw"] or 0) >= 14]
    high = max((row["raw"] for row in targets), default=14)
    queue = deque((row, 0) for row in targets if row["raw"] == high)
    seen = {row["fid"] for row, _ in queue}
    found = {}
    while queue:
        row, hops = queue.popleft()
        if row["source"] is None:
            continue
        parents = [up for up in incoming.get(row["source"], []) if up["fid"] != row["fid"]]
        high_parents = [up for up in parents if (up["raw"] or 0) >= high]
        lower = [up for up in parents if up["raw"] is not None and up["raw"] <= high-3]
        named_main = [up for up in high_parents if up["normalized"] == "волга"]
        if (row["normalized"] != "волга" and named_main) or (high_parents and lower):
            key = row["source"]
            priority = (not bool(named_main), not bool(lower), hops, row["fid"])
            if key not in found or priority < found[key][0]:
                found[key] = (priority, row, parents)
        if hops >= depth:
            continue
        for up in high_parents:
            if up["normalized"] == "волга" or up["fid"] in seen:
                continue
            seen.add(up["fid"])
            queue.append((up, hops+1))
    return len(targets), len(seen), sorted(found.values(), key=lambda item: item[0])


def entry_report(rows, incoming):
    targets, walked, found = entry_candidates(rows, incoming)
    print(f"Высоких исходных участков Чапаевки в окне: {targets}; пройдено назад по высоким дугам: {walked}.")
    if not found:
        print("Локальная точка входа высокого ранга не обнаружена в этом окне. Это не опровергает связь за его границей.")
        return
    for priority, row, parents in found[:6]:
        lon, lat = row["start"] or (row["lon"], row["lat"])
        print(f"Узел графа {row['source']} · {priority[2]} переходов от Чапаевки · "
              f"https://www.openstreetmap.org/#map=16/{lat:.6f}/{lon:.6f}")
        print(f"  Выход: {label(row)}")
        for up in sorted(parents, key=lambda a: (a["raw"] or 0, a["name"]), reverse=True)[:5]:
            print(f"  Вход:  {label(up)}")
    print("Переходы по узлам опираются на направление исходных линий; их не следует считать измерениями стока.")

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ranked", type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--trace", action="store_true", help="Найти направленный цикл выше участка Чапаевки")
    mode.add_argument("--entry", action="store_true", help="Найти местные стыки, передающие высокий исходный ранг")
    try:
        args = parser.parse_args()
        rows, incoming = inspect(args.ranked)
        if args.entry:
            entry_report(rows, incoming)
        elif args.trace:
            trace_report(args.ranked, rows)
        else:
            report(rows, incoming)
    except (OSError, sqlite3.Error, RuntimeError, ValueError) as err:
        parser.exit(1, f"Сверка остановлена: {err}\n")


if __name__ == "__main__":
    main()
