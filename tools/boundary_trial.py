"""Offline pilot on independent catchment results. Never publish or mutate a release."""
from collections import Counter, defaultdict
from contextlib import closing
import json
import math
from pathlib import Path
import sqlite3
import tempfile

import antimeridian as am
from water_geometry import parts

WORK = Path(__file__).resolve().parents[2] / "work"
CONTROLS = {"288631250": (3080011930,3080011920), "1214967488": (3080011910,3080011920)}


def read(path):
    return json.loads(path.read_text())


def connect(path):
    return closing(sqlite3.connect(path.resolve(strict=True).as_uri()+"?mode=ro",uri=True))


def directed(line, before, point, after):
    """Both local chords must follow one unambiguous original OSM line."""
    def measure(p):
        positions = []
        for i,(a,b) in enumerate(zip(line,line[1:])):
            dx,dy = b[0]-a[0],b[1]-a[1]
            if not (dx or dy) or abs(dx)>180:
                continue
            t = max(0,min(1,((p[0]-a[0])*dx+(p[1]-a[1])*dy)/(dx*dx+dy*dy)))
            if math.hypot(p[0]-a[0]-t*dx,p[1]-a[1]-t*dy)<1e-10:
                positions.append(i+t)
        if positions and max(positions)-min(positions)<1e-7:
            return positions[0]
    a,b,c = map(measure,(before,point,after))
    def same_segment(lo,hi):
        return math.floor(lo+1e-8)==math.ceil(hi-1e-8)-1
    return None not in (a,b,c) and a<b<c and same_segment(a,b) and same_segment(b,c)


def pairs(edges):
    starts,ends = defaultdict(list),defaultdict(list)
    degree = Counter()
    for e in edges:
        starts[e.first].append(e)
        ends[e.last].append(e)
        degree.update((e.u,e.v))
    for p in sorted(starts.keys() & ends.keys()):
        if abs(p[0])>=180 or len(starts[p])!=1 or len(ends[p])!=1:
            continue
        a,b = ends[p][0],starts[p][0]
        if (a.basin!=b.basin and a.way and str(a.way).isdigit() and str(a.way)==str(b.way)
                and degree[a.v]==degree[b.u]==1):
            yield a,b


def sources(path,ways):
    from osgeo import ogr
    import night_basins as night
    ogr.UseExceptions()
    ds = ogr.Open(str(path),0)
    layer = ds.GetLayerByName("waterways")
    result = defaultdict(list)
    if ways:
        layer.SetAttributeFilter("osm_id IN ("+",".join("'"+k+"'" for k in sorted(ways))+")")
        for f in layer:
            if f["waterway"]=="river":
                for geom in night.lines(f.GetGeometryRef()):
                    result[str(f["osm_id"])].append([p[:2] for p in geom.GetPoints()])
    return result


def chord(files,e,i):
    with connect(files[e.basin]) as db:
        blob, = db.execute("SELECT geom FROM osm_segments WHERE fid=?",(e.fid,)).fetchone()
    lines = parts(blob)
    if len(lines)==1 and len(lines[0])>=2:
        return lines[0][i]


def fingerprints(path):
    """Use ordered vertices, independent of GPKG headers, FIDs and node numbers."""
    from hashlib import sha256
    from struct import pack
    with connect(path) as db:
        for fid,way,blob in db.execute("SELECT fid,osm_id,geom FROM osm_segments WHERE waterway='river'"):
            digest = sha256()
            for line in parts(blob):
                digest.update(pack("<Q",len(line)))
                for point in line:
                    digest.update(pack("<dd",*point))
            yield fid,(str(way),digest.digest())


def match(source,live):
    left = list(fingerprints(source))
    counts = Counter(key for _,key in left)
    right = defaultdict(list)
    for fid,key in fingerprints(live):
        right[key].append(fid)
    return {fid:right[key][0] for fid,key in left if counts[key]==1 and len(right.get(key,()))==1}


def stage_copies(out,files,edits):
    """Only sandbox copies of the independent pilot, never production inputs."""
    import shutil
    with tempfile.TemporaryDirectory(dir=out) as tmp:
        stage = Path(tmp)/"corrected"
        stage.mkdir()
        for basin,values in edits.items():
            dest = stage/f"{basin}.gpkg"
            shutil.copyfile(files[basin],dest)
            with closing(sqlite3.connect(dest)) as db,db:
                cap = db.execute("SELECT coalesce(max(braid_id),0) FROM osm_segments").fetchone()[0]
                updates = [(a,b,c,None if d is None else cap+1+d,e,f,g)
                           for a,b,c,d,e,f,g in values]
                db.executemany("""UPDATE osm_segments SET river_index=?,raw_index=?,upstream_unique_km=?,
                    braid_id=?,index_raised=?,rank_status=? WHERE fid=?""",updates)
                if db.total_changes!=len(values) or db.execute("PRAGMA quick_check").fetchone()!=("ok",):
                    raise ValueError(f"Ошибка записи {basin}")
        stage.rename(out/"corrected")


