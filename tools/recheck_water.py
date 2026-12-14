"""Recheck immutable national and lake trials. Never switch releases."""
import argparse
from collections import defaultdict
import fcntl
import hashlib
import os
from pathlib import Path
import shutil
import tempfile

from osgeo import ogr, gdal
import continuity
import lake_transfer as lake
import night_basins as night

PBF = Path("/mnt/nod/geofabrik/input/russia-latest.osm.pbf")


def lake_shapes(base, rules, pbf, out, prior=None):
    saved = {}
    for key in {r["basin"] for r in rules}:
        for record in night.read(base/f"lake-{key}.json"):
            if record.get("geometry"):
                saved[record["rule"]["wikidata"]] = record["geometry"]
    if prior:
        receipt = night.read(prior/"lake-results.json")
        if receipt["source"] != base.name or receipt["osm"] != night.read(base/"inputs.json")["osm"]:
            raise ValueError("Контуры относятся к другому опыту")
        names = {r["name"]:r["wikidata"] for r in rules}
        confirmed = {(r["lake"],r["wikidata"]) for r in receipt["lakes"] if "repair_pct" in r}
        for feature in night.read(prior/"outlines.geojson")["features"]:
            name = feature["properties"]["name"]
            q = names.get(name)
            if q and (name,q) in confirmed:
                saved.setdefault(q,feature["geometry"])
    missing = [r for r in rules if r["wikidata"] not in saved]
    records = {}
    if missing:
        expected = night.read(base/"inputs.json")["sources"]["russia"]["md5"]
        # The cache replaces complete files. Pin the inode, do not refresh it.
        with tempfile.TemporaryDirectory(dir=out) as folder:
            tmp = Path(folder)
            pin = tmp/"pinned.osm.pbf"
            try:
                os.link(pbf,pin)
            except OSError:
                pin = pbf
            digest = None
            if pin.is_file():
                with pin.open("rb") as stream:
                    digest = hashlib.file_digest(stream,"md5").hexdigest()
            for rule in missing:
                night.say("Проверяю контур "+rule["name"])
                if digest != expected:
                    records[rule["wikidata"]] = dict(rule=rule,error=f"Нужен российский PBF MD5 {expected}, найден {digest}")
                    continue
                with tempfile.TemporaryDirectory(dir=tmp) as scratch:
                    try:
                        record = lake.extract(rule,pin,Path(scratch),night.run)
                    except (ValueError,RuntimeError) as exc:
                        record = dict(rule=rule,error=str(exc))
                    records[rule["wikidata"]] = record
            if pin == pbf and digest == expected:
                with pin.open("rb") as stream:
                    if hashlib.file_digest(stream,"md5").hexdigest() != expected:
                        raise ValueError("Исходник заменён во время чтения")
    for rule in rules:
        q = rule["wikidata"]
        if q in saved:
            records[q] = lake.polygon_record(rule,saved[q])
    return records


