#!/usr/bin/env python3
"""One-time migration of the audited Volga pilot. No wildcard deletion."""
import argparse
from contextlib import closing
import sqlite3
import fcntl
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
from urllib.request import build_opener, ProxyHandler

WORK = Path("/mnt/nod/river-range/work")
ENV = Path.home()/".config/river-range/map.env"
OLD = "volga-fork.8rqb1d"
BASE = "volga-lazy.7xgRYx"
NEW = "releases/volga-8rqb1d"
LEGACY = ("preview", "chapaevka-fork", "chapaevka-fork-v2", "volga-forks", "volga")
UNITS = ["river-range-"+s+".service" for s in LEGACY]
INPUTS = {
    "russia-extract.k1IV95/waterways.gpkg": "data/osm/waterways.gpkg",
    "russia-streams.JtBRhK/coarse/01-ranked/01-ranked.gpkg": "processing/russia/ranked.gpkg",
    "russia-streams.JtBRhK/large-basins.gpkg": "processing/russia/large-basins.gpkg",
    "belaya-scales.sv4zW3/belaya/catchment.gpkg": "processing/belaya/catchment.gpkg",
    **{f"{BASE}/{item}": f"processing/volga/{item}" for item in
       ("basin", "fine", "coarse", "compare.geojson")},
}
CANDIDATES = (OLD, BASE, "russia-extract.k1IV95", "russia-streams.JtBRhK",
    "belaya-scales.sv4zW3", "russia-large.aR1nw6", "volga-fork.mb0SW9",
    "volga-fork.fPZJ1r", "belaya-lazy.XT9PEB", "chapaevka-fork.j0hthQ",
    "chapaevka-fork.2REGHr", "south-ural-ranked-pilot.gpkg", "south-ural-test.gpkg",
    "south-ural-test-multi.gpkg", "kuban-review.ksFcrN", "quality.09v6ZI",
    "russia-streams.QrXTRr", "volga-hydrorivers.60H7Q3", "volga-hydrorivers.1SgzV7",
    "volga-hydrorivers.RMuudW", "russia-qa.41vpxW", "relief-russia.EGTDT8",
    "volga-audit.LRW5QIVS", "planet-diffs/daily/000005200.osc.gz",
    "releases/russia-lev08-first", "releases/russia-waterways-basins-lev08")
HOLD = ".retired-volga-8rqb1d"
HTTP = build_opener(ProxyHandler({}))


QA = "map-http/qa-russia-full-20261211"
OLD_OSM = "russia-waterways.gpkg"
OLD_TILES = (
    QA+"/river-tiles", QA+"/ctx-evx6fqlc", QA+"/ctx-3xrrf5rl",
    "map-http/qa-russia-20261211/river-tiles",
    "map-http/river-tiles/continuity-20261210-081550",
    "map-http/river-tiles/quality-20261210-084432-09v6zi",
    "map-http/river-tiles/baseline-20261210-080458",
    "map-http/river-tiles/belaya-scales-20261210-102454",
    "map-http/river-tiles/belaya-scales-20261210-093004",
    OLD_OSM,
)


def waterways(path):
    safe(path)
    for suffix in ("-shm","-wal","-journal"):
        require(not Path(str(path)+suffix).exists(),f"База открыта: {path}")
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True)) as db:
        layers = db.execute("SELECT table_name FROM gpkg_contents").fetchall()
        require(layers==[("waterways",)],f"Другой состав слоёв: {path}")
        columns = [(row[1],row[2]) for row in db.execute("PRAGMA table_info(waterways)")]
        return columns,db.execute("SELECT COUNT(*) FROM waterways").fetchone()[0]


def check_old_file(path):
    current = WORK/"data/osm/waterways.gpkg"
    before, n = waterways(path)
    after, m = waterways(current)
    require(before==after and (n,m)==(1412135,1412576)
            and path.stat().st_mtime < current.stat().st_mtime, "Изменились извлечения OSM")
    print(f"Старая версия OSM ({n} линий), рабочая версия ({m} линий). Содержимое различается.")


def check_tiles(paths):
    http = WORK/"current/http"
    ctx = check(WORK/"current")
    require(ctx=="ctx-5qr6d70p",f"Контекст изменился: {ctx}")
    for name in (ctx,"relief-tiles","qa-context.json","relief-tiles.json"):
        require((http/name).resolve(strict=True)==(WORK/QA/name).resolve(strict=True),name)
    for path in paths:
        if path.name==OLD_OSM:
            check_old_file(path)
            continue
        require(path.is_dir(),path)
        for parent,dirs,files in os.walk(path, onerror=raise_error):
            for d in dirs:
                p=Path(parent)/d
                require(not p.is_symlink() and not p.is_mount(),p)
            for name in files:
                p=Path(parent)/name
                require(p.is_file() and not p.is_symlink() and
                        (p.suffix==".mvt" or name in ("manifest.json","metadata.json","audit.geojson")),p)


