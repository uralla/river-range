"""Validate and publish the approved Chukotka pilot. Other regions stay offline."""
from collections import Counter, defaultdict
from pathlib import Path
import argparse
import fcntl
import tempfile

from osgeo import ogr
import geofabrik
from geofabrik import night
import boundary_trial as bt
from boundary_trial import am, WORK, read
from chukotka import Probe
from isolation import line_parts
from seam_ranks import inspect

ROOT = WORK/"geofabrik/261207"
PILOT = ROOT/"4a758a5e6577067d61b5"


def pending(rows):
    return [r for r in rows if not r["delta_review"]]


def identity(row):
    return str(row["way"]),tuple(row["basins"]),tuple(row["xy"])


def verify_controls(run,links):
    meta = read(run/"http/current.json")
    release = meta["release"]
    db = run/"index"/(release+".gpkg")
    displayed = defaultdict(list)
    ways = {link["way"] for link in links}
    ds = ogr.Open(str(db),0)
    layer = ds.GetLayerByName("main")
    layer.SetAttributeFilter("osm_id IN ("+",".join("'"+str(int(k))+"'" for k in ways)+")")
    for f in layer:
        for part in line_parts(f.GetGeometryRef()):
            if part.GetPointCount()<2:
                continue
            row = dict(way=str(f["osm_id"]),basin=str(f["basin_id"]),rank=f["river_index"],
                       isolated=bool(f["isolated"]),start=part.GetPoint(0)[:2],
                       end=part.GetPoint(part.GetPointCount()-1)[:2])
            for side in ("start","end"):
                displayed[row["way"],row["basin"],side,row[side]].append(row)
    for link in links:
        point = tuple(link["xy"])
        left,right = map(str,link["basins"])
        incoming = displayed[link["way"],left,"end",point]
        outgoing = displayed[link["way"],right,"start",point]
        if len(incoming)!=1 or len(outgoing)!=1 or incoming[0]["rank"]>outgoing[0]["rank"]:
            raise ValueError(f"Неподтверждённый переход в индексе {link}")
    result = {}
    with tempfile.TemporaryDirectory() as tmp:
        probe = Probe(run,tmp)
        for way,basins in bt.CONTROLS.items():
            link, = [v for v in links if v["way"]==way and tuple(v["basins"])==basins and
                     v["before"][0]>v["before"][1]]
            point = tuple(link["xy"])
            a, = displayed[way,str(basins[0]),"end",point]
            b, = displayed[way,str(basins[1]),"start",point]
            ranks = [a["rank"],b["rank"]]
            if ranks[0]<link["before"][0] or ranks[1]<ranks[0] or a["isolated"] or b["isolated"]:
                raise ValueError(f"Разрыв в индексе {way}: {ranks}")
            tiles = {}
            for z in range(8,13):
                sides = [probe.ranks(a,"end",z),probe.ranks(b,"start",z)]
                tiles[z] = sides
                for expected,found in zip(ranks,sides):
                    if (found or z==12) and found!=[(expected,False)]:
                        raise ValueError(f"Проверка тайла {way} z{z}: {sides}, индекс {ranks}")
            result[way] = dict(index=ranks,tiles=tiles)
            print("Контроль",way,result[way],flush=True)
    return result


def publish(active,live,out,rows):
    result = bt.pilot(PILOT,live,out,use_live=True)
    night.save(out/"pilot.json",result)
    if (result["status"]!="passed" or result["comparison"]!="complete" or
            result["seam"]!=41 or len(result["links"])!=110 or len(result["changed"])!=295):
        raise ValueError("Повторный пилот отличается от согласованного")
    files = {f.stem:f for f in (out/"corrected").glob("*.gpkg")}
    previous = {identity(r) for r in rows}
    def check(run):
        current = read(run.parent/"boundary-source.json")["candidates"]
        printed = read(run.parent/"boundary-release.json")["candidates"]
        if any(str(r["way"]) in bt.CONTROLS for r in printed):
            raise ValueError("Падение ранга в печатном GPKG на контрольной реке")
        added = {identity(r) for r in current}-previous
        if added or {identity(r) for r in current} & {(r["way"],tuple(map(str,r["basins"])),tuple(r["xy"])) for r in result["links"]}:
            raise ValueError(f"Новые падения или не пройден контроль: {list(added)[:5]}")
        controls = verify_controls(run,result["links"])
        seam = inspect(run,read(WORK/"data/basins/antimeridian-context.json"))
        night.save(out/"validation.json",dict(controls=controls,seam=seam))
        if seam["checked"]!=41 or seam["issues"]:
            raise ValueError(f"Стыки 180°: {seam['issues']}")
        if (WORK/"current").resolve()!=active:
            raise ValueError("Рабочий выпуск сменился")
        print("Проверены 41 стык и обе контрольные реки. Осталось переходов в печатном слое",len(printed),flush=True)
    masks = (night.basin_catalog.current(WORK) or WORK/"national/261207")/"masks"
    geofabrik.compose(ROOT,masks,[],update_current=True,seam_check=check,boundary_files=files,verified_transfers=result["links"])