def pilot(base,live,out,*,use_live=False):

    import night_basins as night
    keys = read(base/"masks/plan.json")["ids"]
    files,edges = {},[]
    for k in keys:
        parent = base/"basins"/str(k)
        receipt = read(parent/"done.json")
        if receipt["empty"]:
            continue
        path = parent/receipt["version"]/"candidate.gpkg"
        if night.sha(path)!=receipt["sha256"]:
            raise ValueError(f"Изменён вход {k}")
        files[k] = path
        edges.extend(am.load(path,k))
    candidates = list(pairs(edges))
    originals = sources(base/"waterways.gpkg",{str(a.way) for a,b in candidates})
    confirmed,rejected = [],[]
    for a,b in candidates:
        prev,nxt = chord(files,a,-2),chord(files,b,1)
        if prev and nxt and sum(directed(line,prev,a.last,nxt) for line in originals[str(a.way)])==1:
            confirmed.append((a,b))
        else:
            rejected.append(dict(way=str(a.way),point=a.last))
    seam = am.joins(edges)
    saved = read(WORK/"data/basins/antimeridian-context.json")
    expected = {(r["lat"],tuple(r["upstream"]),tuple(r["downstream"])) for r in saved["links"]}
    if not expected or set(seam)!=expected:
        raise ValueError("Исходный прогон не соответствует справочнику 180°")
    links = seam+[(a.last[1],a.v,b.u) for a,b in confirmed]
    rows = am.affected(edges,links)
    if any(e.u==e.v for e in rows):
        raise ValueError("Петля в компоненте")
    edits = am.rank_component(rows,links)
    new = {(k,row[-1]):row for k,items in edits.items() for row in items}
    # Reconstruct the seam-only baseline on the SAME independent files.
    # A previous release may still contain older Planet geometry for some basins.
    baseline = am.rank_component(rows,seam)
    old = {(k,item[-1]):item for k,items in baseline.items() for item in items}
    prior,unmatched,remapped = {},Counter(),0
    for k in edits:
        path = live/f"{k}.gpkg"
        if not path.exists():
            continue
        ids = match(files[k],path)
        index = {e.fid:e for e in am.load(path,k)}
        for fid,other in ids.items():
            prior[k,fid] = index[other]
            remapped += fid!=other
    changed = []
    regressions = []
    for e in rows:
        key = e.basin,e.fid
        rank,raw,km,_,_,status,_ = new[key]
        if rank<old[key][0] or km+1e-6<old[key][2] or status in ("cycle_component","downstream_of_cycle"):
            raise ValueError(f"Регрессия или цикл {key}")
        published = prior.get(key)
        if published is None:
            unmatched[e.basin]+=1
        elif rank<published.rank or km+1e-6<published.upstream:
            regressions.append(key)
        if rank!=old[key][0]:
            changed.append(dict(basin=e.basin,fid=e.fid,way=e.way,before=old[key][0],after=rank))
    results = []
    for a,b in confirmed:
        points = [(e.basin,e.fid) for e in (a,b)]
        results.append(dict(way=str(a.way),xy=a.last,basins=[a.basin,b.basin],
                            before=[old[k][0] for k in points],after=[new[k][0] for k in points],
                            published=[prior[k].rank if k in prior else None for k in points],
                            km=[new[k][2] for k in points]))
    passed = all(any(r["way"]==way and tuple(r["basins"])==pair and
                     r["before"][0]>r["before"][1] and r["after"][1]>=r["after"][0]
                     for r in results) for way,pair in CONTROLS.items())
    if passed and not regressions:
        if use_live:
            if unmatched:
                raise ValueError(f"Нет точного соответствия с рабочей картой: {unmatched}")
            mapped = defaultdict(list)
            for k,items in edits.items():
                for *fields,fid in items:
                    mapped[k].append((*fields,prior[k,fid].fid))
            stage_copies(out,{k:live/f"{k}.gpkg" for k in mapped},mapped)
        else:
            stage_copies(out,files,edits)
    return dict(status="passed" if passed and not regressions else "review",seam=len(seam),
                unmatched=dict(unmatched),remapped=remapped,regressions=regressions,
                comparison="incomplete" if unmatched else "complete",
                links=results,rejected=rejected,changed=changed)