def raise_error(err):
    raise err


def require(ok, message):
    if not ok:
        raise RuntimeError(str(message))


def ctl(*args, check=True):
    return subprocess.run(["systemctl", "--user", *args], check=check, text=True,
                          stdout=subprocess.PIPE, timeout=60).stdout.strip()


def active():
    line = ENV.read_text().strip()
    require(line.startswith("RR_RUN=/") and "\n" not in line, ENV)
    return Path(line[7:])


def safe(path):
    require(path.resolve() == path and path.is_relative_to(WORK) and path != WORK
            and not path.is_symlink() and not path.is_mount(), f"Небезопасный путь {path}")
    return path


def put(path, text):
    safe(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False) as f:
        f.write(text)
    Path(f.name).replace(path)


def copy(src, dst):
    safe(dst)
    require(not dst.exists(), f"Уже существует {dst}")
    dst.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["cp", "-a", "--reflink=auto", "--", src, dst], check=True)


def check(run):
    root = run/"http"
    require(json.loads((root/"current.json").read_text())["release"] == "volga-channels", root)
    ctx = json.loads((root/"qa-context.json").read_text())["release"]
    relief = json.loads((root/"relief-tiles.json").read_text())["release"]
    for folder in (root/ctx, root/"relief-tiles"/relief):
        require(folder.is_dir() and folder.resolve().is_relative_to(WORK), folder)
    for name in ("volga-base", "volga-channels"):
        db = run/"index"/(name+".gpkg")
        meta = root/"river-tiles"/name/"manifest.json"
        require(db.stat().st_size and json.loads(meta.read_text())["release"] == name, db)
    return ctx


def probe(run):
    ctx = check(run)
    pid = ctl("show", "-p", "MainPID", "--value", "river-range-map.service")
    require(pid.isdigit() and int(pid)>0, "Нет PID карты")
    argv = Path(f"/proc/{pid}/cmdline").read_bytes().decode().split("\0")
    for option, name in (("--root","http"), ("--store","index")):
        require(Path(argv[argv.index(option)+1]).resolve() == (run/name).resolve(), "Другой процесс карты")
    for path in ["current.json", "qa-context.json", "relief-tiles.json",
                 "river-tiles/volga-base/manifest.json", "river-tiles/volga-channels/manifest.json",
                 "river-tiles/volga-base/8/163/83.mvt", "river-tiles/volga-channels/8/163/83.mvt"]:
        with HTTP.open("http://127.0.0.1:18776/"+path, timeout=35) as res:
            data = res.read()
            if path.endswith(".json"):
                require(json.loads(data) == json.loads((run/"http"/path).read_text()), path)
            else:
                require(data, f"Пустой тайл {path}")
    require((run/"http"/ctx).exists(), ctx)
    ctl("is-active", "river-range-tunnel.service")


def switch(target):
    before = ENV.read_text()
    require(not ENV.is_symlink(), ENV)

    def set_run(text):
        with tempfile.NamedTemporaryFile("w", dir=ENV.parent, delete=False) as f:
            f.write(text)
        Path(f.name).replace(ENV)
        ctl("restart", "river-range-map.service")
    try:
        set_run(f"RR_RUN={target}\n")
        for attempt in range(12):
            try:
                probe(target)
                return
            except (OSError, RuntimeError, ValueError):
                if attempt == 11:
                    raise
                time.sleep(1)
    except BaseException:
        print("Возвращаю прежнее значение RR_RUN", flush=True)
        set_run(before)
        raise


def ids(paths):
    return {str(p.relative_to(WORK)): [p.stat().st_dev, p.stat().st_ino] for p in paths}


def candidates():
    paths = [safe(WORK/s) for s in CANDIDATES if (WORK/s).exists()]
    if CANDIDATES is OLD_TILES:
        check_tiles(paths)
        return paths
    duplicate = WORK/"russia-waterways.gpkg"
    if duplicate.is_file() and (WORK/"data/osm/waterways.gpkg").exists():
        if subprocess.run(["cmp", "-s", duplicate, WORK/"data/osm/waterways.gpkg"]).returncode == 0:
            paths.append(safe(duplicate))
        else:
            print("Отличается от извлечения, оставлен", duplicate)
    return paths


