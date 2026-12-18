"""Read-only comparison of calculation, basin print layers and national export."""
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path
import csv
import json
import sqlite3
import tempfile

from final_rank import digest, parts, EPS, spans, split_line, metric
from src.pipeline.progressive_rank import rank_at
import boundary_trial as bt

WORK = Path(__file__).resolve().parents[2] / "work"


def db(path):
    con = sqlite3.connect(path.resolve(strict=True).as_uri()+"?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    return closing(con)


def explain(r, incoming):
    length = r["length_m"]
    total = r["upstream_unique_km"]*1000
    start = max(0, total-length)
    hint = r["headwater_hint"]
    seed = 2 if start < .01 and hint == 2 else 1
    plan = list(spans(start, length, seed))
    end = plan[-1][2]
    if end <= r["river_index"]:
        return "other", plan
    if (not incoming and hint in (1,2) and hint == r["raw_index"] == r["river_index"]
            and abs(total-length) < .01 and end == rank_at(total)):
        return "headwater_override", plan
    if abs(total-1000*2**r["river_index"]) <= EPS:
        return "threshold_precision", plan
    return "metric_rank_conflict", plan


def classify(r, parents, outgoing):
    if not parents:
        return "unmatched"
    if any(v["rank_status"] != "normal" for v in [r,*parents]):
        return "cycle_review"
    if any(v["braid_id"] or v.get("channel_class") in
           ("Боковая протока","Локальная коса","Сложная сеть","Несколько выходов")
           for v in [r,*parents]):
        return "channel_review"
    if outgoing != 1 or len(parents) != 1:
        return "junction_review"
    if r["osm_id"] and r["osm_id"] == parents[0]["osm_id"]:
        return "same_way_drop"
    return "other_way_review"


def write_table(out, name, rows):
    if not rows:
        return
    with (out/(name+".csv")).open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=[*rows[0],"map"], delimiter=";")
        writer.writeheader()
        for r in rows:
            x,y = r["xy"]
            data = dict(r, map=f"https://www.uralla.ru/river-range/#13/{y:.7f}/{x:.7f}")
            data["xy"] = f"{x:.8f}, {y:.8f}"
            writer.writerow({k:("'"+v if isinstance(v,str) and v.lstrip().startswith(("=","+","-","@")) else v)
                             for k,v in data.items()})


def basin(raw, printed, key, unavailable, lower):
    with db(printed) as con:
        missing = set()
        starts = defaultdict(list)
        ends = defaultdict(list)
        for row in con.execute("""SELECT print_source_fid,progressive_status,node_from,node_to,
                                  river_index FROM osm_segments WHERE waterway='river'"""):
            fid,status,a,b,rank = row
            if status == "unavailable":
                missing.add(fid)
            starts[a].append((fid,rank))
            ends[b].append((fid,rank))
    with db(raw) as con:
        parents = defaultdict(list)
        for row in con.execute("SELECT * FROM osm_segments WHERE waterway='river' AND node_to>0"):
            r = dict(row)
            del r["geom"]
            parents[r["node_to"]].append(r)
        for row in con.execute("SELECT * FROM osm_segments WHERE waterway='river'"):
            r = dict(row)
            fid,a,b = r["fid"],r["node_from"],r["node_to"]
            incoming = parents.get(a,[])
            floor = max((p["river_index"] for p in incoming), default=0)
            if fid not in missing and floor <= r["river_index"]:
                continue
            lines = parts(r["geom"])
            base = dict(basin=key,way=r["osm_id"],name=r["name"],fid=fid,
                        xy=lines[0][0],rank=r["river_index"],raw=r["raw_index"],
                        incoming=floor,km=r["upstream_unique_km"],length_m=r["length_m"])
            first, = [v for f,v in starts[a] if f == fid]
            if floor > r["river_index"]:
                before = max(v for _,v in ends[a])
                lower.append(dict(base,category=classify(r,incoming,len(starts[a])),
                                  parents=",".join(str(p["osm_id"]) for p in incoming),
                                  status=r["rank_status"],printed_in=before,printed_out=first,
                                  printed_drop=before-first))
            if fid in missing:
                if (len(lines)!=1 or any(abs(u[0]-v[0])>180 for u,v in zip(lines[0],lines[0][1:]))
                        or r["length_m"] is None or r["length_m"]<=EPS
                        or r["upstream_unique_km"] is None):
                    why,plan = "geometry_or_metric",[(0,0,first)]
                else:
                    why,plan = explain(r,incoming)
                trial = plan[-1][2]
                downstream = min((v for _,v in starts[b]),default=None) if b and b>0 else None
                risk = "open_end" if downstream is None else (
                    "drop" if trial>downstream else "continuous")
                if why == "headwater_override":
                    paths = split_line(lines[0],plan,metric())
                    if (len(paths)!=len(plan) or paths[0][0]!=lines[0][0] or
                        paths[-1][-1]!=lines[0][-1] or any(u[-1]!=v[0] for u,v in zip(paths,paths[1:]))):
                        raise ValueError((key,fid))
                unavailable.append(dict(base,category=why,hint=r["headwater_hint"],
                                        printed=first,trial_start=plan[0][2],trial_end=trial,
                                        next_rank=downstream,risk=risk))


