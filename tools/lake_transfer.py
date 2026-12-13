"""Checked lake transfers within a completed Geofabrik catchment. No geometry edits."""
from contextlib import closing
import json
import math
from pathlib import Path
import sqlite3

from osgeo import ogr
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
    shape = ogr.CreateGeometryFromJson(json.dumps(features[0]["geometry"]))
    if shape.IsEmpty() or not shape.IsValid() or shape.GetArea() <= 0:
        raise ValueError("Непригодный полигон озера")
    return dict(rule=rule, geometry=features[0]["geometry"])


def identify(db, rows, incoming, lake):
    rule = lake["rule"]
    shape = ogr.CreateGeometryFromJson(json.dumps(lake["geometry"]))
    prepared = shape.CreatePreparedGeometry()
    starts = {r[0] for r in rows.values()}
    mouths, outlets, starts_seen = set(), [], []
    for fid, blob in db.execute("SELECT fid,geom FROM osm_segments WHERE waterway='river'"):
        u, v, _, _, _, _, _, _, name, _ = rows[fid]
        check_start = name == rule["outlet"] and u not in incoming
        if not check_start and v in starts:
            continue
        coords = parts(blob)[0]
        def inside(xy):
            point = ogr.Geometry(ogr.wkbPoint)
            point.AddPoint_2D(*xy)
            return prepared.Intersects(point)
        if check_start:
            starts_seen.append(dict(fid=fid, osm_id=rows[fid][3], xy=coords[0]))
            if inside(coords[0]):
                outlets.append(fid)
        if v not in starts and inside(coords[-1]) and not inside(coords[0]):
            mouths.add(v)
        elif v not in starts and inside(coords[-1]):
            # A last arm may lie entirely within the polygon. Only allow it
            # when it has upstream river segments, never a floating stub.
            if u in incoming:
                mouths.add(v)
    # Require evidence that at least one terminal branch drains the control river.
    seen, todo = set(), list(mouths)
    control = False
    while todo:
        node = todo.pop()
        if node in seen:
            continue
        seen.add(node)
        for f in incoming.get(node, ()):
            control |= rows[f][8] == rule["control"]
            todo.append(rows[f][0])
    return outlets, mouths, control, starts_seen


def transfer(rows, incoming, gates, outlet, mouths, previous=None):
    """Collapse verified sink nodes only for accumulation, preserving braid topology."""
    root = rows[outlet][0]
    starts = {r[0] for r in rows.values()}
    if (root in incoming or not mouths or mouths & starts or
            sum(r[0] == root for r in rows.values()) != 1):
        raise ValueError("Неоднозначная связь с озером")
    graph = countergraph(rows, gates)
    redirects = dict(previous or {})
    if mouths.intersection(redirects):
        raise ValueError("Повторное устье в двух озёрах")
    redirects.update(dict.fromkeys(mouths, root))
    links = [(f, u, redirects.get(v, v), length) for f,u,v,length in graph]
    metric, _, _, _, _, flags, _ = channels.calculate(links)
    raw, floor = {}, {}
    for f, r in rows.items():
        before = r[6] * 1000
        if (flags[f] == "cycle_component") != (r[9] == "cycle_component") or metric[f] < before - .01:
            raise ValueError(f"Цикл или потеря вклада FID {f}")
        raw[f] = r[4] if metric[f] <= before + .001 else 1 + math.floor(math.log2(max(1, metric[f]/1000)))
        floor[f] = max(raw[f], r[5])
    floor[outlet] = max(floor[outlet], max(rows[f][5] for n in mouths for f in incoming[n]))
    groups, details = channels.classify(rows)
    eligible = {g for g,d in details.items() if d["kind"] in channels.COMPLEX}
    final = channels.ranks(rows, incoming, groups, eligible, floor, gates, set(), allow_growth=True)
    return metric, raw, final, flags


def apply(path, lake, report, *, redirects=None, verified=None):
    if lake.get("error"):
        rule = lake["rule"]
        return dict(lake=rule["name"], outlet=rule["outlet"], status="review", reason=lake["error"])
    rows, incoming = channels.graph(path)
    rule = lake["rule"]
    with closing(sqlite3.connect(path)) as db:
        outlets, mouths, control, starts_seen = identify(db, rows, incoming, lake)
        result = dict(lake=rule["name"], outlet=rule["outlet"], candidates=len(outlets),
                      mouths=len(mouths), control=control, status="review", starts=starts_seen)
        if len(outlets) != 1 or not control:
            result["reason"] = "Неоднозначный исток" if len(outlets) != 1 else "Не подтверждён приток"
            return result
        f = outlets[0]
        gates = [(g["parent"], g["side"], g["reason"]) for g in report["gates"]]
        dependency = rule.get("requires")
        if dependency:
            # Follow actual downstream edges from the verified outlet, respecting fork gates.
            upstream = (verified or {}).get(dependency)
            if upstream is None or rows[upstream][8] != rule["control"]:
                return dict(result, reason="Не подтверждено предыдущее озеро")
            forward = {}
            for _, u, v, _ in countergraph(rows, gates):
                forward.setdefault(u, []).append(v)
            todo, seen = [rows[upstream][1]], set()
            while todo:
                node = todo.pop()
                if node not in seen:
                    seen.add(node)
                    todo.extend(forward.get(node, ()))
            if not mouths.intersection(seen):
                return dict(result, reason="Нет непрерывной связи между озёрами")
            result["upstream_fid"] = upstream
        metric, raw, final, flags = transfer(rows, incoming, gates, f, mouths, redirects)
        if metric[f] <= rows[f][6]*1000 + .001:
            raise ValueError("Нет подтверждённого вклада озера")
        edits = [(metric[i]/1000, raw[i], final[i], final[i]-raw[i], flags[i], i)
                 for i,r in rows.items() if abs(metric[i]-1000*r[6])>.001 or final[i]!=r[5]]
        with db:
            db.executemany("""UPDATE osm_segments SET upstream_unique_km=?,raw_index=?,river_index=?,
                           index_raised=?,rank_status=? WHERE fid=?""", edits)
            db.execute("UPDATE osm_segments SET headwater_hint=NULL WHERE fid=?", (f,))
        if redirects is not None:
            redirects.update(dict.fromkeys(mouths, rows[f][0]))
        if verified is not None:
            verified[rule["wikidata"]] = f
        result.update(status="applied", rank_changes=sum(final[i]!=r[5] for i,r in rows.items()), osm_id=rows[f][3], fid=f, before=rows[f][5],
                      after=final[f], before_km=rows[f][6], after_km=metric[f]/1000,
                      changed=len(edits), inlet_nodes=sorted(mouths))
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