def prepare():
    old, new = safe(WORK/OLD), safe(WORK/NEW)
    if active() == WORK/"current" and (WORK/"current").resolve() == new:
        stop_old()
        return
    if active() == old and (WORK/"current").resolve() == new and new.exists():
        check(new)
        switch(WORK/"current")
        stop_old()
        return
    require(active() == old, "Ожидался исходный выпуск Волги")
    ctx = check(old)
    require(shutil.disk_usage(WORK).free > 25*2**30, "Нужно 25 ГиБ запаса")
    require(not (WORK/"current").is_symlink() and not (WORK/"current").exists(), "Занято work/current")
    for src, dst in INPUTS.items():
        require(safe(WORK/src).exists() and not safe(WORK/dst).exists(), src+" → "+dst)
    require(not new.exists(), new)
    with tempfile.TemporaryDirectory(prefix=".prepare-",dir=WORK) as tmp:
        stage = Path(tmp)
        for src, dst in INPUTS.items():
            print("Сохраняю", dst, flush=True)
            copy(WORK/src, stage/dst)
        release = stage/NEW
        copy(old/"http", release/"http")
        for name in ("volga-base", "volga-channels"):
            db = f"index/{name}.gpkg"
            copy(old/db, release/db)
        if (old/"data").exists():
            copy(old/"data", release/"data")
        # Never copy a live monitor file or in-progress tile. Cache is regenerated on demand.
        for name in ("qa-context.json", ctx, "relief-tiles.json", "relief-tiles"):
            dest = release/"http"/name
            src = dest.resolve(strict=True)
            require(dest.is_symlink() and src.is_relative_to(WORK/"map-http"), dest)
            dest.unlink()
            dest.symlink_to(src)
        (stage/"processing/volga/http").symlink_to(new/"http")
        check(release)
        outputs = [NEW, "processing/volga", *[v for v in INPUTS.values() if not v.startswith("processing/volga/")]]
        moved = []
        try:
            for name in outputs:
                dest = safe(WORK/name)
                require(not dest.exists(), dest)
                dest.parent.mkdir(parents=True, exist_ok=True)
                (stage/name).rename(dest)
                moved.append(dest)
            (WORK/"current").symlink_to(NEW)
            try:
                switch(WORK/"current")
            except BaseException:
                (WORK/"current").unlink()
                raise
        except BaseException:
            if active() == old:
                for dest in reversed(moved):
                    dest.rename(stage/dest.relative_to(WORK))
            raise
    print("Карта переключена. Проверяю старые службы.")
    stop_old()


def stop_old():
    require(active() == WORK/"current", "Карта не переключена")
    probe(WORK/"current")
    for unit in UNITS:
        if ctl("is-active",unit,check=False) in ("active","activating","reloading"):
            ctl("stop",unit)
    if ctl("is-enabled",UNITS[0],check=False) in ("enabled","enabled-runtime"):
        ctl("disable", UNITS[0])
    probe(WORK/"current")
    print("Проверьте карту через uralla.ru перед карантином.")


def verify():
    cur = WORK/"current"
    require(active() == cur and cur.resolve(strict=True) == WORK/NEW, "Другой активный выпуск")
    for name in INPUTS.values():
        require(safe(WORK/name).exists(), name)
    require((WORK/"processing/volga/http").resolve(strict=True)==WORK/NEW/"http","Потерян источник Волги")
    for unit in UNITS:
        state = ctl("is-active",unit,check=False)
        require(state in ("inactive","unknown","failed"), f"{unit} {state}")
    probe(cur)


def check_references(paths):
    # Include nested symlinks, even when their final destination is outside the trial.
    import posixpath
    def forbidden(name):
        return any(name == str(p) or name.startswith(str(p)+"/") for p in paths)
    for cfg in [WORK.parent/"backend-config.json", *(WORK/"backend").glob("*-last-ok.json")]:
        if cfg.exists():
            text = cfg.read_text()
            for path in paths:
                require(str(path) not in text, f"Осталась зависимость {cfg} → {path}")

    for parent, dirs, files in os.walk(WORK, onerror=raise_error):
        base = Path(parent)
        dirs[:] = [d for d in dirs if base/d not in paths and d != HOLD]
        for name in dirs+files:
            p = base/name
            if p.is_symlink():
                dest = posixpath.normpath(os.path.join(parent, os.readlink(p)))
                require(not forbidden(dest) and not forbidden(str(p.resolve())), f"Ссылка {p} → {dest}")
    for proc in Path("/proc").glob("[0-9]*"):
        try:
            if proc.stat().st_uid != os.getuid():
                continue
            for fd in [proc/"cwd", *(proc/"fd").iterdir()]:
                try:
                    dest = os.readlink(fd)
                except (OSError, ValueError):
                    continue
                require(not forbidden(dest), f"{proc} использует {dest}")
        except (FileNotFoundError, PermissionError):
            continue


