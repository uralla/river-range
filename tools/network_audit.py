"""Read completed basin versions and build a separate QGIS audit and provisional river index."""
import argparse
from collections import Counter, defaultdict, deque, namedtuple
from contextlib import closing
import json
import math
from pathlib import Path
import re
import sqlite3
import sys
import struct
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src/pipeline"))
from gpkg_io import Writer
from water_geometry import parts

Edge = namedtuple("Edge", "fid u v way name length rank raw hint upstream braid status")
SQL = """SELECT fid,node_from,node_to,osm_id,trim(coalesce(name,'')),length_m,
         river_index,raw_index,headwater_hint,upstream_unique_km,braid_id,rank_status
         FROM osm_segments WHERE waterway='river' ORDER BY fid"""


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def components(incoming, outgoing):
    """Iterative Kosaraju on the original directed river graph, including self-loops."""
    order, seen = [], set()
    for root in outgoing:
        if root in seen:
            continue
        seen.add(root)
        stack = [(root, iter(outgoing[root]))]
        while stack:
            node, edges = stack[-1]
            edge = next(edges, None)
            if edge is None:
                order.append(node)
                stack.pop()
            elif edge.v not in seen:
                seen.add(edge.v)
                stack.append((edge.v, iter(outgoing.get(edge.v, ()))))
    group = {}
    for root in reversed(order):
        if root in group:
            continue
        group[root] = root
        todo = [root]
        while todo:
            for edge in incoming.get(todo.pop(), ()):
                if edge.u not in group:
                    group[edge.u] = root
                    todo.append(edge.u)
    return group


def main_path(edges, incoming, outgoing):
    # A network-length proxy, not discharge. Stop at a repeated vertex.
    def score(e):
        return e.upstream, e.rank, e.length, -e.fid
    outlets = [e for e in edges if e.v not in outgoing]
    if not outlets:
        return dict(candidate=None, outlet=None, outlets=0, stopped_cycle=False)
    end = max(outlets, key=score)
    edge, seen, lengths = end, {end.v}, Counter()
    while edge and edge.u not in seen:
        seen.add(edge.u)
        if edge.name:
            lengths[edge.name] += edge.length
        edge = max(incoming.get(edge.u, ()), key=score, default=None)
    return dict(candidate=lengths.most_common(1)[0][0] if lengths else None,
                outlet=end.name or None, outlet_way=end.way, outlets=len({e.v for e in outlets}),
                stopped_cycle=edge is not None)


def catalog(edges):
    """Connected same-name fragments. Never add parallel arms to longest path."""
    incident = defaultdict(list)
    for e in edges:
        if e.name:
            incident[e.name, e.u].append(e)
            incident[e.name, e.v].append(e)
    seen = set()
    for seed in edges:
        if not seed.name or seed.fid in seen:
            continue
        todo, members = [seed.u], []
        while todo:
            for e in incident.pop((seed.name, todo.pop()), ()):
                if e.fid not in seen:
                    seen.add(e.fid)
                    members.append(e)
                    todo.extend((e.u, e.v))
        degree, adj, distance = Counter(), defaultdict(list), Counter()
        for e in members:
            degree[e.v] += 1
            adj[e.u].append(e)
        queue = deque(n for n in adj if not degree[n])
        count = 0
        while queue:
            node = queue.popleft()
            for e in adj.get(node, ()):
                count += 1
                distance[e.v] = max(distance[e.v], distance[node] + e.length)
                degree[e.v] -= 1
                if not degree[e.v]:
                    queue.append(e.v)
        longest = max(distance.values()) if count == len(members) else None
        yield seed, members, longest