def recheck(base, pbf, out, prior=None):
    inputs = night.read(base/"inputs.json")
    rules = inputs["lake_rules"]
    previous = night.read(base/"lake-results.json")
    if len(rules)!=3 or len(previous["lakes"])!=3 or any(
            row["status"]!="review" for row in previous["lakes"]):
        raise ValueError("Нужен исходный опыт с тремя непроведёнными поправками")
    shapes = lake_shapes(base,rules,pbf,out,prior)
    diagnostics, outlines, checks = [], [], []
    precision = {}
    groups = defaultdict(list)
    for rule in rules:
        record = shapes[rule["wikidata"]]
        groups[rule["basin"]].append(record)
        if "geometry" in record:
            outlines.append(dict(type="Feature",geometry=record["geometry"],
                                 properties=dict(name=rule["name"],repair_pct=record["repair_pct"])))
    night.save(out/"outlines.geojson",dict(type="FeatureCollection",features=outlines))
    for key, records in groups.items():
        run = continuity.read_run(base,key)
        source = run/"candidate.gpkg"
        digest = night.sha(source)
        if any(r["version"] != run.name or r["sha256"] != digest for r in previous["lakes"] if r["basin"]==key):
            raise ValueError(f"Изменилась версия {key}")
        target = out/f"{key}.gpkg"
        shutil.copyfile(source,target)
        if night.sha(target)!=digest:
            raise ValueError("Не совпадает копия")
        report = night.read(run/"comparison.json")
        before,after,fixed,_ = continuity.normalize(target,key,report,target)
        precision[key] = dict(fixed, before=len(before),remaining=len(after))
        for item in after:
            item["properties"]["stage"] = "before_lake"
        night.save(out/f"gaps-{key}.geojson",dict(type="FeatureCollection",features=after))
        results = lake.batch(target,records,report)
        night.save(out/f"lake-transfer-{key}.json", results)
        for result in results:
            river = result["outlet"]
            result["gaps_before"] = sum(f["properties"]["name"]==river for f in before)
            result["gaps_after"] = sum(f["properties"]["name"]==river for f in after)
            result["joined"] = sum(r["name"]==river for r in fixed["links"])
            for point in result.get("starts",[]):
                diagnostics.append(continuity.feature(point["xy"],lake=result["lake"],
                     status=result["status"],**{k:v for k,v in point.items() if k!="xy"}))
            row = {k:v for k,v in result.items() if k not in ("starts","inlet_nodes")}
            checks.append(dict(row,basin=key))
            night.say(f"Контроль озера {row}")
    night.save(out/"shore.geojson",dict(type="FeatureCollection",features=diagnostics))
    night.save(out/"lake-precision.json",precision)
    summary = dict(source=base.name,osm=inputs["osm"],lakes=checks,
                   precision={k:{field:v[field] for field in ("before","remaining","joined")} for k,v in precision.items()},
                   status="review" if any(r["status"]=="review" for r in checks) else "passed")
    night.save(out/"lake-results.json",summary)
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot",default="261207",type=str)
    parser.add_argument("--trial",default="dca734dc216f934a89b0")
    parser.add_argument("--outlines-from",type=Path)
    parser.add_argument("--pbf",type=Path,default=PBF)
    args = parser.parse_args()
    if not (args.snapshot.isdecimal() and len(args.snapshot)==6 and len(args.trial)==20
            and all(c in "0123456789abcdef" for c in args.trial)):
        parser.error("Неверная версия")
    gdal.UseExceptions()
    ogr.UseExceptions()
    reports = night.WORK/"reports"
    reports.mkdir(exist_ok=True)
    with (reports/"water-recheck.lock").open("a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        out = Path(tempfile.mkdtemp(prefix="water-check-",dir=reports))
        night.say(f"Отчёт {out}")
        summary = dict(path=str(out),status="running")
        night.save(reports/"water-check.json",summary)
        for name, fn, params in [
            ("national",continuity.audit,(night.WORK/"national"/args.snapshot,out)),
            ("lakes",recheck,(night.WORK/"geofabrik"/args.snapshot/args.trial,args.pbf,out,args.outlines_from))]:
            try:
                summary[name] = fn(*params)
                if name == "national" and args.outlines_from:
                    prior = args.outlines_from/"remaining.geojson"
                    if prior.is_file():
                        from collections import Counter
                        previous = night.read(prior)["features"]
                        summary[name]["previous_errors"] = Counter(
                            f["properties"].get("detail", "unknown") for f in previous
                            if f["properties"].get("cause") == "check_error")
            except Exception as exc:
                import traceback
                traceback.print_exc()
                summary[name] = dict(error=str(exc))
            night.save(reports/"water-check.json",summary)
        national = summary["national"]
        ok = (not national.get("errors") and national.get("yenisei",{}).get("status") in ("applied","connected")
              and national.get("joined")==national.get("micro_candidates") and not national.get("remaining") and summary["lakes"].get("status")=="passed")
        summary["status"] = "passed" if ok else "review"
        night.save(out/"summary.json",summary)
        night.save(reports/"water-check.json",summary)
        night.say("Итог "+summary["status"]+" "+str(out))
        if any("error" in summary[k] for k in ("national","lakes")) or national.get("errors"):
            raise SystemExit(1)


if __name__=="__main__":
    main()
