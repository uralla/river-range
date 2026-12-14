#!/usr/bin/env python3
"""Read-only source; produce a local Chapaevka counterfactual and audit report."""
import argparse
from contextlib import closing
from collections import defaultdict, deque
import json
import math
from pathlib import Path
import sqlite3
import subprocess

from osgeo import ogr, osr

AREA = (49.28, 52.93, 50.03, 53.23)
# Verified OSM ways at the single transfer gate (not a geometry edit).
MAIN, BRANCH, GROUP = "508103259", "507835903", 1448
ANCHOR = (49.938698, 53.181556)
MAIN_NAMES = {"волга"}
RAISE_GAP = 3


def graph(path, *, basin=None):
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        fields = {r[1] for r in db.execute("PRAGMA table_info(osm_segments)")}
        if "basin_id" in fields and (basin is None or
                db.execute("SELECT 1 FROM osm_segments WHERE basin_id IS NOT ? LIMIT 1", (str(basin),)).fetchone()):
            raise ValueError("Для опыта нужен проход по единому водосбору, не L08.")
        rows = {r[0]:r[1:] for r in db.execute("""SELECT fid,node_from,node_to,length_m,osm_id,
            raw_index,river_index,upstream_unique_km,braid_id,name,rank_status
            FROM osm_segments WHERE waterway='river' ORDER BY fid""")}
    incoming = defaultdict(list)
    for fid, row in rows.items():
        incoming[row[1]].append(fid)
    return rows, incoming


def unique_length(rows, incoming, target, gate=None):
    seen = {target}
    stack = [target]
    while stack:
        child = stack.pop()
        for parent in incoming.get(rows[child][0], ()):
            if (parent, child) == gate or parent in seen:
                continue
            seen.add(parent)
            stack.append(parent)
    return math.fsum(rows[fid][2] for fid in seen)


def rank(metres):
    return 1 + math.floor(math.log2(max(metres/1000, 1)))


def first_point(geometry):
    shape = geometry
    while shape is not None and shape.GetGeometryCount():
        shape = shape.GetGeometryRef(0)
    return shape.GetPoint(0)[:2] if shape is not None and shape.GetPointCount() else None


def locate(path, rows, incoming):
    db = ogr.Open(str(path), 0)
    layer = db.GetLayerByName("osm_segments")
    if layer.GetSpatialRef().GetAuthorityCode(None) != "4326":
        raise ValueError("Нужен EPSG:4326.")
    layer.SetSpatialFilterRect(*AREA)
    local, matches, window = [], [], set()
    for feature in layer:
        fid = feature.GetFID()
        if fid not in rows:
            continue
        row = rows[fid]
        window.add(fid)
        if row[7] != GROUP:
            continue
        local.append(fid)
        if str(row[3]) == BRANCH:
            start = first_point(feature.GetGeometryRef())
            if start and math.dist(ANCHOR, start) < .00015:
                main = [p for p in incoming[row[0]] if str(rows[p][3]) == MAIN and (rows[p][4] or 0) >= 14]
                if len(main) == 1:
                    matches.append((main[0],fid))
    if len(matches) != 1:
        raise ValueError(f"Контрольный вход Волга → Старая Волга не однозначен: {len(matches)}")
    return local, matches[0], window


def proposal(rows, incoming, local, gate):
    checks, edits, controls = [], {}, []
    for fid in local:
        source, target, length, osm, raw, final, km, group, name, status = rows[fid]
        major = (name or "").strip().casefold() in MAIN_NAMES
        # Compare every major control, high raw case, and disproportionate group override.
        if raw is None or final is None or km is None or not (
                major or raw >= 14 or final - raw >= RAISE_GAP or fid == gate[1]):
            continue
        old_m = unique_length(rows, incoming, fid)
        if not math.isclose(old_m / 1000, km, rel_tol=1e-8, abs_tol=.010):
            raise ValueError(f"Не воспроизведена исходная длина для OSM {osm}, FID {fid}: {old_m/1000:.3f} != {km}")
        new_m = unique_length(rows, incoming, fid, gate)
        raw_new = rank(new_m) if new_m < old_m - .1 else raw
        if major:
            if not math.isclose(old_m, new_m, rel_tol=1e-8, abs_tol=.1):
                raise ValueError(f"На основном русле изменился вклад: Волга OSM {osm}, FID {fid}. Кандидат не создан.")
            controls.append({"osm": osm, "fid": fid, "rank": final})
            continue
        # Only the selected floodplain group, not unrelated braids. Do not flatten
        # close-ranked sibling channels when the geometry does not resolve priority.
        changed_mass = new_m < old_m - .1
        final_new = raw_new if changed_mass or final-raw >= RAISE_GAP else final
        if final_new != final or changed_mass:
            assert final_new <= final
            edits[fid] = (raw_new, final_new, new_m/1000)
            checks.append({"fid": fid, "osm": osm, "name": name, "old_raw": raw, "old_rank": final,
                           "new_raw": raw_new, "new_rank": final_new,
                           "old_km": round(old_m/1000,3), "new_km": round(new_m/1000,3)})
    if len(controls) < 2 or not edits:
        raise ValueError("Нужны неизменные контрольные сегменты Волги и изменения на боковых руслах.")
    return edits, checks, controls


