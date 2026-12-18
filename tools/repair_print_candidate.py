"""Repair only the private cartographic index of the December print candidate."""
from collections import Counter, defaultdict
from contextlib import closing
import fcntl
import math
import sqlite3
import subprocess
import sys
import tempfile

from osgeo import ogr, gdal
from boundary_next import ROOT, WORK, night, read, verify_controls
from final_rank import EPS, check_links, digest, intervals, parts
from export_all import verify_export
from overview import overview_options, verify, build_z6
from seam_ranks import constraints, evidence, inspect, limits

RELEASE = "ru-20261218-120307-470682029"
BASE = ROOT/"assembled-6rb0ybes"
RUN = BASE/RELEASE


def repair_index(path,pairs):
    rules = constraints(pairs)
    if not rules:
        raise ValueError("Нет подтверждённых переходов")
    ds = ogr.Open(str(path),1)
    layer = ds.GetLayerByName("main")
    targets = set()
    found = Counter()
    for x in (-180,180):
        layer.SetSpatialFilterRect(x-.000001,-90,x+.000001,90)
        for row in layer:
            geom = row.GetGeometryRef()
            if limits(row,geom,rules) is None:
                continue
            from isolation import line_parts
            for part in line_parts(geom):
                for side,i in (("upstream",part.GetPointCount()-1),("downstream",0)):
                    lon,lat = part.GetPoint(i)[:2]
                    key = (str(row["basin_id"]),str(row["osm_id"]),side,lon,lat)
                    if lon==x and key in rules:
                        found[key]+=1
            if row["isolated"]==1:
                targets.add(row.GetFID())
    layer.SetSpatialFilter(None)
    if any(found[key]!=1 for key in rules):
        raise ValueError("Неоднозначные концы в индексе: "+str([k for k in rules if found[k]!=1][:4]))
    if targets:
        ds.StartTransaction()
        try:
            for fid in sorted(targets):
                f = layer.GetFeature(fid)
                f.SetFieldNull(layer.GetLayerDefn().GetFieldIndex("isolated"))
                layer.SetFeature(f)
            ds.CommitTransaction()
        except BaseException:
            ds.RollbackTransaction()
            raise
    layer = ds = None
    print("Снято ошибочных признаков изоляции",len(targets),flush=True)
    return sorted(targets)


def refresh(index,tiles):
    # Reproduce the overview configuration. Replace only changed bytes.
    with tempfile.TemporaryDirectory(dir=BASE) as temp:
        from pathlib import Path
        temp = Path(temp)
        common = ["-dsco","FORMAT=DIRECTORY","-dsco","TILE_EXTENSION=mvt","-dsco","COMPRESS=NO"]
        def generate(name,lo,hi,options):
            dest = temp/name
            subprocess.run(["ogr2ogr","-q","-f","MVT",str(dest),str(index),"main",*common,
                            "-dsco",f"MINZOOM={lo}","-dsco",f"MAXZOOM={hi}",*options],check=True)
            return dest
        low = generate("low",2,4,["-where","river_index >= 10 OR baseline_rank >= 10",
                       "-dsco","MAX_SIZE=4194304","-dsco","MAX_FEATURES=500000"])
        mid = generate("mid",5,5,["-dsco","SIMPLIFICATION=1","-dsco","SIMPLIFICATION_MAX_ZOOM=0",
                                  "-dsco",'CONF={"main":{"minzoom":5}}',*overview_options()])
        verify(mid,index)
        build_z6(index,temp/"high")
        for z in range(2,7):
            src = (low if z<5 else mid if z==5 else temp/"high")/str(z)
            dest = tiles/str(z)
            names = {p.relative_to(src) for p in src.glob("*/*.mvt")}
            if not names or names!={p.relative_to(dest) for p in dest.glob("*/*.mvt")}:
                raise ValueError(f"Изменилось покрытие z{z}")
            changed = 0
            for name in names:
                if (dest/name).read_bytes()!=(src/name).read_bytes():
                    (src/name).replace(dest/name)
                    changed+=1
            print(f"Обновлено z{z}: {changed}/{len(names)}",flush=True)
    cache = RUN/"index/cache"/RELEASE
    if cache.exists():
        import time
        cache.rename(BASE/f"cache-before-repair-{time.time_ns()}")

def reason(row,floor):
    length,total = row["length_m"],row["upstream_unique_km"]
    if length is None or total is None or not math.isfinite(length) or not math.isfinite(total):
        return "missing_metric"
    if length<=EPS:
        return "zero_length"
    if total*1000<length-.01:
        return "total_shorter_than_segment"
    lines = parts(row["geom"])
    if len(lines)!=1:
        return "multipart"
    if any(abs(a[0]-b[0])>180 for a,b in zip(lines[0],lines[0][1:])):
        return "unwrapped"
    mode,_ = intervals(row,floor)
    return "threshold_above_rank" if mode=="unavailable" else "other"


