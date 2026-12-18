"""Build the current release's combined GPKG without reranking or switching maps."""
from contextlib import closing
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import tempfile

def combine(files, dest, tick=None):
    """Concatenate for display and download. Local graph node numbers must not collide."""
    shutil.copyfile(files[0], dest)
    with closing(sqlite3.connect(dest)) as db:
        fields = [r[1] for r in db.execute("PRAGMA table_info(osm_segments)") if r[1] != "fid"]
        columns = ",".join(fields)
        size = "SELECT coalesce(max(max(node_from,node_to)),0) FROM "
        offset = max(0, db.execute(size + "osm_segments").fetchone()[0])
        for i,path in enumerate(files[1:],2):
            db.execute("ATTACH DATABASE ? AS part", (str(path),))
            values = ",".join(f"CASE WHEN {f}>0 THEN {f}+{offset} ELSE {f} END"
                              if f in ("node_from","node_to") else f for f in fields)
            db.execute(f"INSERT INTO osm_segments({columns}) SELECT {values} FROM part.osm_segments ORDER BY fid")
            offset += max(0, db.execute(size + "part.osm_segments").fetchone()[0])
            db.commit()
            db.execute("DETACH DATABASE part")
            if tick:
                tick(i)
        db.execute("""UPDATE gpkg_contents SET min_x=NULL,max_x=NULL,min_y=NULL,max_y=NULL
                      WHERE table_name='osm_segments'""")
        db.commit()


def verify_export(path, catalog):
    expected = {str(b["id"]): int(b["rows"]) for b in catalog}
    with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro", uri=True)) as db:
        if db.execute("PRAGMA quick_check").fetchone() != ("ok",):
            raise ValueError("Повреждён GeoPackage")
        if not db.execute("SELECT 1 FROM gpkg_geometry_columns WHERE table_name='osm_segments'").fetchone():
            raise ValueError("Нет геометрии osm_segments")
        rows = db.execute("SELECT basin_id,count(*) FROM osm_segments GROUP BY basin_id")
        if not expected or len(expected) != len(catalog) or {str(k):n for k,n in rows} != expected:
            raise ValueError("Число сегментов по бассейнам не совпадает с каталогом")


def prepare(work, active):
    active = active.resolve(strict=True)
    if not active.is_relative_to(work.resolve()):
        raise ValueError("Каталог выпуска вне work")
    http = active / "http"
    meta = json.loads((http / "current.json").read_text())
    release, catalog = meta["release"], meta["basins"]
    if not re.fullmatch(r"ru-[0-9]+-[0-9]+(?:-[0-9]+)?", release):
        raise ValueError("Неверный выпуск")
    folder = http / "downloads" / release
    if not folder.resolve().is_relative_to(active):
        raise ValueError("Недопустимый каталог")
    files = []
    for row in catalog:
        key = str(row["id"])
        if not re.fullmatch("[0-9]+", key):
            raise ValueError("Неверный ID")
        src = folder / (key+".gpkg")
        if src.is_symlink() or not src.is_file():
            raise ValueError(f"Нет файла бассейна {key}")
        files.append(src)
    if not files or len(set(files)) != len(files):
        raise ValueError("Пустой каталог или повтор ID")
    dest = folder / "all.gpkg"
    if dest.is_symlink():
        raise ValueError("Недопустимая ссылка")
    if dest.exists():
        verify_export(dest, catalog)
        return dest
    def tick(n):
        if n % 50 == 0:
            print(f"Объединено {n}/{len(files)}", flush=True)
    with tempfile.TemporaryDirectory(dir=active) as tmp:
        stage = Path(tmp)/"all.gpkg"
        combine(files, stage, tick)
        verify_export(stage, catalog)
        if json.loads((http/"current.json").read_text()) != meta:
            raise ValueError("Выпуск изменился")
        os.link(stage, dest)
    return dest


if __name__ == "__main__":
    work = Path(__file__).resolve().parents[2]/"work"
    config = Path.home()/".config/river-range/map.env"
    run, = [line.split("=",1)[1] for line in config.read_text().splitlines() if line.startswith("RR_RUN=")]
    with (work/"export-all.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        result = prepare(work, Path(run))
        if Path(run).resolve()/"http" != result.parents[2]:
            raise ValueError("Активная карта сменилась, повторите запуск")
        print("Готово", result, result.stat().st_size, "байт")
