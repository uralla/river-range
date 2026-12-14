"""Checked lake transfers within a completed Geofabrik catchment. No geometry edits."""
from contextlib import closing
import json
import math
from pathlib import Path
import sqlite3

from osgeo import ogr, osr
import volga_channels as channels
from pilot_volga_forks import countergraph
from water_geometry import parts

REFERENCE = Path(__file__).resolve().parents[1] / "data-reference/lake-outlets.json"


def extract(rule, source, tmp, run):
    # Read the complete pinned country PBF: the waterway extract has no lake relations.
    lake = tmp / "lake.osm.pbf"
    run("osmium", "tags-filter", source, "wr/wikidata=" + rule["wikidata"], "-o", lake)
    out = tmp / "lake.geojson"
    run("ogr2ogr", "-f", "GeoJSON", out, lake, "multipolygons", "-where",
        "natural = 'water'", "-lco", "COORDINATE_PRECISION=7")
    features = json.loads(out.read_text())["features"]
    if len(features) != 1:
        raise ValueError(f"{rule['name']}: полигонов {len(features)}, нужна проверка")
    return polygon_record(rule, features[0]["geometry"])


def polygon_record(rule, geometry):
    from prepare_planet import union
    shape = ogr.CreateGeometryFromJson(json.dumps(geometry))
    if not shape or shape.IsEmpty() or shape.GetArea() <= 0:
        raise ValueError("Пустой полигон озера")
    before = shape.GetArea()
    if shape.IsValid():
        return dict(rule=rule, geometry=geometry, repair_pct=0)
    fixed = union([shape.MakeValid()])
    change = abs(fixed.GetArea() / before - 1) * 100
    if not fixed.IsValid() or not math.isfinite(change) or change > 0.1:
        raise ValueError(f"Проверьте MakeValid, изменение площади {change:.5f}%")
    return dict(rule=rule, geometry=json.loads(fixed.ExportToJson()), repair_pct=change)


