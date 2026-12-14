"""Audit directed rank continuity within independent finished catchments."""
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path
import json
import re
import tempfile
import shutil
import sqlite3

from osgeo import ogr
import night_basins as night
import lake_transfer as lake
from water_geometry import parts, distance

MICRO_M = 1e-6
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


def scan(path, key, report, plan=None):
    tiny = []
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
            if gap is not None:
                item["properties"].update(parent_x=xy(a,0)[0], parent_y=xy(a,0)[1],
                                          child_x=xy(b,1)[0], child_y=xy(b,1)[1])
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
                        if (gap <= MICRO_M and str(rows[a][3]).isdigit() and
                                int(rows[a][3]) > 0 and abs(xy(a,1)[0]-xy(b,0)[0]) < 1e-9):
                            tiny.append((a,b,gap))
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
    if plan is not None:
        plan.extend(eligible_pairs(rows,incoming,outgoing,tiny,gates))
    return findings, control


def eligible_pairs(rows, incoming, outgoing, tiny, gates):
    # All matches participate in ambiguity checks, even those without a visible drop.
    left = Counter(a for a,b,gap in tiny)
    right = Counter(b for a,b,gap in tiny)
    accepted = []
    rejected = []
    for a,b,gap in tiny:
        end, start = rows[a][1], rows[b][0]
        if (left[a] != 1 or right[b] != 1 or len(incoming[end]) != 1 or
                len(outgoing[start]) != 1 or b in gates or a in gates or
                any(rows[i][9] == "cycle_component" for i in (a,b))):
            rejected.append((a,b,gap,"ambiguous"))
            continue
        # A sink and a source may also be the open ends of a loop.
        stack, seen = [rows[b][1]], set()
        while stack and end not in seen:
            node = stack.pop()
            if node not in seen:
                seen.add(node)
                stack.extend(rows[i][1] for i in outgoing.get(node, ()))
        if end in seen:
            rejected.append((a,b,gap,"cycle"))
            continue
        outgoing[end] = [b]
        accepted.append((a,b,gap))
    return accepted,rejected


def repair_copy(path, key, report, plan, target):
    """Join graph nodes on a private copy. Keep gates, saved geometry and old rank floors."""
    pairs, rejected = plan
    info = dict(candidates=len(pairs)+len(rejected), joined=0, rejected=rejected, links=[])
    if not pairs:
        return info
    rows, incoming = lake.channels.graph(path, basin=key)
    gates = [(g["parent"],g["side"],g["reason"]) for g in report["gates"]]
    linked = rows.copy()
    for a,b,gap in pairs:
        end = rows[a][1]
        linked[b] = (end,*rows[b][1:])
    links = lake.countergraph(linked, gates)
    try:
        metric, raw, final, flags = lake.recompute(linked, incoming, gates, links)
    except ValueError as exc:
        return dict(info, reason=str(exc), rejected=rejected+[(a,b,g,"review") for a,b,g in pairs])
    for a,b,gap in pairs:
        if metric[b]+.001 < metric[a]+rows[b][2] or final[b] < final[a]:
            raise ValueError(f"Не восстановлен вклад {a} → {b}")
        info["links"].append(dict(way=rows[b][3],name=rows[b][8],parent=a,child=b,gap_m=gap,
            before=rows[b][5],corrected=final[b],before_km=rows[b][6],corrected_km=metric[b]/1000))
    with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
        dest = Path(tmp)/"candidate.gpkg"
        shutil.copyfile(path,dest)
        with closing(sqlite3.connect(dest)) as db, db:
            info["changed"] = lake.write_edits(db, rows, pairs[0][1], metric, raw, final, flags)
            db.executemany("UPDATE osm_segments SET node_from=?,headwater_hint=NULL WHERE fid=?",
                           [(rows[a][1],b) for a,b,_ in pairs])
        with closing(sqlite3.connect(dest)) as db:
            db.execute("ATTACH DATABASE ? AS original",(path.resolve().as_uri()+"?mode=ro",))
            if db.execute("""SELECT 1 FROM osm_segments x LEFT JOIN original.osm_segments y ON x.fid=y.fid
                             WHERE x.geom IS NOT y.geom LIMIT 1""").fetchone():
                raise ValueError("Изменилась геометрия")
        dest.replace(target)
    return dict(info, joined=len(pairs), rank_changes=sum(final[i]!=r[5] for i,r in rows.items()))