def archive(paths):
    reports = WORK/"reports/legacy"
    for src in paths:
        if not src.is_dir():
            continue
        for parent, dirs, files in os.walk(src):
            dirs[:] = [d for d in dirs if d not in ("cache","river-tiles","assets")]
            for name in files:
                p = Path(parent)/name
                if p.is_symlink() or not (name.endswith((".json",".csv",".txt",".md",".log",".geojson"))
                                          or name == "04-final.gpkg"):
                    continue
                dest = reports/p.relative_to(WORK)
                if dest.exists():
                    subprocess.run(["cmp","-s",p,safe(dest)],check=True)
                else:
                    copy(p,dest)


def retire():
    verify()
    paths = candidates()
    require(paths, "Нет старых расчётов")
    hold = safe(WORK/HOLD)
    require(not hold.exists(), "Карантин уже существует")
    check_references(paths)
    archive(paths)
    hold.mkdir(mode=0o700)
    put(hold/"manifest.json", json.dumps(ids(paths)))
    try:
        for path in paths:
            dst = hold/path.relative_to(WORK)
            dst.parent.mkdir(parents=True, exist_ok=True)
            path.rename(dst)
        verify()
    except BaseException:
        restore()
        raise
    print("Карантин готов. Оригиналы ещё на диске.")
    subprocess.run(["du","-sh",hold],check=True)


def held():
    hold = safe(WORK/HOLD)
    data = json.loads(safe(hold/"manifest.json").read_text())
    require(set(data) <= set(CANDIDATES) | {"russia-waterways.gpkg"}, "Неизвестный путь")
    items = []
    for name, identity in data.items():
        p = safe(hold/name)
        if p.exists():
            require([p.stat().st_dev,p.stat().st_ino] == identity, p)
            items.append((p,safe(WORK/name)))
    return items


def restore():
    for path, target in held():
        require(not target.exists(), target)
        path.rename(target)
    finish()


def finish():
    root = WORK/HOLD
    parents = {parent for item in CANDIDATES for parent in Path(item).parents if parent!=Path(".")}
    for p in sorted(parents,key=lambda path:len(path.parts),reverse=True):
        if (root/p).is_dir():
            (root/p).rmdir()
    (root/"manifest.json").unlink()
    root.rmdir()


def purge():
    verify()
    items = held()
    check_references([src for src,_ in items]+[dst for _,dst in items])
    for src, dst in items:
        require(not dst.exists(), dst)
        print(src)
    if input("Удалить перечисленные оригиналы безвозвратно? Введите УДАЛИТЬ: ") != "УДАЛИТЬ":
        return
    verify()
    require(items==held(),"Карантин изменился")
    if CANDIDATES is OLD_TILES:
        check_tiles([src for src,_ in items])
        check_references([src for src,_ in items]+[dst for _,dst in items])
    for path,_ in items:
        subprocess.run(["rm", "-rf", "--one-file-system", "--", path], check=True)
    finish()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", nargs="?", default="plan",
                        choices=("plan","prepare","verify","retire","restore","rollback","purge"))
    global CANDIDATES,HOLD
    parser.add_argument("--legacy-tiles",action="store_true",help="Отдельный карантин старых карт России")
    args = parser.parse_args()
    action = args.action
    if args.legacy_tiles:
        if action not in ("plan","retire","restore","purge"):
            parser.error("Допустимы plan, retire, restore, purge")
        CANDIDATES = OLD_TILES
        HOLD = ".retired-map-20261212"
    require(WORK.is_dir() and Path("/mnt/nod").is_mount() and os.getuid()!=0, "Нужен uralla на NOD")
    if action == "plan":
        print("Активная карта",active(), "→",active().resolve())
        print("Кандидаты, без изменений",flush=True)
        for p in candidates():
            subprocess.run(["du","-shx",p],check=True)
        if (WORK/HOLD).exists():
            print("Карантин", *[str(p) for p,_ in held()],sep="\n")
        print("Выпуски",*[p.name for p in (WORK/"releases").iterdir()])
        return
    (WORK/"backend").mkdir(exist_ok=True)
    (WORK/"processing").mkdir(exist_ok=True)
    with (WORK/"backend/jobs.lock").open("a") as lock, (WORK/"processing/volga.lock").open("a") as build:
        fcntl.flock(build, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if action == "rollback":
            if (WORK/HOLD).exists():
                restore()
            check(WORK/OLD)
            switch(WORK/OLD)
        else:
            globals()[action]()
    print("Готово", action)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError, KeyError, sqlite3.Error, subprocess.SubprocessError) as err:
        sys.exit(f"Остановлено: {err}")