def classify(a,b,branches):
    names = " ".join((a[2] or "",b[2] or "")).casefold()
    labels = {a[5],b[5]}
    if any(r[6] in ("cycle_component","downstream_of_cycle") for r in (a,b)):
        return "cycle"
    if "Несколько выходов" in labels:
        return "multi_outlet"
    if "Боковая протока" in labels or any(w in names for w in ("ерик","протока","рукав","воложка")):
        return "side_channel"
    if branches or a[4] or b[4] or labels.intersection({"Сложная сеть","Локальная коса"}):
        return "braided"
    if labels.intersection({"Требует проверки","Ниже изменённой группы"}):
        return "review"
    return "same_way"


def audit(path, replacements=None):
    starts,ends = defaultdict(list),defaultdict(list)
    replacements = replacements or {}
    for file in ([path] if path else [])+[v for v in replacements.values() if v is not None]:
        with connect(file) as db:
            fields = {r[1] for r in db.execute("PRAGMA table_info(osm_segments)")}
            optional = ",".join(k if k in fields else "NULL" for k in ("braid_id","channel_class","rank_status"))
            for *row,blob in db.execute(
                    f"SELECT basin_id,osm_id,name,river_index,{optional},geom FROM osm_segments WHERE waterway='river'"):
                if file==path and str(row[0]) in replacements:
                    continue
                for coords in parts(blob):
                    if len(coords)<2:
                        continue
                    starts[coords[0]].append(row)
                    ends[coords[-1]].append(row)
    result = []
    for p in sorted(starts.keys() & ends.keys()):
        if abs(p[0])==180:
            continue
        for a in ends[p]:
            for b in starts[p]:
                if a[0]!=b[0] and a[1] and a[1]==b[1] and a[3] and b[3] and a[3]>b[3]:
                    branches = len(ends[p])+len(starts[p])>2
                    result.append(dict(way=a[1],name=a[2],xy=p,basins=[a[0],b[0]],
                                       before=[a[3],b[3]],branches=branches,
                                       category=classify(a,b,branches),channels=[a[5],b[5]]))
    # Multiple downstream catchments can indicate a delta. Never infer a
    # transfer from this alone, even when each exact endpoint is degree two.
    downstream = defaultdict(set)
    for r in result:
        downstream[r["basins"][0]].add(r["basins"][1])
    for r in result:
        r["delta_review"] = (r["category"]=="multi_outlet" or
                             len(downstream[r["basins"][0]])>1)
    return sorted(result,key=lambda r:r["before"][1]-r["before"][0])


def report(path, target, save, release, replacements=None):
    candidates = audit(path,replacements)
    counts = dict(Counter(r["category"] for r in candidates))
    delta = sum(r["delta_review"] for r in candidates)
    save(target,dict(release=release,categories=counts,delta_review=delta,candidates=candidates))
    print("Возможные дельты — переходов для проверки",delta)
    print("Межбассейновые переходы",len(candidates),counts,target,flush=True)
    return candidates


def main():
    import night_basins as night
    http = (WORK/"current/http").resolve(strict=True)
    release = read(http/"current.json")["release"]
    live = http/"downloads"/release
    base = WORK/"geofabrik/261207/4a758a5e6577067d61b5"
    out = Path(tempfile.mkdtemp(dir=WORK/"reports",prefix="boundary-"))
    print("Отчёт",out,release,flush=True)
    try:
        result = pilot(base,live,out)
    except (ValueError,KeyError,FileNotFoundError) as error:
        result = dict(status="review",reason=str(error))
    night.save(out/"pilot.json",result)
    print("Чукотка",result["status"],result.get("reason",""),
          "стыков 180°",result.get("seam"),"новых",len(result.get("links",[])),
          "изменений",len(result.get("changed",[])),flush=True)
    print("Сравнение с картой",result.get("comparison"),"другой FID",result.get("remapped"),
          "нет однозначной пары",result.get("unmatched"),"регрессий",len(result.get("regressions",[])))
    for row in result.get("rejected",[]):
        if row["way"] in CONTROLS:
            print("Не подтверждён исходной геометрией",row,flush=True)
    for row in result.get("links",[]):
        if row["way"] in CONTROLS:
            print(row,flush=True)
    national = report(live/"all.gpkg",out/"national.json",night.save,release)
    print("Россия, кандидатов",len(national),"без развилок",sum(not r["branches"] for r in national))
    for row in national[:10]:
        print(row)
    print("Рабочий выпуск не изменён",out)


if __name__=="__main__":
    main()