def shoreline(shape):
    # Transform once to a local metric CRS. Only named candidates need distances.
    west, east, south, north = shape.GetEnvelope()
    src, dst = osr.SpatialReference(), osr.SpatialReference()
    src.ImportFromEPSG(4326)
    src.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    dst.ImportFromEPSG(32601 + int(((west+east)/2 + 180)//6))
    transform = osr.CoordinateTransformation(src, dst)
    edge = shape.Boundary()
    edge.Transform(transform)
    def metres(point):
        p = point.Clone()
        p.Transform(transform)
        return p.Distance(edge)
    return metres


def trace(rows, incoming, nodes, blocked):
    seen, todo = set(), list(nodes)
    while todo:
        for f in incoming.get(todo.pop(), ()):
            if f not in seen and f not in blocked:
                seen.add(f)
                todo.append(rows[f][0])
    return seen


def identify(db, rows, incoming, lake, gates):
    rule = lake["rule"]
    shape = ogr.CreateGeometryFromJson(json.dumps(lake["geometry"]))
    prepared = shape.CreatePreparedGeometry()
    metres = shoreline(shape)
    starts = {r[0] for r in rows.values()}
    mouths, outlets, diagnostic, exits = set(), [], [], []
    blocked = {side for _, side, _ in gates}
    def point(xy):
        p = ogr.Geometry(ogr.wkbPoint)
        p.AddPoint_2D(*xy)
        return p
    for fid, blob in db.execute("SELECT fid,geom FROM osm_segments WHERE waterway='river'"):
        u, v, _, way, _, _, _, _, name, _ = rows[fid]
        named = name == rule["outlet"]
        if not named and v in starts:
            continue
        coords = parts(blob)[0]
        a, b = point(coords[0]), point(coords[-1])
        inside_a, inside_b = prepared.Intersects(a), prepared.Intersects(b)
        def candidate(kind, p, xy, inside):
            gap = metres(p)
            diagnostic.append(dict(kind=kind, fid=fid, osm_id=way, xy=xy,
                                   shore_m=round(gap, 3), inside=bool(inside)))
            return inside or 0 <= gap <= 3
        if named and u not in incoming:
            if candidate("start", a, coords[0], inside_a):
                outlets.append(fid)
        elif named and not inside_b and fid not in blocked:
            # The mapped centreline can leave the lake mid-way.
            line = ogr.Geometry(ogr.wkbLineString)
            for xy in coords:
                line.AddPoint_2D(*xy)
            if inside_a or prepared.Intersects(line):
                candidate("exit", a, coords[0], inside_a)
                exits.append(fid)
        if v not in starts:
            hit = inside_b
            if name == rule["control"]:
                hit = candidate("mouth", b, coords[-1], inside_b)
            if hit and (not inside_a or u in incoming):
                mouths.add(v)
    return outlets, mouths, diagnostic, exits


def existing_path(rows, incoming, outlet, blocked, control, required):
    # Verify a directed path with non-decreasing contribution, including the exit.
    todo, seen = [outlet], set()
    while todo:
        f = todo.pop()
        if f in seen or f in blocked or rows[f][9] == "cycle_component":
            continue
        seen.add(f)
        if rows[f][8] == control and (required is None or f == required):
            return f
        for parent in incoming.get(rows[f][0], ()):
            if rows[parent][5] <= rows[f][5] and rows[parent][6] <= rows[f][6]+1e-6:
                todo.append(parent)
    return None


def transfer(rows, incoming, gates, outlet, mouths, previous=None, *, partial=False):
    """Collapse verified sink nodes only for accumulation, preserving braid topology."""
    root = rows[outlet][0]
    starts = {r[0] for r in rows.values()}
    if (bool(incoming.get(root)) != partial or not mouths or mouths & starts or
            sum(r[0] == root for r in rows.values()) != 1):
        raise ValueError("Неоднозначная связь с озером")
    graph = countergraph(rows, gates)
    redirects = dict(previous or {})
    if mouths.intersection(redirects):
        raise ValueError("Повторное устье в двух озёрах")
    redirects.update(dict.fromkeys(mouths, root))
    links = [(f, u, redirects.get(v, v), length) for f,u,v,length in graph]
    floor = max(rows[f][5] for n in mouths for f in incoming[n])
    if partial:
        floor = max(floor, *(rows[i][5] for i in incoming[root]))
    computed = recompute(rows, incoming, gates, links, {outlet:floor})
    # Independently sum unique edges including earlier lake transfers and side gates.
    parents = {}
    for i, u, v, length in links:
        parents.setdefault(v, []).append(i)
    seen, todo = set(), [root]
    starts_by_id = {i:u for i,u,_,_ in links}
    while todo:
        for i in parents.get(todo.pop(), ()):
            if i not in seen:
                seen.add(i)
                todo.append(starts_by_id[i])
    expected = math.fsum(rows[i][2] for i in seen | {outlet})
    if outlet in seen or abs(computed[0][outlet] - expected) > .01:
        raise ValueError("Цикл или несовпадение уникального вклада озера")
    return computed


def recompute(rows, incoming, gates, links, minimum=None):
    metric, _, _, _, _, flags, _ = channels.calculate(links)
    raw, floor = {}, {}
    for f, r in rows.items():
        before = r[6] * 1000
        if (flags[f] == "cycle_component") != (r[9] == "cycle_component") or metric[f] < before - .01:
            raise ValueError(f"Цикл или потеря вклада FID {f}")
        raw[f] = r[4] if metric[f] <= before + .001 else 1 + math.floor(math.log2(max(1, metric[f]/1000)))
        floor[f] = max(raw[f], r[5])
    for f, rank in (minimum or {}).items():
        floor[f] = max(floor[f], rank)
    groups, details = channels.classify(rows)
    eligible = {g for g,d in details.items() if d["kind"] in channels.COMPLEX}
    final = channels.ranks(rows, incoming, groups, eligible, floor, gates, set(), allow_growth=True)
    return metric, raw, final, flags


def write_edits(db, rows, f, metric, raw, final, flags):
    edits = [(metric[i]/1000, raw[i], final[i], final[i]-raw[i], flags[i], i)
             for i,r in rows.items() if abs(metric[i]-1000*r[6])>.001 or final[i]!=r[5]]
    db.executemany("""UPDATE osm_segments SET upstream_unique_km=?,raw_index=?,river_index=?,
                       index_raised=?,rank_status=? WHERE fid=?""", edits)
    db.execute("UPDATE osm_segments SET headwater_hint=NULL WHERE fid=?", (f,))
    return len(edits)


def apply(path, lake, report, *, redirects=None, verified=None):
    if lake.get("error"):
        rule = lake["rule"]
        return dict(lake=rule["name"], outlet=rule["outlet"], status="review", reason=lake["error"])
    rows, incoming = channels.graph(path, basin=lake["rule"].get("basin"))
    rule = lake["rule"]
    with closing(sqlite3.connect(path)) as db:
        gates = [(g["parent"], g["side"], g["reason"]) for g in report["gates"]]
        blocked = {side for _, side, _ in gates}
        outlets, mouths, diagnostic, exits = identify(db, rows, incoming, lake, gates)
        result = dict(lake=rule["name"], outlet=rule["outlet"], candidates=len(outlets),
                      mouths=len(mouths), control=False, status="review", starts=diagnostic,
                      exits=exits, repair_pct=lake.get("repair_pct", 0))
        dependency = rule.get("requires")
        required = (verified or {}).get(dependency)
        if dependency and required is None:
            return dict(result, reason="Не подтверждено предыдущее озеро")
        if dependency:
            result["upstream_fid"] = required
        if exits:
            if len(exits) != 1 or outlets:
                return dict(result, reason="Несколько возможных выходов из озера")
            f = exits[0]
            parent = existing_path(rows, incoming, f, blocked, rule["control"], required)
            if parent is None:
                ancestors = trace(rows,incoming,[rows[f][0]],blocked)
                reached = any(rows[i][8]==rule["control"] and (required is None or required==i)
                              for i in ancestors)
                exit_info = next(d for d in diagnostic if d["fid"] == f and d["kind"] == "exit")
                physical = trace(rows, incoming, [rows[f][0]], set())
                if (rule["wikidata"] != "Q166162" or rule["outlet"] != "Свирь"
                        or rule["control"] != "Водла" or reached or len(ancestors) != 1
                        or ancestors != physical or f in ancestors
                        or not (exit_info["inside"] or 0 <= exit_info["shore_m"] <= 3)
                        or any(rows[i][9] != "normal" for i in ancestors | {f})):
                    return dict(result, fid=f, osm_id=rows[f][3], before=rows[f][5],
                                control_reachable=reached, upstream_edges=len(ancestors),
                                reason="На пути есть цикл или падение ранга либо вклада" if reached
                                else "Контрольная река не связана с выходом по направлению течения")
                result.update(mode="partial", existing_fid=next(iter(ancestors)),
                              existing_km=rows[f][6])
                outlets = [f]
            else:
                if verified is not None:
                    verified[rule["wikidata"]] = f
                return dict(result, status="connected", control=True, control_fid=parent,
                            fid=f, osm_id=rows[f][3], before=rows[f][5], after=rows[f][5],
                            before_km=rows[f][6], after_km=rows[f][6], changed=0, rank_changes=0)
        upstream = trace(rows, incoming, mouths, blocked)
        result["control"] = any(rows[i][8] == rule["control"] for i in upstream)
        if dependency and required not in upstream:
            return dict(result, reason="Нет непрерывной связи между озёрами")
        if len(outlets) != 1 or not result["control"]:
            if not outlets:
                return dict(result, reason="Исток у берега не найден")
            return dict(result, reason="Неоднозначный исток" if len(outlets)>1 else "Не подтверждён приток")
        f = outlets[0]
        metric, raw, final, flags = transfer(rows, incoming, gates, f, mouths, redirects, partial=bool(exits))
        if metric[f] <= rows[f][6]*1000 + .001:
            raise ValueError("Нет подтверждённого вклада озера")
        result["added_km"] = metric[f]/1000 - rows[f][6]
        with db:
            changed = write_edits(db, rows, f, metric, raw, final, flags)
        if redirects is not None:
            redirects.update(dict.fromkeys(mouths, rows[f][0]))
        if verified is not None:
            verified[rule["wikidata"]] = f
        result.update(status="applied", rank_changes=sum(final[i]!=r[5] for i,r in rows.items()), osm_id=rows[f][3], fid=f, before=rows[f][5],
                      after=final[f], before_km=rows[f][6], after_km=metric[f]/1000,
                      changed=changed, inlet_nodes=sorted(mouths))
        return result


def batch(path, lakes, report):
    redirects, verified, results = {}, {}, []
    for lake in lakes:
        rule = lake["rule"]
        try:
            result = apply(path, lake, report, redirects=redirects, verified=verified)
        except ValueError as exc:
            result = dict(lake=rule["name"], outlet=rule["outlet"], status="review", reason=str(exc))
        results.append(dict(result, wikidata=rule["wikidata"]))
    return results
