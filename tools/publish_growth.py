"""One guarded national update from the audited print release, without downloads."""
from collections import Counter, defaultdict
from pathlib import Path
import fcntl
import tempfile

from boundary_next import (ROOT, WORK, bt, geofabrik, inspect, national_trial,
                           night, read, verify_controls)
from final_rank import digest, parts
from print_growth import point

SOURCE = "ru-20261218-120307-470682029"


def identity(row):
    return str(row["way"]),tuple(map(str,row["basins"])),tuple(row["xy"])


def contacts(path):
    starts, ends = {}, {}
    with bt.connect(path) as db:
        for rank,blob in db.execute("SELECT river_index,geom FROM osm_segments WHERE waterway='river'"):
            for line in parts(blob):
                a,b = point(line[0]),point(line[-1])
                starts[a] = min(rank,starts.get(a,rank))
                ends[b] = max(rank,ends.get(b,rank))
    drops = {xy:ends[xy]-v for xy,v in starts.items() if ends.get(xy,0)>v}
    return starts,drops


def regressions(before,after):
    return {xy:loss for xy,loss in after.items() if loss>before.get(xy,0)}


def protect(network,group,values,starts,protected):
    cuts = {a.v for _,a,b in group}
    degree = Counter(e.u for e in network)
    for e in network:
        value = values[e.basin,e.fid]
        if (degree[e.u]>1 or value[3] is not None or (e.basin,e.fid) in protected):
            raise ValueError("Охраняемая группа или развилка")
        if not degree[e.v] and e.v not in cuts and value[0]>e.rank and starts.get(point(e.last),value[0])<value[0]:
            raise ValueError("Следующий переход не подтверждён")


def main():
    with (ROOT/"job.lock").open("a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        active = (WORK/"current").resolve(strict=True)
        meta = read(active/"http/current.json")
        if meta["release"]!=SOURCE or meta["progressive_ranks"]["unavailable"]!=53268:
            raise ValueError("Сменился исходный выпуск")
        raw = active/"calculation"
        live = active/"http/downloads"/SOURCE/"all.gpkg"
        out = Path(tempfile.mkdtemp(dir=WORK/"reports",prefix="growth-"))
        print("Контроль",out,flush=True)
        if digest([live])!=meta["print_digest"]:
            raise ValueError("Изменён общий GPKG")
        previous = read(active.parent/"boundary-release.json")
        rows = previous["candidates"]
        if previous["release"]!=SOURCE or len(rows)!=1909:
            raise ValueError("Отчёт не соответствует выпуску")
        starts,drops = contacts(live)
        edits = defaultdict(list)
        protected = set()
        affected = {int(k) for r in rows if not r["delta_review"] for k in r["basins"]}
        for k in affected:
            with bt.connect(raw/f"{k}.gpkg") as db:
                fields = {r[1] for r in db.execute("PRAGMA table_info(osm_segments)")}
                extra = (" OR channel_class IN ('Боковая протока','Локальная коса','Сложная сеть',"
                         "'Несколько выходов','Требует проверки','Ниже изменённой группы')"
                         if "channel_class" in fields else "")
                protected.update((k,f) for f, in db.execute(
                    "SELECT fid FROM osm_segments WHERE coalesce(braid_id,0)!=0 OR rank_status!='normal'"+extra))

        def accept(network,group,values):
            protect(network,group,values,starts,protected)
            for e in network:
                value = values[e.basin,e.fid]
                if value[0]!=e.rank or value[1]!=e.raw or abs(value[2]-e.upstream)>1e-9:
                    edits[e.basin].append(value)

        from print_rank_review import sources
        eligible = [r for r in rows if not r["delta_review"] and
                    r["category"]=="same_way" and not r["branches"]]
        sources(eligible,live.parent,meta)
        confirmed = [r for r in eligible if r["source"]=="confirmed"]
        night.save(out/"confirmed.json",eligible)
        if len(confirmed)!=538:
            raise ValueError("Не воспроизведены 538 подтверждённых стыков")
        for r in confirmed:
            r["basins"] = list(map(str,r["basins"]))
        national_trial(confirmed,raw,meta,out,accept=accept)
        results = read(out/"national-trial.json")["candidates"]
        new = [dict(way=str(r["way"]),xy=r["xy"],basins=list(map(int,r["basins"])),
                    before=r["before"],after=r["after"]) for r in results if r["trial"]=="simulated"]
        if not new or not edits:
            raise ValueError("Нет безопасных переносов")
        links = meta["verified_transfers"]+new
        if len({identity(r) for r in links})!=len(links):
            raise ValueError("Повторный перенос")
        print("Добавлено переходов",len(new),"бассейнов с правками",len(edits),flush=True)
        bt.stage_copies(out,{k:raw/f"{k}.gpkg" for k in edits},edits)
        files = {p.stem:p for p in (out/"corrected").glob("*.gpkg")}
        del starts

        def check(run):
            current = read(run/"http/current.json")
            target = run/"http/downloads"/current["release"]/"all.gpkg"
            remaining = read(run.parent/"boundary-release.json")["candidates"]
            after = {identity(r) for r in remaining}
            growth = read(run.parent/"growth.json")["counts"]
            _,now = contacts(target)
            worse = regressions(drops,now)
            night.save(out/"comparison.json",dict(release=current["release"],growth=growth,
                       transfers=len(new),before=len(rows),remaining=len(remaining),
                       drops_before=len(drops),drops_after=len(now),regressions=list(worse.items())))
            print("Печатный слой",growth,"осталось переходов",len(remaining),"ухудшений",len(worse),flush=True)
            if (worse or after-{identity(r) for r in rows} or after & {identity(r) for r in links}
                    or not growth.get("connected") or current["progressive_ranks"].get("unavailable",0)>=53268
                    or current["progressive_ranks"].get("headwater_growth")!=growth.get("connected",0)+growth.get("terminal",0)
                    or digest([target])!=current["print_digest"]):
                raise ValueError("Печатный слой не прошёл контроль")
            controls = verify_controls(run,links)
            seam = inspect(run,read(WORK/"data/basins/antimeridian-context.json"))
            night.save(out/"validation.json",dict(controls=controls,seam=seam))
            if seam["checked"]!=41 or seam["issues"] or seam["unmatched"]:
                raise ValueError("Не пройден контроль 180°")
            if (WORK/"current").resolve()!=active:
                raise ValueError("Сменился выпуск")

        masks = (night.basin_catalog.current(WORK) or WORK/"national/261207")/"masks"
        if (WORK/"current").resolve()!=active:
            raise ValueError("Сменился выпуск")
        geofabrik.compose(ROOT,masks,[],update_current=True,seam_check=check,
                          boundary_files=files,verified_transfers=links)


if __name__=="__main__":
    main()