def components(edges):
    parent = {}
    def root(x):
        while parent.setdefault(x,x)!=x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x
    for e in edges:
        parent[root(e.u)] = root(e.v)
    def merge(a,b):
        parent[root(a)] = root(b)
    return root,merge


def confirm(row,a,b,live,meta,cache):
    sources = meta.get("basin_sources",{})
    paths = []
    for key in row["basins"]:
        source = sources.get(str(key),{})
        run = source.get("run")
        path = ROOT/run/"waterways.gpkg" if run else WORK/"national/261207/waterways.gpkg"
        if not path.is_file():
            return "source_missing"
        paths.append(path)
    if paths[0]!=paths[1]:
        return "mixed_sources"
    if paths[0] not in cache:
        cache[paths[0]] = ogr.Open(str(paths[0]),0)
    layer = cache[paths[0]].GetLayerByName("waterways")
    x,y = row["xy"]
    layer.SetSpatialFilterRect(x-1e-7,y-1e-7,x+1e-7,y+1e-7)
    files = {k:live/f"{k}.gpkg" for k in (a.basin,b.basin)}
    left,right = bt.chord(files,a,-2),bt.chord(files,b,1)
    if not left or not right:
        return "geometry"
    matches = sum(bt.directed([p[:2] for p in geom.GetPoints()],left,a.last,right)
                  for f in layer if str(f["osm_id"])==str(a.way) and f["waterway"]=="river"
                  for geom in night.lines(f.GetGeometryRef()))
    return "confirmed" if matches==1 else "source_review"

def national_trial(rows,live,meta,out,accept=None):
    ogr.UseExceptions()
    results = [dict(r,trial="review") for r in pending(rows)]
    eligible = []
    for r in results:
        if r["category"]!="same_way" or r["branches"]:
            r["trial"] = r["category"] if not r["branches"] else "fork"
        else:
            eligible.append(r)
    ids = sorted({int(k) for r in eligible for k in r["basins"]})
    edges = [e for k in ids for e in am.load(live/f"{k}.gpkg",k)]
    possible = {(str(a.way),(str(a.basin),str(b.basin)),a.last):(a,b)
                for a,b in bt.pairs(edges)}
    cache,confirmed = {},[]
    for r in eligible:
        pair = possible.get(identity(r))
        if pair is None:
            r["trial"] = "ambiguous"
            continue
        a,b = pair
        r["trial"] = confirm(r,a,b,live,meta,cache)
        if r["trial"]=="confirmed":
            confirmed.append((r,a,b))
    cache.clear()
    # Group connected transitions, so contributions traverse successive cuts once.
    root,merge = components(edges)
    for _,a,b in confirmed:
        merge(a.v,b.u)
    groups = defaultdict(list)
    for r,a,b in confirmed:
        groups[root(a.v)].append((r,a,b))
    networks = {key:[] for key in groups}
    for e in edges:
        key = root(e.u)
        if key in networks:
            networks[key].append(e)
    changes = []
    for key,group in groups.items():
        network = networks[key]
        links = [(a.last[1],a.v,b.u) for _,a,b in group]
        try:
            if any(abs(x)==180 for e in network for x,y in (e.first,e.last)):
                raise ValueError("Отдельный контроль 180°")
            updates = am.rank_component(network,links)
            values = {(k,item[-1]):item for k,items in updates.items() for item in items}
            if any(v[5]!="normal" for v in values.values()):
                raise ValueError("Цикл в компоненте")
            if accept is not None:
                accept(network,group,values)
        except ValueError as exc:
            for r,_,_ in group:
                r.update(trial="protected",reason=str(exc))
            continue
        for r,a,b in group:
            r.update(trial="simulated",after=[values[e.basin,e.fid][0] for e in (a,b)])
        for e in network:
            rank = values[e.basin,e.fid][0]
            if e.rank!=rank:
                changes.append(dict(basin=e.basin,way=e.way,fid=e.fid,before=e.rank,after=rank))
    summary = dict(Counter(r["trial"] for r in results))
    night.save(out/"national-trial.json",dict(release=meta["release"],summary=summary,
                                              candidates=results,changes=changes))
    print("Россия, вне предполагаемых дельт",len(results),summary,
          "пробных изменений",len(changes),flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--publish-chukotka",action="store_true")
    args = parser.parse_args()
    with (ROOT/"job.lock").open("a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        active = (WORK/"current").resolve(strict=True)
        meta = read(active/"http/current.json")
        live = active/"http/downloads"/meta["release"]
        out = Path(tempfile.mkdtemp(dir=WORK/"reports",prefix="boundary-next-"))
        print("Отчёты",out,flush=True)
        if args.publish_chukotka and meta["release"]!="ru-20261217-192300-808210608":
            raise ValueError("Сменился исходный выпуск, повторная публикация остановлена")
        rows = bt.report(live/"all.gpkg",out/"before.json",night.save,meta["release"])
        if args.publish_chukotka and (len(rows)!=1940 or len(pending(rows))!=567):
            raise ValueError("Изменился исходный набор переходов")
        national_trial(rows,live,meta,out)
        if args.publish_chukotka:
            publish(active,live,out,rows)


if __name__=="__main__":
    main()
