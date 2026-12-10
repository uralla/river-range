#!/usr/bin/env bash
# Installs only the local backend environment. No services are registered or started.
set -euo pipefail

if [[ ! -x /usr/bin/python3 ]]; then
    printf '%s\n' 'Нужен системный Python: sudo apt-get install python3' >&2
    exit 1
fi

exec /usr/bin/python3 -I - "${BASH_SOURCE[0]}" "$@" <<'PY'
import argparse
import fcntl
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

SYSTEM = Path("/usr/bin/python3")
NOD = Path("/mnt/nod")
GARMIN = NOD / "garmin_dev"
DEFAULTS = {
    "pbf": GARMIN / "input/russia-latest.osm.pbf",
    "dem": GARMIN / "dem",
    "garmin_host": GARMIN / "host.yaml",
}
COMMANDS = {
    "git": "git", "osmium": "osmium-tool", "ogr2ogr": "gdal-bin",
    "ogrinfo": "gdal-bin", "flock": "util-linux", "mountpoint": "util-linux",
}
GDAL = (
    "from osgeo import gdal, gdal_array, ogr; "
    "assert gdal.GetDriverByName('GTiff') and gdal.GetDriverByName('SRTMHGT') "
    "and ogr.GetDriverByName('GPKG')"
)
GEO = {
    "Shapely>=2": (
        "import shapely; assert int(shapely.__version__.split('.')[0]) >= 2; "
        "from shapely import STRtree; from shapely.geometry import Point; "
        "assert int(STRtree([Point(0,0)]).query(Point(0,0))[0]) == 0"
    ),
    "pyproj>=3.6": (
        "import pyproj; "
        "assert tuple(map(int, pyproj.__version__.split('.')[:2])) >= (3,6); "
        "assert pyproj.Transformer.from_crs(4326,3857,always_xy=True).transform(0,0) == (0,0)"
    ),
}


def abort(message):
    raise RuntimeError(message)


def parser():
    p = argparse.ArgumentParser(description="Подготовить локальный River Range на Debian/Ubuntu, без запуска служб.")
    p.add_argument("--check", "--dry-run", action="store_true", help="проверить без записи и установки")
    p.add_argument("--root", type=Path, help="каталог проекта (обычно /mnt/nod/river-range)")
    p.add_argument("--pbf", type=Path, help="исходный OSM PBF (не копируется)")
    p.add_argument("--dem", type=Path, help="каталог DEM (не копируется)")
    p.add_argument("--garmin-host", type=Path, help="путь к host.yaml Garmin (только чтение при работе)")
    return p


def absolute(path):
    return Path(os.path.abspath(os.path.expanduser(os.fspath(path))))


def under(path, parent):
    return path == parent or parent in path.parents


def require_mount(*paths):
    if any(under(path, NOD) for path in paths):
        info = Path("/proc/self/mountinfo").read_text()
        if not any(line.split()[4] == str(NOD) for line in info.splitlines()):
            abort("Сначала смонтируйте /mnt/nod. На системный раздел ничего не записано.")


def regular_config(path):
    if path.is_symlink():
        abort(f"Ссылка вместо файла настроек недопустима: {path}")
    if not path.exists():
        return {}
    if not path.is_file():
        abort(f"Необычный тип файла настроек: {path}")
    config = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(config, dict):
        abort(f"Ожидается объект JSON в {path}")
    for key in ("root", "pbf", "dem", "python", "garmin_host"):
        if key in config and (not isinstance(config[key], str) or not config[key].strip()):
            abort(f"Неправильный путь {key} в {path}")
    return config


def resolve_paths(args, root, cfg):
    result = {}
    if "root" in cfg and absolute(cfg["root"]).resolve() != root:
        abort(f"Поле root в конфигурации не указывает на {root}; исправьте его или выберите правильный --root.")
    for key, default in DEFAULTS.items():
        result[key] = absolute(getattr(args, key) or cfg.get(key, default))
    result["root"] = root
    result["python"] = absolute(cfg.get("python", root / "work/backend-venv/bin/python"))
    require_mount(*result.values(), *(path.resolve() for key, path in result.items() if key != "python"))
    return result


