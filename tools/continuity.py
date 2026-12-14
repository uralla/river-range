"""Audit directed rank continuity within independent finished catchments."""
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path
import json
import math
import re
import tempfile
import shutil
import sqlite3

from osgeo import ogr
import night_basins as night
import lake_transfer as lake
from water_geometry import parts, distance

YEN = 3080004740
WAY = "76080932"
POINT = (88.07917, 63.06270)


def read_run(base, key):
    folder = base / "basins" / str(key)
    done = night.read(folder / "done.json")
    if done["id"] != str(key) or (folder / "failed.json").exists():
        raise ValueError(f"Расчёт {key} не завершён")
    if done["empty"]:
        return None
    if not re.fullmatch(r"run-\d+", done["version"]) or not night.valid(folder, done):
        raise ValueError(f"Несовпадение версии или SHA-256 {key}")
    return folder / done["version"]


def feature(xy, **fields):
    return dict(type="Feature", geometry=dict(type="Point", coordinates=xy), properties=fields)


def scan(path, key, report):
    rows, incoming = lake.channels.graph(path, basin=key)
    outgoing, by_way = defaultdict(list), defaultdict(list)
    for i, row in rows.items():
        outgoing[row[0]].append(i)
        if row[3]:
            by_way[row[3]].append(i)
    gates = {g["side"] for g in report["gates"]}
    findings, control = [], []
    with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro", uri=True)) as db:
        ends = {}
        def xy(i, end):
            if i not in ends:
                blob = db.execute("SELECT geom FROM osm_segments WHERE fid=?", (i,)).fetchone()[0]
                line = parts(blob)[0]
                ends[i] = line[0], line[-1]
            return ends[i][end]

        def check(a, b, gap=None):
            left, right = rows[a], rows[b]
            shared = bool(left[3]) and left[3] == right[3]
            rank_drop = left[5] > right[5]
            loss = left[6] > right[6] + 1e-6
            target = key == YEN and shared and left[3] == WAY and distance(xy(b,0), POINT) < 100
            if not (target or rank_drop or loss):
                return
            if b in gates and not shared:
                return
            confluence = len(incoming[left[1]]) > 1
            kind = ("way_gap" if gap is not None else "same_way" if shared else
                    "after_join" if confluence and len(outgoing[left[1]]) == 1 else "junction")
            item = feature(xy(b,0), basin=str(key), kind=kind, name=right[8], way=right[3],
                           from_way=left[3], parent=a, child=b, before=left[5], after=right[5],
                           before_km=left[6], after_km=right[6], gap_m=gap,
                           loss=loss, rank_drop=rank_drop, gate=b in gates, join=confluence,
                           from_lon=xy(a,1)[0], from_lat=xy(a,1)[1])
            if target:
                control.append(item)
            if rank_drop or loss:
                findings.append(item)

        for node, parents in incoming.items():
            for a in parents:
                for b in outgoing.get(node, ()):
                    if a != b:
                        check(a,b)
        # Compare only terminal and initial segments of the very same OSM way.
        for ids in by_way.values():
            if len(ids) < 2:
                continue
            heads = [i for i in ids if rows[i][0] not in incoming]
            if not heads:
                continue
            for a in ids:
                if rows[a][1] in outgoing:
                    continue
                for b in heads:
                    if a != b:
                        gap = distance(xy(a,1), xy(b,0))
                        if gap <= 100:
                            check(a,b,gap)
        # A later snapshot may contain a single unsplit reach through the checkpoint.
        if key == YEN and not control:
            point = ogr.Geometry(ogr.wkbPoint)
            point.AddPoint_2D(*POINT)
            for i in by_way.get(WAY, ()):
                row = rows[i]
                if row[5] < 10 or row[8] != "Енисей":
                    continue
                blob = db.execute("SELECT geom FROM osm_segments WHERE fid=?", (i,)).fetchone()[0]
                line = ogr.Geometry(ogr.wkbLineString)
                for coord in parts(blob)[0]:
                    line.AddPoint_2D(*coord)
                if (line.Distance(point) < .00008 and
                        min(distance(xy(i,k),POINT) for k in (0,1)) > 100):
                    control.append(feature(POINT, basin=str(key), kind="unsplit", way=WAY,
                                           child=i, before=row[5], after=row[5], gap_m=None,
                                           loss=False, rank_drop=False))
    return findings, control


def position(points, xy):
    offset, best, nearest = 0, math.inf, None
    for a,b in zip(points, points[1:]):
        dx,dy = b[0]-a[0], b[1]-a[1]
        length = math.hypot(dx,dy)
        if length == 0:
            continue
        t = min(1,max(0,((xy[0]-a[0])*dx+(xy[1]-a[1])*dy)/length**2))
        error = math.hypot(a[0]+t*dx-xy[0], a[1]+t*dy-xy[1])
        if error < best:
            best,nearest = error,offset+t*length
        offset += length
    return nearest if best < 1e-8 else None


