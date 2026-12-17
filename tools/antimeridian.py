"""Carry rank across exact antimeridian junctions between independent catchments."""
from collections import defaultdict, deque
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
import math
import shutil
import sqlite3
import sys
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src/pipeline"))
from rank_core import calculate
from water_geometry import parts


@dataclass(frozen=True)
class Edge:
    basin: int
    fid: int
    start: int
    end: int
    length: float
    hint: int | None
    rank: int
    raw: int
    upstream: float
    first: tuple
    last: tuple
    way: str | None = None

    @property
    def u(self):
        return self.basin, self.start

    @property
    def v(self):
        return self.basin, self.end


def load(path, basin):
    sql = """SELECT fid,node_from,node_to,length_m,headwater_hint,
                    river_index,raw_index,upstream_unique_km,osm_id,geom
             FROM osm_segments WHERE waterway='river' ORDER BY fid"""
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        for *fields, way, blob in db.execute(sql):
            coords = parts(blob)[0]
            yield Edge(basin, *fields, coords[0], coords[-1], way)


def joins(edges):
    """Match only exact opposite seam ends, with one basin/node per side."""
    sides = defaultdict(lambda: {1: defaultdict(set), -1: defaultdict(set)})
    for row in edges:
        for point, node, direction in ((row.first, row.u, "out"), (row.last, row.v, "in")):
            x, y = point
            if abs(x) == 180.0:
                sides[y][int(x / 180)][node].add(direction)
    result = []
    for y, side in sorted(sides.items()):
        pos, neg = side[1], side[-1]
        if len(pos) != 1 or len(neg) != 1:
            continue
        a, b = next(iter(pos)), next(iter(neg))
        if a[0] == b[0]:
            continue
        # A reciprocal crossing is ambiguous; never create a new cycle implicitly.
        ab = "in" in pos[a] and "out" in neg[b]
        ba = "in" in neg[b] and "out" in pos[a]
        if ab != ba:
            result.append((y, a, b) if ab else (y, b, a))
    return result


def affected(edges, links):
    incident = defaultdict(list)
    for i, row in enumerate(edges):
        incident[row.u].append(i)
        incident[row.v].append(i)
    queue = deque(n for _, a, b in links for n in (a, b))
    nodes, found = set(queue), set()
    while queue:
        for i in incident[queue.popleft()]:
            if i in found:
                continue
            found.add(i)
            for n in (edges[i].u, edges[i].v):
                if n not in nodes:
                    nodes.add(n)
                    queue.append(n)
    return [edges[i] for i in sorted(found)]


def rank(rows, aliases):
    network = [(i, aliases.get(r.u, r.u), aliases.get(r.v, r.v), r.length)
               for i, r in enumerate(rows)]
    inbound = {v for _, _, v, _ in network}
    seeds = {i: rows[i].hint for i, u, _, _ in network
             if rows[i].hint is not None and u not in inbound}
    return calculate(network, seeds)


def rank_component(rows, links):
    baseline, old_raw, old_rank, _, _, old_flags, _ = rank(rows, {})
    # Do not silently overwrite lake transfers, fork edits, or other corrections.
    for i, r in enumerate(rows):
        if (old_rank[i] != r.rank or old_raw[i] != r.raw
                or not math.isclose(baseline[i] / 1000, r.upstream, rel_tol=0, abs_tol=0.000001)):
            raise ValueError(f"Водосбор {r.basin}, участок {r.fid}: исходный ранг уже изменён другими правилами")
    aliases = {b: a for _, a, b in links}
    if len(aliases) != len(links) or set(aliases).intersection(aliases.values()):
        raise ValueError("Неоднозначная цепочка узлов на 180°")
    metric, raw, final, braids, _, flags, _ = rank(rows, aliases)
    if any((flags[i] == "cycle_component" and old_flags[i] != "cycle_component")
           or metric[i] + 0.001 < baseline[i] or final[i] < old_rank[i] for i in range(len(rows))):
        raise ValueError("Соединение у 180° создаёт цикл или уменьшает ранг/вклад")
    incoming, outgoing = defaultdict(list), defaultdict(list)
    for i, r in enumerate(rows):
        incoming[r.v].append(i)
        outgoing[r.u].append(i)
    for y, a, b in links:
        if not any(metric[j] > baseline[j] + 0.001 for j in outgoing[b]):
            raise ValueError(f"Не подтверждён перенос вклада на 180° / {y}")
        if max(final[i] for i in incoming[a]) > min(final[j] for j in outgoing[b]):
            raise ValueError(f"Нарушена непрерывность ранга на 180° / {y}")
    edits = defaultdict(list)
    for i, r in enumerate(rows):
        edits[r.basin].append((final[i], raw[i], metric[i] / 1000, braids.get(i),
                               final[i] - raw[i], flags[i], r.fid))
    return edits


