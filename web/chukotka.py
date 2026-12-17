"""Read-only local investigation of river discontinuities near Chukotka."""
from collections import Counter, defaultdict
from functools import lru_cache
import heapq
import json
import math
from pathlib import Path
import tempfile

from osgeo import ogr, gdal
from isolation import line_parts
from lazy_tiles import Tiles
from seam_ranks import HALF, read, tile_rows

WORK = Path(__file__).resolve().parents[2] / "work"
FOCUS = (-179.99586, 68.51377)
OVERVIEW = (-179.9086, 68.4646)


def distance(a,b):
    dx = (a[0]-b[0]+180)%360-180
    return 111195*math.hypot(dx*math.cos(math.radians((a[1]+b[1])/2)),a[1]-b[1])


def node(p):
    return (-180 if p[0]==180 else p[0],p[1])


def lines(db, name):
    ds = ogr.Open(str(db),0)
    layer = ds.GetLayerByName(name)
    seen = set()
    for w,e in ((176,180),(-180,-176)):
        layer.SetSpatialFilterRect(w,62,e,73)
        for f in layer:
            if f.GetFID() in seen or f["waterway"]!="river":
                continue
            seen.add(f.GetFID())
            fields = f.items()
            for geom in line_parts(f.GetGeometryRef()):
                pts = [p[:2] for p in geom.GetPoints()]
                if len(pts)<2:
                    continue
                yield dict(way=str(f["osm_id"]), name=f["name"], basin=str(f["basin_id"]),
                           start=pts[0], end=pts[-1], rank=f["river_index"],
                           base=fields.get("baseline_rank"), isolated=bool(fields.get("isolated")),
                           mode=fields.get("progressive_status"), status=fields.get("rank_status"),
                           km=fields.get("upstream_unique_km"), braid=fields.get("braid_id"),
                           length=sum(distance(a,b) for a,b in zip(pts,pts[1:])))


def trace(edges,adj,first,side):
    pending = [(0,first)]
    visited = {}
    while pending:
        d,i = heapq.heappop(pending)
        if i in visited or d>50000:
            continue
        visited[i] = round(d,1)
        edge = edges[i]
        for j in adj.get(node(edge[side]),()):
            heapq.heappush(pending,(d+edge["length"],j))
    return list(visited.items())


def key(edge,side):
    return edge["basin"],edge["way"],edge[side]


def lookup(rows):
    out = defaultdict(list)
    for r in rows:
        for side in ("start","end"):
            out[side,key(r,side)].append(r["rank"])
    return out


def candidates(edges):
    starts, ends, ways = defaultdict(list),defaultdict(list),defaultdict(list)
    for i,r in enumerate(edges):
        starts[node(r["start"])].append(i)
        ends[node(r["end"])].append(i)
        ways[r["way"]].append(i)
    # Unmatched starts can be a new headwater, a reversed way or a gap.
    # Record them separately without creating a graph edge.
    for i,r in enumerate(edges):
        p = r["start"]
        if not ends.get(node(p)) and min(distance(p,FOCUS),distance(p,OVERVIEW))<12000:
            yield dict(up=None,down=i,flags=["start"],focus_m=round(distance(p,FOCUS)),
                       overview_m=round(distance(p,OVERVIEW)),traces=[trace(edges,starts,i,"end")])
    for i,r in enumerate(edges):
        p = r["end"]
        if abs(p[0])<178 or not 63<=p[1]<=72:
            continue
        exact = starts.get(node(p),[])
        nearby = [j for j in ways[r["way"]] if j!=i and j not in exact
                  and distance(p,edges[j]["start"])<=250] if not exact else []
        local = min(distance(p,FOCUS),distance(p,OVERVIEW))
        for j in exact+nearby:
            if i==j:
                continue
            s = edges[j]
            flags = []
            if abs(p[0])==180:
                flags.append("180")
            if j in nearby:
                flags.append("gap")
            if r["basin"]!=s["basin"]:
                flags.append("boundary")
            if r["rank"]>s["rank"]:
                flags.append("drop")
            if r["isolated"]!=s["isolated"]:
                flags.append("color")
            if len(exact)>1:
                flags.append("fork")
            if not flags and local>1500:
                continue
            yield dict(up=i,down=j,flags=flags,focus_m=round(distance(p,FOCUS)),
                       overview_m=round(distance(p,OVERVIEW)),gap_m=round(distance(p,s["start"]),3),
                       traces=([trace(edges,ends,i,"start"),trace(edges,starts,j,"end")]
                               if local<15000 or "drop" in flags or "180" in flags or nearby else []))
        if not exact and not nearby and (local<15000 or abs(p[0])==180):
            yield dict(up=i,down=None,flags=["end"],focus_m=round(distance(p,FOCUS)),
                       overview_m=round(distance(p,OVERVIEW)),traces=[trace(edges,ends,i,"start")])