def source_link(base, start, end):
    # A connector must be supported by the original uncut directed way.
    ds = ogr.Open(str(base/"waterways.gpkg"))
    layer = ds.GetLayerByName("waterways")
    layer.SetSpatialFilterRect(POINT[0]-.01, POINT[1]-.01, POINT[0]+.01, POINT[1]+.01)
    hits = []
    for row in layer:
        if str(row["osm_id"]) != WAY or row["waterway"] != "river":
            continue
        geom = row.GetGeometryRef()
        if ogr.GT_Flatten(geom.GetGeometryType()) != ogr.wkbLineString or not geom.IsSimple():
            continue
        offsets = [position(geom.GetPoints(), xy) for xy in (start,end)]
        if None not in offsets and 0 <= offsets[0] <= offsets[1]:
            hits.append(offsets[1]-offsets[0])
    if len(hits) != 1 or hits[0] > .0002:
        return False
    mask = night.read(base/"masks"/f"{YEN}.geojson")["features"][0]["geometry"]
    shape = ogr.CreateGeometryFromJson(json.dumps(mask))
    if start == end:
        p = ogr.Geometry(ogr.wkbPoint)
        p.AddPoint_2D(*start)
        return shape.Contains(p)
    link = ogr.Geometry(ogr.wkbLineString)
    for xy in (start,end):
        link.AddPoint_2D(*xy)
    return shape.Contains(link) and not shape.Boundary().Intersects(link)


def yen_trial(base, run, control, out):
    if len(control) != 1:
        return dict(status="review", reason="Стык не найден однозначно", count=len(control))
    item = control[0]
    p = item["properties"]
    result = dict(p, status="review")
    if p["kind"] != "way_gap" and not (p["loss"] or p["rank_drop"]) and p["after"] >= 10:
        return dict(result, status="connected")
    if (p["kind"] != "way_gap" or p["gap_m"] > 5 or p["gate"] or
            not p["loss"] or p["before"] < 10 or p["name"] != "Енисей"):
        return dict(result, reason="Требуется проверка узла или развилки")
    start = (p["from_lon"], p["from_lat"])
    end = item["geometry"]["coordinates"]
    if not source_link(base, start, end):
        return dict(result, reason="Не подтверждено исходной линией или пересечён водораздел")
    path = run/"candidate.gpkg"
    rows, incoming = lake.channels.graph(path, basin=YEN)
    a, b = p["parent"], p["child"]
    if len(incoming[rows[a][1]]) != 1 or any(rows[i][9] == "cycle_component" for i in (a,b)):
        return dict(result, reason="Сложный стык")
    gates = [(g["parent"],g["side"],g["reason"]) for g in night.read(run/"comparison.json")["gates"]]
    metric, raw, ranks, flags = lake.transfer(rows, incoming, gates, b, {rows[a][1]})
    if ranks[b] < ranks[a] or metric[b] < metric[a] or ranks[b] < p["before"]:
        raise ValueError("Разрыв сохранился")
    dest = out/"yenisei.gpkg"
    shutil.copyfile(path, dest)
    with closing(sqlite3.connect(dest)) as db, db:
        changed = lake.write_edits(db, rows, b, metric, raw, ranks, flags)
        # Persist only the verified topological link, never move the coordinates.
        db.execute("UPDATE osm_segments SET node_from=? WHERE fid=?", (rows[a][1], b))
    _, verified = scan(dest, YEN, night.read(run/"comparison.json"))
    if len(verified) != 1 or any(verified[0]["properties"][k] for k in ("loss","rank_drop")):
        raise ValueError("Повторная проверка не подтвердила стык")
    return dict(result, status="applied", corrected=ranks[b], corrected_km=metric[b]/1000,
                changed=changed, rank_changes=sum(ranks[i]!=r[5] for i,r in rows.items()))


def check_new_run(base, run):
    # This is still a private staging directory, before downstream lake accumulation.
    path = run/"candidate.gpkg"
    _, control = scan(path, YEN, night.read(run/"comparison.json"))
    night.save(run/"yenisei-control.geojson",dict(type="FeatureCollection",features=control))
    with tempfile.TemporaryDirectory(dir=run) as tmp:
        folder = Path(tmp)
        result = yen_trial(base,run,control,folder)
        if result["status"] == "applied":
            (folder/"yenisei.gpkg").replace(path)
    night.save(run/"yenisei.json",result)
    return result


def audit(base, out):
    ids = night.read(base/"masks/plan.json")["ids"]
    if not ids or len(ids) != len(set(ids)) or YEN not in ids:
        raise ValueError("Неполный план")
    summary = dict(total=len(ids), checked=0, empty=0, issues=Counter(), errors={})
    points = []
    for n,key in enumerate([YEN]+[i for i in ids if i!=YEN],1):
        try:
            run = read_run(base,key)
            if run is None:
                summary["empty"] += 1
                continue
            issues, control = scan(run/"candidate.gpkg",key,night.read(run/"comparison.json"))
            summary["checked"] += 1
            summary["issues"].update(item["properties"]["kind"] for item in issues)
            points.extend(issues)
            if key == YEN:
                night.save(out/"yenisei-control.geojson",dict(type="FeatureCollection",features=control))
                summary["yenisei"] = yen_trial(base,run,control,out)
                night.say("Енисей "+str(summary["yenisei"]))
        except (ValueError, KeyError, OSError, RuntimeError, sqlite3.Error) as exc:
            summary["errors"][key] = str(exc)
            night.say(f"Ошибка {key} {exc}")
        if n%100 == 0:
            night.say(f"Проверено {n}/{len(ids)}")
    night.save(out/"continuity.geojson",dict(type="FeatureCollection",features=points))
    night.save(out/"continuity.json",summary)
    return summary