def inspect(edges, gates, emit, lake_outlet=None):
    incoming, outgoing = defaultdict(list), defaultdict(list)
    for e in edges:
        if not math.isfinite(e.length) or e.length < 0 or not math.isfinite(e.upstream):
            raise ValueError(f"Invalid length FID {e.fid}")
        incoming[e.v].append(e)
        outgoing[e.u].append(e)
    groups = components(incoming, outgoing)
    cycles = set()
    for e in edges:
        parents = incoming.get(e.u, ())
        if groups[e.u] == groups[e.v]:
            cycles.add(groups[e.u])
            emit("cycle", e, None, groups[e.u])
        if not parents and e.fid != lake_outlet and e.rank > (e.hint or 1):
            emit("high_start" if e.hint else "open_start", e, None, None)
        if e.rank - e.raw >= 10:
            emit("raise_10", e, None, None)
        for p in parents:
            if p.rank <= e.rank:
                continue
            if (p.fid, e.fid) in gates:
                kind = "side_gate"
            elif len(outgoing[e.u]) > 1:
                kind = "fork_drop"
            elif p.way == e.way or (p.name and p.name == e.name):
                kind = "main_drop"
            else:
                kind = "junction_drop"
            emit(kind, e, p, None)
    return dict(main_path(edges, incoming, outgoing), cycle_components=len(cycles))


def output(path):
    w = Writer(path)
    w.layer("issues", [(k, "TEXT") for k in ("basin_id", "basin_name", "kind", "name",
             "osm_id", "prev_osm", "rank_status")] + [(k, "INTEGER") for k in
             ("segment", "prev_segment", "prev_rank", "river_index", "raw_index",
              "headwater_hint", "braid_id", "cycle_id", "node_from", "node_to")])
    w.db.execute("""CREATE TABLE rivers(fid INTEGER PRIMARY KEY, basin_id TEXT, component INTEGER,
        name TEXT, segments INTEGER, network_m REAL, longest_path_m REAL, max_rank INTEGER)""")
    w.db.execute("""CREATE TABLE members(fid INTEGER PRIMARY KEY, basin_id TEXT, component INTEGER,
        segment INTEGER, osm_id TEXT)""")
    w.db.execute("""CREATE TABLE basins(fid INTEGER PRIMARY KEY, basin_id TEXT UNIQUE,
        version TEXT, name TEXT, candidate TEXT, outlet TEXT, outlet_way TEXT,
        outlets INTEGER, stopped_cycle INTEGER, cycle_components INTEGER)""")
    for table in ("rivers", "members", "basins"):
        w.db.execute("INSERT INTO gpkg_contents(table_name,data_type,identifier) VALUES(?,'attributes',?)",
                     (table, table))
    w.db.commit()
    return w


def one(folder, key, w):
    entry = read(folder / "done.json")
    if entry["id"] != key or (folder / "failed.json").exists():
        raise ValueError("ID не совпадает или есть failed.json")
    if entry["empty"]:
        return dict(id=key, empty=True)
    if not re.fullmatch(r"run-\d+", entry["version"]):
        raise ValueError("Неверная версия")
    run = folder / entry["version"]
    gates = {(g["parent"], g["side"]) for g in read(run / "comparison.json")["gates"]}
    counts = Counter()
    uri = (run / "candidate.gpkg").resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.execute("PRAGMA query_only=ON")
        if db.execute("SELECT srs_id FROM gpkg_geometry_columns WHERE table_name='osm_segments'").fetchone() != (4326,):
            raise ValueError("Ожидался EPSG:4326")
        n, wrong = db.execute("SELECT count(*),sum(basin_id IS NOT ?) FROM osm_segments", (key,)).fetchone()
        if n != entry["rows"] or wrong:
            raise ValueError("Несовпадение числа строк или ID бассейна")
        edges = [Edge(*row) for row in db.execute(SQL)]

        def emit(kind, e, prev, cycle):
            blob = db.execute("SELECT geom FROM osm_segments WHERE fid=?", (e.fid,)).fetchone()[0]
            lines = parts(blob)
            if len(lines) != 1:
                raise ValueError(f"Ожидался один сегмент FID {e.fid}")
            w.put("issues", lines[0], [key, entry["name"], kind, e.name, e.way,
                  prev and prev.way, e.status, e.fid, prev and prev.fid, prev and prev.rank,
                  e.rank, e.raw, e.hint, e.braid, cycle, e.u, e.v])
            counts[kind] += 1

        lake = entry.get("lake", {})
        outlet = lake.get("fid") if lake.get("status") == "applied" else None
        result = inspect(edges, gates, emit, outlet)
        w.db.execute("INSERT INTO basins VALUES(NULL,?,?,?,?,?,?,?,?,?)",
                     (key, entry["version"], entry["name"], result["candidate"], result["outlet"],
                      result.get("outlet_way"), result["outlets"], result["stopped_cycle"],
                      result["cycle_components"]))
        components_count = 0
        for seed, members, longest in catalog(edges):
            w.db.execute("INSERT INTO rivers VALUES(NULL,?,?,?,?,?,?,?)",
                         (key, seed.fid, seed.name, len(members), sum(e.length for e in members),
                          longest, max(e.rank for e in members)))
            w.db.executemany("INSERT INTO members VALUES(NULL,?,?,?,?)",
                             ((key, seed.fid, e.fid, e.way) for e in members))
            components_count += 1
    if entry != read(folder / "done.json") or (folder / "failed.json").exists():
        raise ValueError("Версия изменилась во время аудита")
    return dict(result, id=key, name=entry["name"], version=entry["version"], empty=False,
                river_segments=len(edges), named_components=components_count, issues=dict(counts))


