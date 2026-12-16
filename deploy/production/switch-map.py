"""Activate the checked national candidate or return to the preserved Volga release."""
import argparse
import fcntl
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
from urllib.request import build_opener, ProxyHandler, Request

ROOT = Path(__file__).resolve().parents[2]
WORK = ROOT.parent / "work"
sys.path.insert(0, str(ROOT / "web"))
from lazy_tiles import Tiles
from publish_viewer import publish_viewer

HTTP = build_opener(ProxyHandler({}))
VOLGA = "volga-channels"
SERVICE = "river-range-map.service"


def read(path):
    return json.loads(path.read_text())


def require(ok, message):
    if not ok:
        raise RuntimeError(str(message))


def prepare(base, release):
    info = read(base / "candidate.json")
    progress = read(base / "progress.json")
    run = base / release
    require(info["release"] == release and info["path"] == str(run) and not run.is_symlink(),
            "Указан другой кандидат")
    require(progress["phase"] == "ready" and not progress["failed"]
            and progress["completed"] == progress["total"] == info["basins"] + progress["empty"],
            "Сборка не завершена")
    http = run / "http"
    meta = read(http / "current.json")
    folder = http / "river-tiles" / release
    require(meta["release"] == release and read(folder / "manifest.json") == meta, "Манифест")
    ids = {b["id"] for b in meta["basins"]}
    require(len(ids) == len(meta["basins"]) == info["basins"] and "2080068680" in ids,
            "Неполный каталог")
    for key in ids:
        path = http / "downloads" / release / (key + ".gpkg")
        require(key.isdecimal() and path.is_file() and not path.is_symlink() and path.stat().st_size, path)
    for name in ("qa-context.json", "relief-tiles.json"):
        require((http / name).is_file(), name)
    require((http / read(http / "qa-context.json")["release"]).is_dir(), "Контекст")
    require((http / "relief-tiles" / read(http / "relief-tiles.json")["release"]).is_dir(), "Рельеф")
    if meta.get("waterbody_count"):
        require(len(read(folder / "waterbodies.geojson")["features"]) == meta["waterbody_count"],
                "Слой водоёмов не соответствует манифесту")
    if meta.get("subbasinCatalog"):
        require(read(folder / "subbasins.json"), "Справочник")
    require(any(p.stat().st_size for p in (folder / "5").glob("*/*.mvt")), "Обзор z5")
    if meta.get("static_maxzoom", 5) >= 6:
        require(any(p.stat().st_size for p in (folder / "6").glob("*/*.mvt")), "Обзор z6")
    tiles = Tiles(http, run / "index")
    require(release in tiles.release, "Нет индекса")
    require(tiles.get(release, 8, 163, 83)[0], "Нет тайла Волги")
    publish_viewer(http)
    print("Проверены индекс, тайлы и наличие файлов", len(ids), flush=True)
    return run


def probe(release):
    def get(path, head=False):
        req = Request("http://127.0.0.1:18776/" + path, method="HEAD" if head else "GET")
        with HTTP.open(req, timeout=35) as response:
            if head:
                return int(response.headers["Content-Length"])
            return response.read()
    for attempt in range(25):
        try:
            require(json.loads(get("current.json"))["release"] == release, "Не тот выпуск")
            require(json.loads(get("tasks.json"))["schema"] == 1, "Монитор")
            break
        except (OSError, ValueError, RuntimeError):
            if attempt == 24:
                raise
            time.sleep(1)
    require(get(f"river-tiles/{release}/8/163/83.mvt"), "Пустой тайл")
    if release != VOLGA:
        require(get(f"downloads/{release}/2080068680.gpkg", True) > 0, "Нет GPKG")
    subprocess.run(["systemctl","--user","is-active","--quiet","river-range-tunnel.service"],check=True)


def activate(link, target, release):
    previous = link.resolve(strict=True)
    old = read(previous / "http/current.json")["release"]
    def change(path, expected):
        with tempfile.TemporaryDirectory(dir=link.parent) as temp:
            new = Path(temp) / "link"
            new.symlink_to(path)
            new.replace(link)
        subprocess.run(["systemctl","--user","restart",SERVICE],check=True)
        probe(expected)
    if previous != target:
        try:
            change(target, release)
        except BaseException:
            print("Ошибка проверки. Возвращаю", old, flush=True)
            change(previous, old)
            raise
    else:
        probe(release)
    print("Активная карта", release)


def assembled_target(work, base, active, release):
    base = base.absolute()
    require(base == base.resolve(strict=True) and base.parent.parent == work / "geofabrik"
            and re.fullmatch(r"[0-9]{6}", base.parent.name)
            and re.fullmatch(r"assembled-[a-zA-Z0-9_]+", base.name), "Неверный каталог сборки")
    require(re.fullmatch(r"ru-[0-9]{8}-[0-9]{6}-[0-9]{9}", release), "Неверный номер сборки")
    transaction = read(base / "publication.json")
    require(transaction["previous"] == str(active), "Рабочая карта уже сменилась. Соберите обновление заново.")
    previous = read(active / "http/current.json")
    expected = ({row["id"] for row in previous["basins"]}
                if isinstance(previous.get("basins"), list) else
                {"2080068680"} if active == work / "releases/volga-8rqb1d"
                and previous["release"] == VOLGA else set())
    require(expected and set(transaction["coverage"]) == expected, "Не подтверждено прежнее покрытие")
    target = base / release
    meta = read(target / "http/current.json")
    require(meta.get("production_update") is True and not meta.get("survey_preview"),
            "Контрольный выпуск не публикуется")
    require(expected <= {row["id"] for row in meta["basins"]}, "Обновление уменьшает покрытие")
    return prepare(base, release)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("release")
    parser.add_argument("--assembled", type=Path)
    args = parser.parse_args()
    require(WORK == Path("/mnt/nod/river-range/work"), "Проверьте каталог")
    subprocess.run(["mountpoint","-q","/mnt/nod"], check=True)
    link = WORK / "current"
    env = Path.home() / ".config/river-range/map.env"
    require(env.read_text().strip() == f"RR_RUN={link}" and link.is_symlink(), "Проверьте RR_RUN")
    volga = WORK / "releases/volga-8rqb1d"
    base = WORK / "national/261207"
    with (WORK / ".switch-map.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        active = link.resolve(strict=True)
        require(active == volga or (active.parent == base and re.fullmatch(r"ru-\d{8}-\d{6}", active.name))
                or (active.parent.parent.parent == WORK / "geofabrik"
                    and re.fullmatch(r"assembled-[a-zA-Z0-9_]+", active.parent.name)
                    and re.fullmatch(r"ru-\d{8}-\d{6}-\d{9}", active.name)),
                "Неизвестный активный выпуск")
        require(read(volga / "http/current.json")["release"] == VOLGA, "Нет резервной Волги")
        if args.assembled:
            target = assembled_target(WORK, args.assembled, active, args.release)
        elif args.release == VOLGA:
            target = volga
        else:
            require(re.fullmatch(r"ru-\d{8}-\d{6}", args.release), "Неверный выпуск")
            target = base / args.release
            if active != target:
                prepare(base, args.release)
        activate(link, target, args.release)


if __name__ == "__main__":
    main()