def audit(meta):
    counts = Counter()
    examples = defaultdict(list)
    lower = []
    for item in meta["basins"]:
        key = item["id"]
        raw = RUN/"calculation"/(key+".gpkg")
        printed = RUN/"http/downloads"/RELEASE/(key+".gpkg")
        with closing(sqlite3.connect(printed.as_uri()+"?mode=ro",uri=True)) as db:
            unavailable = {f for f, in db.execute(
                "SELECT print_source_fid FROM osm_segments WHERE progressive_status='unavailable'")}
        with closing(sqlite3.connect(raw.as_uri()+"?mode=ro",uri=True)) as db:
            db.row_factory = sqlite3.Row
            incoming = dict(db.execute("""SELECT node_to,max(river_index) FROM osm_segments
                        WHERE waterway='river' AND node_to>0 GROUP BY node_to"""))
            for r in db.execute("SELECT * FROM osm_segments WHERE waterway='river'"):
                floor = incoming.get(r["node_from"],0)
                if floor<=r["river_index"] and r["fid"] not in unavailable:
                    continue
                info = dict(basin=key,way=r["osm_id"],fid=r["fid"],name=r["name"],
                            rank=r["river_index"],incoming=floor,braid=r["braid_id"],
                            status=r["rank_status"],km=r["upstream_unique_km"],length=r["length_m"])
                if floor>r["river_index"]:
                    lower.append(info)
                    floor = 0
                if r["fid"] in unavailable:
                    why = reason(r,floor)
                    counts[why]+=1
                    if len(examples[why])<20:
                        examples[why].append(info)
    result = dict(release=RELEASE,unavailable=dict(counts),examples=dict(examples),
                  lower_in_graph=lower,lower_status=dict(Counter(r["status"] for r in lower)))
    night.save(BASE/"print-audit.json",result)
    print("unavailable",dict(counts),"lower_in_graph",len(lower),result["lower_status"],flush=True)
    print("Аудит",BASE/"print-audit.json",flush=True)
    expected = meta["progressive_ranks"]
    if len(lower)!=expected["lower_in_graph"] or sum(counts.values())!=expected["unavailable"]:
        raise ValueError("Число строк в аудите не совпадает с отчётом сборки")


def main():
    ogr.UseExceptions()
    gdal.UseExceptions()
    with (ROOT/"job.lock").open("a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        http = RUN/"http"
        meta = read(http/"current.json")
        active = (WORK/"current").resolve(strict=True)
        if active==RUN:
            print("Выпуск уже активен")
            audit(meta)
            return
        if (RUN.resolve(strict=True)!=RUN or meta["release"]!=RELEASE or
            read(BASE/"publication.json")["previous"]!=str(active) or
            read(BASE/"candidate.json")["path"]!=str(RUN)):
            raise ValueError("Сменился рабочий выпуск или кандидат")
        tiles = http/"river-tiles"/RELEASE
        index = RUN/"index"/(RELEASE+".gpkg")
        folder = http/"downloads"/RELEASE
        links = meta["verified_transfers"]
        ref = read(WORK/"data/basins/antimeridian-context.json")
        pairs,_ = evidence(http,ref)
        if len(pairs)!=41 or len(links)!=110 or meta["print_version"]!=1:
            raise ValueError("Другой набор переходов")
        verify_export(folder/"all.gpkg",meta["basins"])
        check_links(folder/"all.gpkg",links)
        if digest([folder/"all.gpkg"])!=meta["print_digest"]:
            raise ValueError("Изменился печатный слой")
        for item in meta["basins"]:
            if night.sha(folder/(item["id"]+".gpkg"))!=item["print_sha256"]:
                raise ValueError(f"Изменился бассейн {item['id']}")
        print("Печатные файлы подтверждены",flush=True)
        if digest([index],"main")!=meta["print_digest"]:
            raise ValueError("Индекс уже отличается от печатных данных")
        changed = repair_index(index,pairs)
        if digest([index],"main")!=meta["print_digest"]:
            raise ValueError("Индекс отличается от печатных данных")
        with closing(sqlite3.connect(index.as_uri()+"?mode=ro",uri=True)) as db:
            meta["isolated_segments"] = sum(db.execute(
                f"SELECT count(*) FROM {table} WHERE isolated=1").fetchone()[0]
                for table in ("main","tributaries","details"))
        refresh(index,tiles)
        night.save(tiles/"manifest.json",meta)
        night.save(http/"current.json",meta)
        controls = verify_controls(RUN,links)
        seam = inspect(RUN,ref)
        night.save(BASE/"repair-validation.json",dict(changed=changed,seam=seam,controls=controls))
        print("Контроль 180°",seam["checked"],seam["issues"],flush=True)
        if seam["checked"]!=41 or seam["issues"] or seam["unmatched"]:
            raise ValueError("Контроль стыков не пройден")
        if (WORK/"current").resolve(strict=True)!=active:
            raise ValueError("Рабочий выпуск сменился")
        night.stage(BASE,"ready")
        try:
            night.run(sys.executable,night.ROOT/"deploy/production/switch-map.py",
                      RELEASE,"--assembled",BASE)
        except Exception:
            night.stage(BASE,"failed")
            raise
        audit(meta)


if __name__=="__main__":
    main()
