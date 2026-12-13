#!/usr/bin/env python3
"""Read-only whole-Volga experiment with conservative branch-transfer gates."""
import argparse
from contextlib import closing
from collections import Counter, defaultdict
import json
import math
from pathlib import Path
import re
import shutil
import sqlite3
import sys

from osgeo import ogr
from pilot_chapaevka_fork import graph, locate, MAIN_NAMES, RAISE_GAP, relax_tails

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from water_print_pipeline import extract_code

SIDE = re.compile(r"(?:\bпротока\b|\bерик\b|\bволожка\b)", re.I)
MAX_STEPS = 32
MAX_LENGTH = 25_000


def discover(rows, incoming, statuses, explicit):
    """Recognize only a named side loop with a provable one-way return."""
    outgoing = defaultdict(list)
    for fid, row in rows.items():
        outgoing[row[0]].append(fid)

    def downstream_main(start, way):
        trail, nodes = set(), set()
        edge = start
        for _ in range(MAX_STEPS):
            if edge in trail:
                return {}, set()
            trail.add(edge)
            end = rows[edge][1]
            nodes.add(end)
            next_edges = [f for f in outgoing.get(end, ()) if rows[f][3] == way]
            if len(next_edges) != 1:
                break
            edge = next_edges[0]
        return nodes, trail

    def returns(side, main_nodes):
        seen, distance = set(), 0.0
        edge = side
        for _ in range(MAX_STEPS):
            if edge in seen or statuses[edge] != "normal":
                return False
            seen.add(edge)
            distance += rows[edge][2]
            if distance > MAX_LENGTH:
                return False
            node = rows[edge][1]
            if node in main_nodes:
                return True
            next_edges = outgoing.get(node, ())
            if len(next_edges) != 1:
                return False
            edge = next_edges[0]
        return False

    safe, ambiguous, protected = [], 0, set()
    explicit_in, explicit_out = explicit
    for node, choices in outgoing.items():
        parents = incoming.get(node, ())
        if explicit_out in choices:
            if list(parents) != [explicit_in]:
                raise ValueError("У входа Старой Волги есть дополнительные входы; общий опыт остановлен.")
            keep = [f for f in choices if f != explicit_out and rows[f][3] == rows[explicit_in][3]]
            if len(keep) != 1:
                raise ValueError("Не найдено однозначное продолжение Волги после развилки.")
            protected.update([explicit_in,*keep])
            safe.append((explicit_in, explicit_out, "chapaevka_verified"))
            continue
        if len(choices) < 2 or not any((rows[f][4] or 0) >= 12 for f in parents):
            continue
        if len(choices) != 2 or len(parents) != 1:
            ambiguous += 1
            continue
        parent = parents[0]
        p = rows[parent]
        main = [f for f in choices if rows[f][3] == p[3]]
        if len(main) != 1:
            ambiguous += 1
            continue
        side = next(f for f in choices if f != main[0])
        b = rows[side]
        if (not SIDE.search(b[8] or "") or not b[7] or b[7] != rows[main[0]][7]
                or statuses[parent] != "normal" or statuses[main[0]] != "normal"):
            ambiguous += 1
            continue
        rejoin, trail = downstream_main(main[0], p[3])
        if not rejoin or not returns(side, rejoin):
            ambiguous += 1
            continue
        protected.update(trail | {parent})
        safe.append((parent, side, "directed_named_side_return"))
    return safe, ambiguous, protected


def countergraph(rows, gates):
    side = {f for _,f,_ in gates}
    # Each virtual start is unique. All accepted gates have exactly one incoming
    # river, so removing its transfer does not erase another tributary at the fork.
    lowest = min((min(r[0],r[1]) for r in rows.values()), default=0)
    virtual = {fid:lowest-n-1 for n,fid in enumerate(sorted(side))}
    return [(fid, virtual.get(fid, row[0]), row[1],row[2]) for fid,row in rows.items()]


def read_extra(path):
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        return ({fid:status for fid,status in db.execute(
                   "SELECT fid,rank_status FROM osm_segments WHERE waterway='river'")},
                {fid:hint for fid,hint in db.execute(
                   "SELECT fid,headwater_hint FROM osm_segments WHERE waterway='river' AND headwater_hint IS NOT NULL")})