def capable(python, code):
    if not python.is_file() or not os.access(python, os.X_OK):
        return False
    return subprocess.run([str(python), "-I", "-c", code], stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL, check=False).returncode == 0


def apt_missing():
    names = {package for command, package in COMMANDS.items() if not shutil.which(command)}
    for check, package in (
        (GDAL, "python3-gdal"),
        ("import yaml; assert yaml.safe_load('ok: true')['ok']", "python3-yaml"),
        ("import ensurepip, venv; assert ensurepip.version()", "python3-venv"),
    ):
        if not capable(SYSTEM, check):
            names.add(package)
    return sorted(names)


def assert_dirs(*paths):
    for path in paths:
        if path.is_symlink() or (path.exists() and not path.is_dir()):
            abort(f"Ожидается обычный рабочий каталог: {path}")
        nearest = path
        while not nearest.exists():
            nearest = nearest.parent
        if not os.access(nearest, os.W_OK | os.X_OK):
            abort(f"Нет прав на рабочий каталог: {nearest}")
        if under(path.resolve(), GARMIN.resolve()):
            abort(f"Рабочий каталог пересекается с каталогом Garmin: {path}")


def atomic_json(path, old, updated):
    if old == updated:
        return
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, prefix=".backend-config.",
                                     encoding="utf-8", delete=False) as handle:
        temp = Path(handle.name)
        try:
            json.dump(updated, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)
    fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def runtime_status(python):
    if python.parent.name != "bin" or python.name not in ("python", "python3"):
        abort("Поле python должно указывать на bin/python или bin/python3 виртуального окружения.")
    env = python.parent.parent
    if env.is_symlink():
        abort(f"Не изменяю виртуальное окружение через ссылку: {env}")
    if not env.exists():
        return env, False
    check = (
        "import os,sys; assert sys.prefix != sys.base_prefix; "
        "assert os.path.samefile(sys._base_executable,'/usr/bin/python3')"
    )
    marker = env / "pyvenv.cfg"
    options = dict(
        (key.strip().lower(), value.strip().lower())
        for line in marker.read_text().splitlines() if "=" in line
        for key, value in [line.split("=", 1)]
    ) if marker.is_file() else {}
    if options.get("include-system-site-packages") != "true" or not capable(python, check):
        abort(f"Существующее окружение не переустанавливаю: {env}. "
              "Нужно рабочее venv системного Python с --system-site-packages.")
    return env, True


def inspect(paths, *, report=True):
    pbf, dem, host, python, root = (paths[k] for k in ("pbf", "dem", "garmin_host", "python", "root"))
    if not pbf.is_file() or not os.access(pbf, os.R_OK) or not pbf.stat().st_size:
        abort(f"Не найден доступный непустой PBF: {pbf}")
    if not dem.is_dir() or not os.access(dem, os.R_OK | os.X_OK):
        abort(f"Не найден доступный каталог DEM: {dem}")
    if not report:
        return
    print(f"Проект: {root}\nOSM PBF: {pbf}\nDEM: {dem}\nPython: {python}", flush=True)
    if host.is_file() and os.access(host, os.R_OK):
        print(f"Garmin host.yaml: {host}", flush=True)
    else:
        print(f"Garmin host.yaml не читается: {host}. Ручная работа доступна; расписание потребует файл.",
              file=sys.stderr)