def identity(r):
    return str(r["way"]),tuple(map(str,r["basins"])),tuple(r["xy"]),tuple(r["before"])


def sources(rows, folder, meta):
    from types import SimpleNamespace
    from boundary_next import confirm
    from osgeo import ogr
    ogr.UseExceptions()
    wanted = defaultdict(set)
    for r in rows:
        for i,key in enumerate(r["basins"]):
            wanted[str(key)].add((str(r["way"]),tuple(r["xy"]),-1 if i==0 else 0))
    hits = defaultdict(list)
    for key,targets in wanted.items():
        ways = {w for w,_,_ in targets}
        with db(folder/(key+".gpkg")) as con:
            for fid,way,geom in con.execute(
                    "SELECT fid,osm_id,geom FROM osm_segments WHERE waterway='river'"):
                if str(way) not in ways:
                    continue
                for line in parts(geom):
                    for i in (-1,0):
                        if line and (str(way),line[i],i) in targets:
                            hits[key,str(way),line[i],i].append(
                                SimpleNamespace(basin=key,way=way,last=line[-1],fid=fid))
    cache = {}
    for r in rows:
        a,b = map(str,r["basins"])
        w,p = str(r["way"]),tuple(r["xy"])
        left,right = hits[a,w,p,-1],hits[b,w,p,0]
        r["source"] = (confirm(r,left[0],right[0],folder,meta,cache)
                       if len(left)==len(right)==1 else "ambiguous")
    cache.clear()


def main():
    run = (WORK/"current").resolve(strict=True)
    meta = bt.read(run/"http/current.json")
    release = meta["release"]
    folder = run/"http/downloads"/release
    files = [folder/(str(item["id"])+".gpkg") for item in meta["basins"]]
    if meta.get("print_version") != 1 or not files:
        raise ValueError("Требуется печатный выпуск v1")
    out = Path(tempfile.mkdtemp(prefix="rank-review-",dir=WORK/"reports"))
    print("Отчёт",out,release,flush=True)
    merged = folder/"all.gpkg"
    if digest([merged]) != meta["print_digest"] or digest(files) != meta["print_digest"]:
        raise ValueError("Геометрия или ранги печатного выпуска не совпадают")
    missing,lower = [],[]
    for i,path in enumerate(files,1):
        basin(run/"calculation"/path.name,path,path.stem,missing,lower)
        if i%100==0:
            print(i,"/",len(files),flush=True)
    write_table(out,"thresholds",sorted(missing,key=lambda r:r["rank"]-r["trial_end"]))
    write_table(out,"drops",sorted(lower,key=lambda r:-r["printed_drop"]))
    boundary = bt.audit(merged)
    previous = bt.read(run.parent/"boundary-release.json")
    same = (previous["release"]==release and
            Counter(map(identity,boundary))==Counter(map(identity,previous["candidates"])))
    sources(boundary,folder,meta)
    for r in boundary:
        r["decision"] = ("delta_review" if r["delta_review"] else
                         "source_review" if r["source"]!="confirmed" else
                         "continuous_way_drop" if r["category"]=="same_way" and not r["branches"]
                         else "topology_review")
    write_table(out,"boundaries",boundary)
    expected = meta["progressive_ranks"]
    ok = (same and len(missing)==expected.get("unavailable",0) and
          len(lower)==expected.get("lower_in_graph",0) and (WORK/"current").resolve()==run)
    result = dict(release=release,consistent=ok,basins=len(files),
                  unavailable=len(missing),reasons=dict(Counter(r["category"] for r in missing)),
                  trial=dict(Counter(r["risk"] for r in missing if r["category"]=="headwater_override")),
                  lower=len(lower),printed_drops=sum(r["printed_drop"]>0 for r in lower),
                  categories=dict(Counter(r["category"] for r in lower)),
                  boundaries=len(boundary),same_boundaries=same,
                  source_checks=dict(Counter(r["source"] for r in boundary)),
                  decisions=dict(Counter(r["decision"] for r in boundary)))
    summary = json.dumps(result,ensure_ascii=False,indent=2)
    (out/"summary.json").write_text(summary+"\n")
    print(summary,"\nОтчёт",out)
    if not ok:
        raise ValueError("Расхождение с опубликованным выпуском")


if __name__=="__main__":
    main()