def calculate(path, dest, runtime):
    rows, incoming = graph(path)
    statuses, hints = read_extra(path)
    _, explicit, _ = locate(path, rows, incoming)
    gates, ambiguous, protected = discover(rows,incoming,statuses,explicit)
    if not gates:
        raise ValueError("Нет подтверждённых развилок для опыта")
    protected.update(fid for fid,row in rows.items() if (row[8] or "").strip().casefold() in MAIN_NAMES)
    scopes = {rows[f][7] for _,f,_ in gates} - {None,0}
    print(f"Речных сегментов: {len(rows)} · развилок для опыта: {len(gates)} · спорных: {ambiguous}",flush=True)
    sys.path.insert(0, str(extract_code(runtime)))
    from rank_core import calculate as rank_core
    network = countergraph(rows,gates)
    seeds = {fid:hint for fid,hint in hints.items() if rows[fid][0] not in incoming}
    print("Считаю отдельный граф всего бассейна…",flush=True)
    metric, raw, experimental, bids, blocks, flags, counts = rank_core(network,seeds)
    del network, experimental, bids, blocks, flags
    for fid in protected:
        old_km = rows[fid][6]
        if old_km is None or not math.isclose(metric[fid]/1000,old_km,rel_tol=1e-8,abs_tol=.010) or raw[fid] != rows[fid][4]:
            raise ValueError(f"Контроль главного русла изменился: OSM {rows[fid][3]}, FID {fid}; кандидат не опубликован.")
    edits, changes = {}, []
    for fid,row in rows.items():
        a,b,length,osm,old_raw,old_rank,old_km,group,name,status = row
        if fid in protected or old_km is None or old_raw is None or old_rank is None:
            continue
        if metric[fid] > old_km*1000 + 10:
            raise ValueError(f"Обнаружен неожиданный прирост накопления: OSM {osm}, FID {fid}.")
        reduced = metric[fid] < old_km*1000 - 10
        excess = group in scopes and old_rank-old_raw >= RAISE_GAP
        if not (reduced or excess):
            continue
        new = min(old_rank, raw[fid]) if reduced else old_raw
        if reduced or new != old_rank:
            edits[fid] = (raw[fid] if reduced else old_raw,new,metric[fid]/1000 if reduced else old_km)
            changes.append({"fid":fid,"osm":osm,"name":name,"old_rank":old_rank,"new_rank":new,
                            "old_km":round(old_km,3),"new_km":round(edits[fid][2],3)})
    # Apply the same tail rule as the Chapaevka pilot, without changing protected edges.
    relax_tails(rows,incoming,rows.keys()-protected,edits,changes)
    if not edits:
        raise ValueError("Опыт не изменил ни одного участка")
    print(f"Изменений: {len(edits)} · главных сегментов проверено: {len(protected)}",flush=True)

    dest.mkdir(exist_ok=False)
    tmp = dest/"candidate.partial.gpkg"
    shutil.copyfile(path,tmp)
    data = ogr.Open(str(tmp),1)
    layer = data.GetLayerByName("osm_segments")
    for item in ("fork_baseline_rank","fork_baseline_raw"):
        layer.CreateField(ogr.FieldDefn(item,ogr.OFTInteger))
    data.StartTransaction()
    try:
        for fid,(r,new,km) in edits.items():
            f = layer.GetFeature(fid)
            f["fork_baseline_rank"],f["fork_baseline_raw"] = f["river_index"],f["raw_index"]
            f["raw_index"],f["river_index"],f["upstream_unique_km"] = r,new,km
            if layer.FindFieldIndex("index_raised",1) >= 0:
                f["index_raised"] = new-r
            layer.SetFeature(f)
        data.CommitTransaction()
    except Exception:
        data.RollbackTransaction()
        raise
    data = None
    tmp.replace(dest/"candidate.gpkg")
    breakdown = dict(Counter(case for _,_,case in gates))
    report = {"gates": [{"main":rows[a][3],"branch":rows[b][3],"fid":b,"evidence":case}
                        for a,b,case in gates],
              "gate_counts":breakdown, "ambiguous_not_changed_by_gate":ambiguous,
              "protected_controls":len(protected),"rank_statistics":counts,"changes":changes}
    (dest/"comparison.json").write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n")
    print(json.dumps({"gates":breakdown,"ambiguities":ambiguous,"changed":len(edits),
                      "protected":len(protected)},ensure_ascii=False),flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ranked",type=Path)
    parser.add_argument("output",type=Path)
    parser.add_argument("--runtime",type=Path,required=True)
    args = parser.parse_args()
    ogr.UseExceptions()
    try:
        calculate(args.ranked,args.output,args.runtime)
    except (OSError,ValueError,RuntimeError,sqlite3.Error) as err:
        parser.exit(1,f"Выпуск не опубликован: {err}\n")


if __name__ == "__main__":
    main()