def install(args, root, cfg_file, initial, paths):
    inspect(paths)
    dirs = (root, root / "work", root / "work/map-http", root / "work/data",
            root / "work/data/static", root / "work/releases")
    assert_dirs(*dirs)
    python = paths["python"]
    env, exists = runtime_status(python)
    missing = apt_missing()
    geos = [requirement for requirement, check in GEO.items()
            if not capable(python if exists else SYSTEM, check)]
    if args.check:
        if missing:
            print("Нужно установить apt:", " ".join(missing))
        if not exists:
            print("Нужно создать venv:", env)
        if geos:
            print("Нужны пакеты venv:", ", ".join(geos))
        if exists and not capable(python, GDAL + "; import yaml"):
            print("В venv недоступны системные GDAL или PyYAML.")
            return 1
        print("Проверка без изменений.")
        return int(bool(missing or not exists or geos))
    if (not exists or geos) and not under(env.resolve(), root):
        abort(f"Не создаю и не меняю окружение вне проекта: {env}.")
    if under(env.resolve(), GARMIN.resolve()):
        abort(f"Не трогаю окружение Garmin: {env}.")
    if missing:
        if not shutil.which("sudo") or not shutil.which("apt-get"):
            abort("Нужны sudo и apt-get для установки: " + " ".join(missing))
        print("Установка недостающих пакетов apt:", " ".join(missing), flush=True)
        subprocess.run(["sudo", "apt-get", "update"], check=True)
        subprocess.run(["sudo", "apt-get", "install", "-y", "--no-install-recommends", *missing], check=True)
        if still := apt_missing():
            abort("Проверка после apt не прошла: " + " ".join(still))
    for directory in dirs:
        directory.mkdir(parents=True, exist_ok=True)
    created = False
    try:
        if not exists:
            env.parent.mkdir(parents=True, exist_ok=True)
            env.mkdir(mode=0o755)
            created = True
            subprocess.run([str(SYSTEM), "-I", "-m", "venv", "--system-site-packages", str(env)], check=True)
            runtime_status(python)
        if not capable(python, GDAL + "; import yaml"):
            abort(f"Системные GDAL и PyYAML не работают в окружении {env}.")
        needed = [name for name, check in GEO.items() if not capable(python, check)]
        if needed:
            print("Установка недостающих пакетов только в venv:", ", ".join(needed), flush=True)
            subprocess.run([str(python), "-I", "-m", "pip", "--disable-pip-version-check",
                            "install", "--only-binary=:all:", *needed], check=True)
        if any(not capable(python, check) for check in GEO.values()) or not capable(python, GDAL + "; import yaml"):
            abort("Проверка импортов после установки не прошла; конфигурация не изменена.")
    except BaseException:
        if created:
            shutil.rmtree(env)
        raise
    config = {**initial, **{key: str(path) for key, path in paths.items()}}
    if regular_config(cfg_file) != initial:
        abort(f"Настройки {cfg_file} изменились во время установки; не перезаписываю.")
    atomic_json(cfg_file, initial, config)
    print(f"Готово: {cfg_file}. Службы не включались и не запускались.")
    return 0


def main():
    args = parser().parse_args(sys.argv[2:])
    if os.geteuid() == 0:
        abort("Запускайте установщик обычным пользователем uralla, не через sudo. "
              "sudo запрашивается только для недостающих пакетов apt.")
    platform = {}
    for line in Path("/etc/os-release").read_text().splitlines():
        if "=" in line:
            key, value = line.split("=", 1)
            platform[key] = value.strip('"\'')
    if platform.get("ID") not in {"debian", "ubuntu"}:
        abort("Поддерживаются только Debian и Ubuntu.")
    repo = absolute(sys.argv[1]).resolve().parent.parent
    guessed = repo.parent if repo.name == "git" else NOD / "river-range"
    raw_root = absolute(args.root or guessed)
    root = raw_root.resolve()
    require_mount(repo, raw_root, root)
    if root == Path("/") or under(root, GARMIN.resolve()) or under(GARMIN.resolve(), root):
        abort(f"Укажите отдельный каталог River Range, не {root}.")
    cfg_file = root / "backend-config.json"
    initial = regular_config(cfg_file)
    paths = resolve_paths(args, root, initial)
    if args.check:
        return install(args, root, cfg_file, initial, paths)
    inspect(paths, report=False)
    assert_dirs(root)
    root.mkdir(parents=True, exist_ok=True)
    fd = os.open(root / ".install.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "r+") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            abort("На этом проекте уже запущена установка.")
        initial = regular_config(cfg_file)
        paths = resolve_paths(args, root, initial)
        return install(args, root, cfg_file, initial, paths)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, RuntimeError, subprocess.SubprocessError, ValueError) as error:
        print(f"Остановлено: {error}", file=sys.stderr)
        sys.exit(1)
PY