def relax_tails(rows, incoming, window, edits, checks):
    """Stop excess *rank raises* propagating beyond the edited braid."""
    outgoing = defaultdict(list)
    for fid in window:
        outgoing[rows[fid][0]].append(fid)

    queue = deque(sorted(edits))
    original_checks = len(checks)
    tail_changes = {}
    while queue:
        parent = queue.popleft()
        for fid in outgoing.get(rows[parent][1], ()):
            source, _, _, osm, raw, final, km, group, name, status = rows[fid]
            if ((name or "").strip().casefold() in MAIN_NAMES or group
                    or status != "normal" or raw is None or final is None or km is None
                    or final - raw < RAISE_GAP):
                continue
            # Keep any still-justified rank, taking *all* incoming edges into account.
            ranks = [edits[inlet][1] if inlet in edits else rows[inlet][5]
                     for inlet in incoming[source] if inlet != fid]
            floor = max([raw, *(value for value in ranks if value is not None)])
            current = edits[fid][1] if fid in edits else final
            if floor >= current:
                continue
            edits[fid] = (raw, floor, km)
            tail_changes[fid] = {"fid":fid, "osm":osm, "name":name, "old_raw":raw,
                                 "old_rank":final, "new_raw":raw, "new_rank":floor,
                                 "old_km":round(km,3), "new_km":round(km,3),
                                 "reason":"downstream_raise_after_braid"}
            queue.append(fid)
    checks.extend(tail_changes.values())
    print(f"Снижения внутри группы: {original_checks}; завышенные отростки ниже группы: {len(tail_changes)}.")
    for item in tail_changes.values():
        if str(item["osm"]) == "354763450":
            print(f"Каржинный 354763450, FID {item['fid']}: {item['old_rank']} → {item['new_rank']}.")
    if not any(str(item["osm"]) == "354763450" for item in tail_changes.values()):
        print("Каржинный не прошёл критерий: для него ничего не меняю автоматически.")

def write_output(source, folder, edits, checks, controls, gate):
    target = folder/"candidate.gpkg"
    subprocess.run(["ogr2ogr", "-q", "-f", "GPKG", str(target), str(source), "osm_segments",
                    "-spat", *map(str, AREA), "-preserve_fid"], check=True)
    data = ogr.Open(str(target), 1)
    layer = data.GetLayerByName("osm_segments")
    for item in ("fork_baseline_rank","fork_baseline_raw"):
        layer.CreateField(ogr.FieldDefn(item, ogr.OFTInteger))
    data.StartTransaction()
    try:
        for fid, (raw, final, km) in edits.items():
            f = layer.GetFeature(fid)
            if f is None:
                raise ValueError(f"FID {fid} не сохранился в локальной копии.")
            f["fork_baseline_rank"], f["fork_baseline_raw"] = f["river_index"], f["raw_index"]
            f["raw_index"], f["river_index"], f["upstream_unique_km"] = raw, final, km
            if layer.FindFieldIndex("index_raised", 1) >= 0:
                f["index_raised"] = final-raw
            layer.SetFeature(f)
        data.CommitTransaction()
    except Exception:
        data.RollbackTransaction()
        raise
    data = None
    srs = osr.SpatialReference()
    srs.ImportFromEPSG(4326)
    w,s,e,n = AREA
    data = ogr.GetDriverByName("GPKG").CreateDataSource(str(folder/"window.gpkg"))
    layer = data.CreateLayer("window", srs, ogr.wkbPolygon)
    f = ogr.Feature(layer.GetLayerDefn())
    f.SetGeometry(ogr.CreateGeometryFromWkt(f"POLYGON (({w} {s},{e} {s},{e} {n},{w} {n},{w} {s}))"))
    layer.CreateFeature(f)
    data = None
    report = {"gate_fids":gate, "protected_volga":controls, "changes":checks}
    (folder/"comparison.json").write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n")
    print(f"Изменено участков: {len(edits)} · неизменных контрольных участков Волги: {len(controls)}")
    for item in [x for x in checks if x["name"] == "Чапаевка"][:5]:
        print(f"Чапаевка {item['osm']}: {item['old_rank']} → {item['new_rank']} "
              f"({item['old_km']} → {item['new_km']} км; FID {item['fid']})")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("source", type=Path)
    p.add_argument("output", type=Path)
    args = p.parse_args()
    ogr.UseExceptions()
    try:
        rows, incoming = graph(args.source)
        local, gate, window = locate(args.source, rows, incoming)
        print(f"Вход найден; проверяю {len(local)} участков группы {GROUP} по полному графу Волги…", flush=True)
        result = proposal(rows, incoming, local, gate)
        relax_tails(rows, incoming, window, result[0], result[1])
        args.output.mkdir(exist_ok=False)
        write_output(args.source, args.output, *result, gate)
    except (OSError, sqlite3.Error, ValueError, RuntimeError, subprocess.SubprocessError) as err:
        p.exit(1, f"Опыт не опубликован: {err}\n")


if __name__ == "__main__":
    main()