def control_result(control, fixed, after):
    if len(control)!=1:
        return dict(status="review",count=len(control))
    p = control[0]["properties"]
    link = next((r for r in fixed["links"] if r["child"]==p["child"]),None)
    current = after[0]["properties"] if len(after)==1 else None
    if not current or current["kind"]=="way_gap" or current["loss"] or current["rank_drop"] or current["after"]<10:
        return dict(p,status="review",reason=fixed.get("reason","Стык не подтверждён"))
    return dict(p,status="applied" if link else "connected", corrected=current["after"],
                corrected_km=current.get("after_km"))


def normalize(path, key, report, target):
    plan = []
    issues, control = scan(path,key,report,plan)
    fixed = repair_copy(path,key,report,plan,target)
    after, checkpoint = scan(target,key,report) if fixed["joined"] else (issues,control)
    if key == YEN:
        fixed["yenisei"] = control_result(control,fixed,checkpoint)
    return issues,after,fixed,control


def check_new_run(base, run, key=YEN):
    path = run/"candidate.gpkg"
    _,_,fixed,control = normalize(path,key,night.read(run/"comparison.json"),path)
    if fixed["candidates"]:
        night.save(run/"precision.json",fixed)
    if key == YEN:
        night.save(run/"yenisei-control.geojson",dict(type="FeatureCollection",features=control))
        night.save(run/"yenisei.json",fixed["yenisei"])
        return fixed["yenisei"]
    return fixed


def audit(base, out):
    ids = night.read(base/"masks/plan.json")["ids"]
    if not ids or len(ids) != len(set(ids)) or YEN not in ids:
        raise ValueError("Неполный план")
    summary = dict(total=len(ids), checked=0, empty=0, issues=Counter(), errors={})
    points, remaining = [], []
    changes = {}
    summary.update(remaining=Counter(),resolved=0,new_issues=0,joined=0, micro_candidates=0, corrected_basins=0)
    for n,key in enumerate([YEN]+[i for i in ids if i!=YEN],1):
        try:
            run = read_run(base,key)
            if run is None:
                summary["empty"] += 1
                continue
            target = out/("yenisei.gpkg" if key==YEN else f"national-{key}.gpkg")
            issues, after, fixed, control = normalize(run/"candidate.gpkg",key,night.read(run/"comparison.json"),target)
            if fixed["candidates"]:
                changes[key] = dict(fixed, version=run.name)
            summary["micro_candidates"] += fixed["candidates"]
            summary["joined"] += fixed["joined"]
            summary["corrected_basins"] += bool(fixed["joined"])
            summary["remaining"].update(item["properties"]["kind"] for item in after)
            def ids_of(items):
                return {(r["properties"]["parent"],r["properties"]["child"]) for r in items}
            old, new = ids_of(issues), ids_of(after)
            summary["resolved"] += len(old-new)
            summary["new_issues"] += len(new-old)
            remaining.extend(after)
            summary["checked"] += 1
            summary["issues"].update(item["properties"]["kind"] for item in issues)
            points.extend(issues)
            if key == YEN:
                night.save(out/"yenisei-control.geojson",dict(type="FeatureCollection",features=control))
                summary["yenisei"] = fixed["yenisei"]
                night.say("Енисей "+str(summary["yenisei"]))
        except (ValueError, KeyError, OSError, RuntimeError, sqlite3.Error) as exc:
            summary["errors"][key] = str(exc)
            night.say(f"Ошибка {key} {exc}")
        if n%100 == 0:
            night.say(f"Проверено {n}/{len(ids)}")
    night.save(out/"continuity.geojson",dict(type="FeatureCollection",features=points))
    import gap_review
    summary["gap_causes"] = gap_review.review(base, out, remaining)
    for field in ("direction", "detail", "mask_review"):
        summary[field] = Counter(i["properties"][field] for i in remaining if field in i["properties"])
    night.save(out/"remaining.geojson",dict(type="FeatureCollection",features=remaining))
    night.save(out/"precision.json",changes)
    night.save(out/"continuity.json",summary)
    return summary