class Probe:
    """Use cached local bytes if present. Render misses in temporary space only."""
    def __init__(self,run,tmp):
        self.run = run
        self.meta = read(run/"http/current.json")
        self.release = self.meta["release"]
        store = Path(tmp)/self.release
        store.mkdir()
        name = self.release+".gpkg"
        (store/name).symlink_to(run/"index"/name)
        self.server = Tiles(run/"http",store)
        self.counts = Counter()

    def get(self,release,z,x,y):
        path = self.run/"index/cache"/release/str(z)/str(x)/f"{y}.mvt"
        if path.is_file():
            self.counts["cached"]+=1
            return path.read_bytes(),"cached"
        self.counts["rendered"]+=1
        return self.server.get(release,z,x,y)

    @lru_cache(maxsize=96)
    def rows(self,z,x,y):
        return tile_rows(self,self.release,z,x,y)

    def ranks(self,r,side,z):
        lon,lat = r[side]
        n = 1<<z
        mx = HALF*lon/180
        my = 6378137*math.asinh(math.tan(math.radians(lat)))
        x = min(n-1,max(0,math.floor((lon+180)*n/360)))
        y = math.floor((1-my/HALF)*n/2)
        tol = 2*HALF/n/4096*1.1
        return sorted({(f.get("river_index"),bool(f.get("isolated")))
                       for (a,b),f in self.rows(z,x,y)
                       if str(f.get("osm_id"))==r["way"] and str(f.get("basin_id"))==r["basin"]
                       and abs(a-mx)<=tol and abs(b-my)<=tol},key=str)

def scan(run):
    meta = read(run/"http/current.json")
    release = meta["release"]
    print("Читаю",release,flush=True)
    index = list(lines(run/"index"/(release+".gpkg"),"main"))
    raw = lookup(lines(run/"http/downloads"/release/"all.gpkg","osm_segments"))
    for r in index:
        for side in ("start","end"):
            r["gpkg_"+side] = raw.get((side,key(r,side)),[])
    return index


def main():
    gdal.UseExceptions()
    ogr.UseExceptions()
    active = (WORK/"current").resolve(strict=True)
    prev = Path(read(active.parent/"publication.json")["previous"]).resolve()
    out = Path(tempfile.mkdtemp(prefix="chukotka-",dir=WORK/"reports"))
    print("Отчёт",out,flush=True)
    edges = scan(active)
    previous = scan(prev) if (prev/"http/current.json").exists() else []
    old = lookup(previous)
    for r in edges:
        for side in ("start","end"):
            r["old_"+side] = old.get((side,key(r,side)),[])
    changes = [i for i,r in enumerate(edges) if r["old_start"] and r["rank"] not in r["old_start"]]
    hits = sorted(candidates(edges),key=lambda h:h["focus_m"])
    counts = Counter(k for h in hits for k in h["flags"])
    print("Стыки",dict(counts),"изменений ранга в начале части",len(changes),flush=True)
    report = dict(active=str(active),previous=str(prev),focus=FOCUS,overview=OVERVIEW,
                  changes=changes,edges=edges,previous_edges=previous,hits=hits,counts=counts)
    def save():
        (out/"report.json").write_text(json.dumps(report,ensure_ascii=False))
    save()
    with tempfile.TemporaryDirectory() as tmp:
        probes = {"current":Probe(active,tmp)}
        if previous and prev!=active:
            probes["previous"] = Probe(prev,tmp)
        for h in hits:
            if "180" not in h["flags"] and min(h["focus_m"],h["overview_m"])>12000:
                continue
            for field,side in (("up","end"),("down","start")):
                if h[field] is None:
                    continue
                r = edges[h[field]]
                h[field+"_tiles"] = {
                    name:{z:probe.ranks(r,side,z) for z in range(8,13)}
                    for name,probe in probes.items()}
        report["tiles"] = {name:dict(p.counts) for name,p in probes.items()}
    save()
    print("Тайлы",report["tiles"],"MVT = (ранг, изолирован)")
    if not previous:
        print("Предыдущий выпуск недоступен")
    def describe(h,field,side):
        if h[field] is None:
            return "нет точного стыка"
        r = edges[h[field]]
        return (f"{r['name'] or '—'} way={r['way']} бассейн={r['basin']} "
                f"GPKG={r['gpkg_'+side]} индекс={r['old_'+side]}→{r['rank']} "
                f"isolated={int(r['isolated'])} MVT={h[field+'_tiles']['current']}")
    for h in [v for v in hits if "up_tiles" in v or "down_tiles" in v][:12]:
        print(h["focus_m"],"м",(edges[h["up"]]["end"] if h["up"] is not None else edges[h["down"]]["start"]),h["flags"])
        print("  до",describe(h,"up","end"))
        print("  после",describe(h,"down","start"))
    print("Готово",out/"report.json")


if __name__=="__main__":
    main()