def audit(base, out):
    ids = list(map(str, read(base / "masks/plan.json")["ids"]))
    if not ids or len(ids) != len(set(ids)) or not all(k.isdecimal() for k in ids):
        raise ValueError("Неверный план")
    rows, errors, totals = [], {}, Counter()
    temp = out / "audit.partial.gpkg"
    w = output(temp)
    try:
        for i, key in enumerate(ids, 1):
            old = w.layers.copy()
            try:
                with w.db:
                    row = one(base / "basins" / key, key, w)
            except (OSError, sqlite3.Error, ValueError, TypeError, KeyError, RuntimeError, struct.error, IndexError) as exc:
                w.layers = old
                errors[key] = str(exc)
                print("Ошибка", key, exc, flush=True)
                continue
            rows.append(row)
            totals.update(row.get("issues", {}))
            if i % 50 == 0 or i == len(ids):
                print(f"Проверено {i}/{len(ids)}", flush=True)
        w.db.execute("CREATE INDEX member_idx ON members(basin_id,component)")
        w.db.execute("CREATE INDEX name_idx ON rivers(name)")
        w.db.execute("CREATE INDEX issue_idx ON issues(kind,basin_id)")
        w.close()
    finally:
        w.db.close()
    temp.rename(out / "audit.gpkg")
    full = [r for r in rows if not r["empty"]]
    summary = dict(planned=len(ids), reviewed=len(full), empty=len(rows)-len(full), errors=errors,
                   named_components=sum(r["named_components"] for r in full),
                   cycle_components=sum(r["cycle_components"] for r in full),
                   different_names=sum(bool(r["candidate"] and r["candidate"] != r["name"]) for r in full),
                   issues=dict(totals))
    (out / "summary.json").write_text(json.dumps(dict(summary, basins=rows), ensure_ascii=False, indent=2))
    print(json.dumps(summary, ensure_ascii=False))
    for k in ("main_drop", "high_start", "cycle", "raise_10"):
        print(k, [(r["id"], r["name"], r["issues"][k]) for r in sorted(
              (r for r in full if k in r["issues"]), key=lambda r: -r["issues"][k])[:5]])
    for r in full:
        if r["id"] in {"2080007930", "2080041840", "3080001840"}:
            print(r)
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot", required=True)
    snapshot = parser.parse_args().snapshot
    if not re.fullmatch(r"[0-9]{6}", snapshot):
        parser.error("Нужна дата ГГММДД")
    work = ROOT.parent / "work"
    base = work / "national" / snapshot
    (work / "reports").mkdir(exist_ok=True)
    out = Path(tempfile.mkdtemp(prefix=f"network-{snapshot}-", dir=work / "reports"))
    print("Отчёт", out, flush=True)
    raise SystemExit(int(bool(audit(base, out)["errors"])))
