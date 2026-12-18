"""Plan print-only headwater growth before splitting any basin."""
from collections import Counter, defaultdict
from contextlib import closing
import sqlite3

from final_rank import intervals, parts, spans


def point(xy):
    return (180.,xy[1]) if xy[0]==-180 else xy


def proposal(r, floor, lines):
    if (floor or len(lines)!=1 or r["headwater_hint"] not in (1,2)
            or r["headwater_hint"]!=r["river_index"]
            or not r["length_m"] or r["length_m"]<=0 or r["upstream_unique_km"] is None
            or not abs(r["upstream_unique_km"]*1000-r["length_m"])<.01
            or any(abs(a[0]-b[0])>180 for a,b in zip(lines[0],lines[0][1:]))):
        return None
    mode,_ = intervals(r,0)
    if mode!="unavailable":
        return None
    start = max(0,r["upstream_unique_km"]*1000-r["length_m"])
    plan = list(spans(start,r["length_m"],r["headwater_hint"]))
    if len(plan)>1 and plan[0][2]==r["river_index"]:
        return plan[-1][2]


def plan_growth(files,rules):
    starts,ends = {},set()
    candidates = []
    for path in files:
        key = path.stem
        external = rules.get(key,{})
        with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True)) as db:
            db.row_factory = sqlite3.Row
            incoming = dict(db.execute("""SELECT node_to,max(river_index) FROM osm_segments
                WHERE waterway='river' AND node_to>0 GROUP BY node_to"""))
            for r in db.execute("SELECT * FROM osm_segments WHERE waterway='river'"):
                lines = parts(r["geom"])
                floor = incoming.get(r["node_from"],0)
                if floor>r["river_index"]:
                    floor = 0
                floor = max(floor,external.get((str(r["osm_id"]),*lines[0][0]),0))
                _,plan = intervals(r,floor)
                rank = plan[0][2] if plan else r["river_index"]
                for line in lines:
                    p = point(line[0])
                    starts[p] = min(rank,starts.get(p,rank))
                    ends.add(point(line[-1]))
                target = proposal(r,floor,lines)
                if target:
                    candidates.append((key,r["fid"],point(lines[0][0]),point(lines[0][-1]),target))
    accepted = defaultdict(dict)
    stats = Counter()
    held = []
    for key,fid,a,b,target in candidates:
        if a in ends or starts.get(b,target)<target:
            reason = "incoming" if a in ends else "downstream_drop"
            held.append(dict(basin=key,fid=fid,start=a,end=b,target=target,reason=reason))
            stats[reason]+=1
        else:
            accepted[key][fid] = target
            stats["connected" if b in starts else "terminal"]+=1
    return accepted,dict(counts=dict(stats),held=held)
