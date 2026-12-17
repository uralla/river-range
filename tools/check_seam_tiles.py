"""Check the live release, recompose only on a reproducible map defect."""
import argparse
import fcntl
import tempfile
from pathlib import Path

import geofabrik
from geofabrik import night
from seam_ranks import inspect


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--repair", action="store_true")
    args = parser.parse_args()
    work = night.WORK
    root = work/"geofabrik/261207"
    reference = night.read(work/"data/basins/antimeridian-context.json")
    if not reference["links"] or reference["review"]:
        raise ValueError("Проверьте список стыков")
    masks = (night.basin_catalog.current(work) or work/"national/261207")/"masks"
    with (root/"job.lock").open("a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        active = (work/"current").resolve(strict=True)
        reports = work/"reports"
        reports.mkdir(exist_ok=True)
        folder = tempfile.mkdtemp(dir=reports,prefix="seam-")
        print("Отчёты",folder,flush=True)

        def audit(run, name):
            data = inspect(run,reference)
            night.save(Path(folder)/name,data)
            print(name,data["release"],"стыков",data["checked"],"проблемы",data["issues"],
                  "прочих концов",data["unmatched"],flush=True)
            return data

        before = audit(active,"before.json")
        if not args.repair or not before["issues"]:
            return
        if any(k in before["issues"] for k in ("drop_gpkg","missing_index","missing_gpkg")):
            raise ValueError("Требуется проверка исходных сегментов")
        if not set(before["issues"]).difference({"missing_z9","missing_z12"}):
            print("Отдельные линии отсутствуют в MVT, причина требует проверки")
            return

        def validate(run):
            after = audit(run,"after.json")
            for a,b in zip(before["pairs"],after["pairs"],strict=True):
                if b["issues"] and any(k not in ("missing_z9","missing_z12") for k in a["issues"]):
                    raise ValueError("Исправленный стык не подтверждён на обоих масштабах")
                if set(b["issues"]) - (set(a["issues"]) & {"missing_z9","missing_z12"}):
                    raise ValueError("Контроль стыков не пройден. Карта не переключена")
                for side in ("upstream","downstream"):
                    for old,new in zip(a[side],b[side],strict=True):
                        if any(k in old and k not in new for k in ("z9","z12","index")):
                            raise ValueError("Потеря геометрии в тайле")
            if (work/"current").resolve(strict=True)!=active:
                raise ValueError("Рабочий выпуск сменился")

        geofabrik.compose(root,masks,[],update_current=True,seam_check=validate)


if __name__=="__main__":
    main()