def plan(edges):
    links = joins(edges)
    if not links:
        raise ValueError("Нет однозначного направленного стыка рек между бассейнами на 180°")
    # Assess separate connected components independently; never discard local corrections.
    pending = list(links)
    accepted, review, updates = [], [], defaultdict(list)
    while pending:
        rows = affected(edges, pending[:1])
        nodes = {n for edge in rows for n in (edge.u, edge.v)}
        cluster = [x for x in pending if x[1] in nodes or x[2] in nodes]
        while True:
            rows = affected(edges, cluster)
            nodes = {n for edge in rows for n in (edge.u, edge.v)}
            expanded = [x for x in pending if x[1] in nodes or x[2] in nodes]
            if len(expanded) == len(cluster):
                break
            cluster = expanded
        pending = [x for x in pending if x not in cluster]
        try:
            edits = rank_component(rows, cluster)
        except ValueError as exc:
            review.append(dict(latitudes=[x[0] for x in cluster], reason=str(exc)))
            continue
        accepted.extend(cluster)
        for key, edits_here in edits.items():
            offset = 1 + max((row[3] for row in updates[key] if row[3] is not None), default=-1)
            updates[key].extend((*row[:3], None if row[3] is None else row[3]+offset, *row[4:])
                                for row in edits_here)
    return accepted, updates, review


def stage(run, keys, read, save, sha):
    """Keep the original ranked run intact; assemble a new publication input."""
    before = {k: read(run / "basins" / str(k) / "done.json") for k in keys}
    folders = {k: run / "basins" / str(k) / row["version"]
               for k, row in before.items() if not row["empty"]}
    edges = []
    for k, folder in folders.items():
        path = folder / "candidate.gpkg"
        if sha(path) != before[k]["sha256"]:
            raise ValueError(f"Водосбор {k}: исходный GeoPackage изменился")
        edges.extend(load(path, k))
    links, updates, review = plan(edges)
    if not links:
        raise ValueError(f"Все стыки на 180° требуют проверки: {review[:5]}")
    target = run.with_name(uuid.uuid4().hex[:20])
    # Make the receipt visible only after all updated GeoPackages passed validation.
    target.mkdir()
    try:
        for key, edits in sorted(updates.items()):
            entry = dict(before[key])
            parent = target / "basins" / str(key)
            folder = parent / entry["version"]
            shutil.copytree(folders[key], folder)
            dbfile = folder / "candidate.gpkg"
            with closing(sqlite3.connect(dbfile)) as db, db:
                cap = db.execute("SELECT coalesce(max(braid_id),0) FROM osm_segments").fetchone()[0]
                values = [(a,b,c,None if d is None else cap+1+d,e,f,g)
                          for a,b,c,d,e,f,g in edits]
                db.executemany("""UPDATE osm_segments SET river_index=?,raw_index=?,upstream_unique_km=?,
                                  braid_id=?,index_raised=?,rank_status=? WHERE fid=?""", values)
                if db.total_changes != len(values) or db.execute("PRAGMA quick_check").fetchone() != ("ok",):
                    raise ValueError(f"Не удалось проверить результат {key}")
            entry["sha256"] = sha(dbfile)
            save(parent / "done.json", entry)
        a_nodes, b_nodes = {a for _,a,_ in links}, {b for _,_,b in links}
        upstream, downstream = defaultdict(set), defaultdict(set)
        for edge in edges:
            if edge.way and edge.v in a_nodes:
                upstream[edge.v].add(str(edge.way))
            if edge.way and edge.u in b_nodes:
                downstream[edge.u].add(str(edge.way))
        save(target / "antimeridian.json", dict(
            links=[dict(lat=y, upstream=list(a), downstream=list(b),
                        upstream_ways=sorted(upstream[a]),
                        downstream_ways=sorted(downstream[b])) for y, a, b in links],
            basins=sorted(updates), evaluated=sum(map(len, updates.values())), review=review))
        shutil.copyfile(run / "inputs.json", target / "inputs.json")
    except BaseException:
        shutil.rmtree(target)
        raise
    return target, sorted(updates), len(links), len(review)
