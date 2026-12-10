#!/usr/bin/env python3
"""Local River Range console. systemd starts only unprivileged user jobs."""
from __future__ import annotations

import argparse
import calendar
from contextlib import closing, contextmanager
from datetime import datetime, time, timedelta, timezone
import fcntl
import json
import os
from pathlib import Path
import pwd
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
from zoneinfo import ZoneInfo

REPO = Path(__file__).resolve().parents[1]
DEFAULT_ROOT = REPO.parent if REPO.name == "git" else Path("/mnt/nod/river-range")
TIMER = "river-range-schedule.timer"
SERVICE = "river-range-schedule.service"
JOBS = ("rivers", "relief")
LEGACY = {
    "rivers": ("river-range-russia-extract", "river-range-russia-rank",
               "river-range-russia-large", "river-range-russia-streams"),
    "relief": ("river-range-relief",),
}
GARMIN_SERVICE = "uralla-build-daemon.service"


class Deferred(RuntimeError):
    """The job must wait; its last-success timestamp does not change."""


def now():
    return datetime.now(timezone.utc)


def due_after(stamp):
    """Two calendar months; clamp a day missing in the target month."""
    month = stamp.month + 1
    year = stamp.year + month // 12
    month = month % 12 + 1
    return stamp.replace(year=year, month=month,
                         day=min(stamp.day, calendar.monthrange(year, month)[1]))


def within_window(stamp, begin, end):
    local = stamp.time()
    return begin <= local < end if begin < end else local >= begin or local < end


def read_json(path, default=None):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default


def atomic(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            file.write(content)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def save(path, data):
    atomic(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")


def unit(job):
    return f"river-range-local-{job}.service"


def ctl(*args, user=True, check=True, capture=False):
    return subprocess.run(["systemctl", *(["--user"] if user else []), *args],
                          check=check, text=True, capture_output=capture, timeout=30)


def unit_state(name, *, user=True):
    p = ctl("show", "-p", "ActiveState", "--value", name, user=user, check=False, capture=True)
    value = p.stdout.strip()
    if not value and ("not found" in p.stderr.lower() or "could not be found" in p.stderr.lower()):
        return "inactive"
    if not value:
        raise RuntimeError(f"systemd не ответил для {name}: {p.stderr.strip()}")
    return value


def active(name, *, user=True):
    return unit_state(name, user=user) not in {"inactive", "failed"}


def all_legacy():
    return [name + ".service" for group in LEGACY.values() for name in group]


@contextmanager
def lock(path, *, create, busy):
    flags = os.O_RDWR | os.O_CLOEXEC | os.O_NOFOLLOW
    if create:
        flags |= os.O_CREAT
    try:
        fd = os.open(path, flags, 0o660)
    except OSError as err:
        raise RuntimeError(f"Не удалось открыть блокировку {path}: {err}") from err
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as err:
            raise Deferred(busy) from err
        yield
    finally:
        os.close(fd)


class Manager:
    def __init__(self, path):
        self.config = path.resolve()
        try:
            self.cfg = read_json(self.config)
            if not isinstance(self.cfg, dict):
                raise ValueError(f"Не найдена конфигурация {self.config}. Сначала bash deploy/install-local.sh")
            self.root = Path(self.cfg["root"]).resolve(strict=True)
            self.state = self.root / "work/backend"
            self.python = Path(self.cfg["python"])
            self.tz = ZoneInfo(self.cfg.get("timezone", "Asia/Yekaterinburg"))
            self.begin = time.fromisoformat(self.cfg.get("night_start", "21:00"))
            self.end = time.fromisoformat(self.cfg.get("night_end", "00:00"))
            if self.begin == self.end or self.begin.tzinfo or self.end.tzinfo:
                raise ValueError("Окно должно быть задано разными местными часами начала и конца.")
        except KeyError as err:
            raise ValueError(f"Некорректная конфигурация {self.config}: {err}") from err

    def last(self, job):
        return read_json(self.state / f"{job}-last-ok.json", {})

    def can_schedule(self, stamp):
        local = stamp.astimezone(self.tz)
        if not within_window(local, self.begin, self.end):
            return False, f"вне окна {self.begin:%H:%M}–{self.end:%H:%M} ({self.tz.key})"
        last = self.last("rivers").get("finished")
        if last:
            due = due_after(datetime.fromisoformat(last).astimezone(self.tz))
            if local < due:
                return False, f"следующий расчёт не раньше {due:%Y-%m-%d %H:%M %Z}"
        previous = read_json(self.state / "rivers-status.json", {})
        if previous.get("status") in {"failed", "interrupted"} and previous.get("finished"):
            ready = datetime.fromisoformat(previous["finished"]) + timedelta(hours=6)
            if stamp < ready:
                return False, f"после ошибки повтор не раньше {ready.astimezone(self.tz):%Y-%m-%d %H:%M %Z}"
        return True, "срок подошёл, ночное окно открыто; проверяю занятость"

    def garmin_state(self):
        import yaml

        host = Path(self.cfg.get("garmin_host", "/mnt/nod/garmin_dev/host.yaml")).resolve(strict=True)
        service = ctl("show", "-p", "WorkingDirectory", "--value", GARMIN_SERVICE,
                      user=False, check=False, capture=True).stdout.strip()
        if service and service != "/" and Path(service).resolve() != host.parent:
            raise RuntimeError(f"Garmin запускается из {service}, а указан {host}. Уточните garmin_host.")
        cfg = yaml.safe_load(host.read_text(encoding="utf-8"))
        if not isinstance(cfg, dict) or cfg.get("schema_version") != 1:
            raise RuntimeError(f"Неизвестный формат Garmin host.yaml: {host}")
        value = cfg.get("paths", {}).get("work_root")
        path = Path(value).expanduser() if isinstance(value, str) else Path()
        if not path.is_absolute():
            raise RuntimeError(f"В {host} нужен абсолютный paths.work_root")
        return (path / "state").resolve(strict=True)

    @contextmanager
    def guard(self):
        """Use exactly the same inode as OSM-Topo, not a separately named lock."""
        for place in (self.root, *(Path(self.cfg[k]) for k in ("pbf", "dem", "garmin_host") if k in self.cfg)):
            if place.resolve().is_relative_to("/mnt/nod"):
                if subprocess.run(["mountpoint", "-q", "/mnt/nod"], check=False).returncode:
                    raise RuntimeError("NOD не смонтирован; запись на системный SSD исключена.")
                break
        self.state.mkdir(parents=True, exist_ok=True)
        with lock(self.state / "jobs.lock", create=True, busy="Уже идёт обработка River Range"):
            for name in all_legacy():
                if active(name, user=False):
                    raise Deferred(f"ещё работает {name}")
            garmin = self.garmin_state()
            with lock(garmin / "pipeline.lock", create=False, busy="сборка Garmin занята"):
                # Garmin can briefly release the lease when upgrading SH -> EX.
                # A running history row prevents us from cutting into that gap.
                db = garmin / "history.sqlite3"
                with closing(sqlite3.connect(db.resolve(strict=True).as_uri()+"?mode=ro", uri=True, timeout=1)) as conn:
                    if conn.execute("SELECT 1 FROM builds WHERE status='running' LIMIT 1").fetchone():
                        raise Deferred("у Garmin есть незавершённая сборка")
                yield

    def worker(self, job, *, scheduled=False, force=False):
        if scheduled:
            eligible, reason = self.can_schedule(now())
            if not eligible:
                print(f"Автозапуск пропущен: {reason}.")
                return
        try:
            with self.guard():
                # Repeat the check after taking locks; manual success may have just arrived.
                if scheduled:
                    eligible, reason = self.can_schedule(now())
                    if not eligible:
                        print(f"Автозапуск пропущен: {reason}.")
                        return
                runs = self.state / "runs"
                runs.mkdir(exist_ok=True)
                stamp = now().strftime("%Y%m%d-%H%M%S")
                run = Path(tempfile.mkdtemp(prefix=f"{job}-{stamp}-", dir=runs))
                print(f"Каталог: {run}", flush=True)
                record = {"job": job, "status": "running", "run": str(run),
                          "started": now().isoformat(), "scheduled": scheduled}
                current = self.state / f"{job}-status.json"
                save(current, record)
                try:
                    import jobs
                    def interrupted(*unused):
                        raise KeyboardInterrupt
                    signal.signal(signal.SIGTERM, interrupted)
                    result = jobs.run(REPO, self.cfg, job, run, force=force)
                except BaseException as err:
                    record.update(status="interrupted" if isinstance(err, KeyboardInterrupt) else "failed",
                                  error=str(err) or type(err).__name__, finished=now().isoformat())
                    save(current, record)
                    save(run / "job.json", record)
                    raise
                record.update(status="complete", finished=now().isoformat(), result=result)
                save(run / "job.json", record)
                save(self.state / f"{job}-last-ok.json", record)
                save(current, record)
                print("Готово:", json.dumps(result, ensure_ascii=False), flush=True)
        except Deferred as err:
            print(f"Обработка отложена: {err}.")
            if not scheduled:
                raise SystemExit(75)

    def doctor(self):
        if not self.python.is_absolute() or not os.access(self.python, os.X_OK):
            raise RuntimeError(f"Python окружения не запускается: {self.python}")
        for command in ("osmium", "ogr2ogr", "systemctl", "systemd-run", "journalctl"):
            if not shutil.which(command):
                raise RuntimeError(f"Не найдена команда {command}")
        for key in ("pbf", "dem"):
            p = Path(self.cfg[key])
            if not os.access(p, os.R_OK) or not (p.is_file() if key == "pbf" else p.is_dir()):
                raise RuntimeError(f"Нет доступа к {p}")
        subprocess.run([self.python, "-c",
                        "import shapely,pyproj,yaml; from osgeo import ogr,gdal; "
                        "assert int(shapely.__version__.split('.')[0]) >= 2; "
                        "assert tuple(map(int,pyproj.__version__.split('.')[:2])) >= (3,6); "
                        "assert ogr.GetDriverByName('GPKG') and ogr.GetDriverByName('MVT') and gdal.GetDriverByName('PNG')"],
                       check=True)
        print(f"Готово окружение: {self.python}")
        for region in ("eu", "si", "as", "ar"):
            path = self.root / f"work/data/static/hydrobasins-{region}-lev08-valid.gpkg"
            if not path.is_file() or path.stat().st_size == 0:
                raise RuntimeError(f"Не найден HydroBASINS: {path}")
        state = self.garmin_state()
        for name in ("pipeline.lock", "history.sqlite3"):
            if not (state / name).is_file():
                raise RuntimeError(f"Не найден рабочий файл Garmin: {state / name}")
        print(f"Блокировка Garmin: {state / 'pipeline.lock'}")

    def launch(self, job, force):
        for name in all_legacy():
            if active(name, user=False):
                raise RuntimeError(f"Уже работает {name}")
        # A second check in worker closes the gap between this probe and systemd-run.
        with self.guard():
            pass
        subprocess.run(["systemd-run", "--user", f"--unit={unit(job)}",
                        "--service-type=exec", "--collect", "-p", "Nice=15",
                        "-p", "CPUQuota=150%" if job == "rivers" else "CPUQuota=50%",
                        "-p", "MemoryHigh=65%" if job == "rivers" else "MemoryHigh=600M",
                        "-p", "MemoryMax=80%" if job == "rivers" else "MemoryMax=1G",
                        str(self.python), "-u", str(Path(__file__).resolve()),
                        "--config", str(self.config), "worker", job, *(["--force"] if force else [])],
                       check=True)
        print(f"Журнал: journalctl --user -fu {unit(job)} -o cat")

    def status(self):
        print(f"OSM: {self.cfg['pbf']}")
        print(f"DEM: {self.cfg['dem']}")
        print(f"Свободно: {shutil.disk_usage(self.root).free / 2**30:.1f} ГиБ")
        print(f"Планировщик: {unit_state(TIMER)} · автозадача: {unit_state(SERVICE)}")
        print(f"Окно: {self.begin:%H:%M}–{self.end:%H:%M} {self.tz.key}, интервал 2 календарных месяца")
        last = self.last("rivers").get("finished")
        if last:
            due = due_after(datetime.fromisoformat(last).astimezone(self.tz))
            print(f"Следующий срок: {due:%Y-%m-%d %H:%M %Z}, запуск в первом свободном окне")
        else:
            print("Следующий срок: первое свободное ночное окно после включения")
        for job, title in (("rivers","Реки"), ("relief","Рельеф")):
            print(f"\n{title}: {unit_state(unit(job))}")
            for name in LEGACY[job]:
                if active(name + ".service", user=False):
                    print(f"  Отдельный прежний процесс: {name}.service")
            status = read_json(self.state / f"{job}-status.json", {})
            if status:
                if status.get("status") == "running" and not active(unit(job)) and (
                        not status.get("scheduled") or not active(SERVICE)):
                    status["status"] = "interrupted"
                print("  Последняя задача:", status.get("status"), status.get("run", ""))
                if status.get("error"):
                    print("  Ошибка:", status["error"])
            done = self.last(job)
            if done:
                print("  Последний успех:", done.get("finished"))
                result = done.get("result", {})
                if job == "rivers":
                    counts = result.get("counts") or {k:result[k] for k in ("fine","coarse") if isinstance(result.get(k),dict)}
                    print("  Результат:", result.get("coarse", done.get("run")))
                    if counts:
                        print("  Участки рек и ручьёв:", json.dumps(counts, ensure_ascii=False))
                    if result.get("comparison"):
                        print("  Сверка:", result["comparison"])
                else:
                    print("  Рельеф:", result.get("release"), result.get("tiles"), "тайлов по зумам")
        http = self.root / "work/map-http"
        current = read_json(http/"current.json", {})
        relief = read_json(http/"relief-tiles.json", {})
        print("\nНа карте:")
        if current:
            print("  Реки:", current.get("release"), current.get("features"))
        if relief:
            print("  Рельеф:", relief.get("release"), relief.get("tiles"), "тайлов по зумам")
        elif (http/"relief.json").is_file():
            print("  Рельеф: пробный локальный участок")
        else:
            print("  Рельеф не опубликован")
        import jobs
        candidate = jobs.ready_relief(self.root, self.state)
        if candidate and candidate.get("relief_staged"):
            print("  Кандидат рельефа:", candidate["relief_staged"], candidate["tiles"])

    def publish_relief(self):
        import jobs
        ready = jobs.ready_relief(self.root, self.state)
        staged = ready.get("relief_staged") if ready else None
        if not staged:
            if ready and ready.get("published"):
                print("Готовый рельеф уже опубликован:", ready["release"])
                return
            raise RuntimeError("Нет готового набора. Сначала подготовьте рельеф.")
        root = self.root / "work/map-http"
        subprocess.run([self.python, "-u", REPO/"web/publish_viewer.py", "--root", root], check=True)
        subprocess.run([self.python, "-u", REPO/"web/build_relief_tiles.py", "publish",
                        "--staged", staged, "--root", root], check=True)

    def adopt(self, folder):
        folder = folder.resolve(strict=True)
        if not folder.is_relative_to(self.root / "work"):
            raise ValueError("Каталог прогона должен лежать внутри work.")
        with self.guard():
            data = {}
            dates = []
            comparison = read_json(folder/"compare.geojson", {})
            if comparison.get("type") != "FeatureCollection" or not isinstance(comparison.get("features"), list):
                raise RuntimeError("Нет завершённой сверки compare.geojson; сначала сравните проходы.")
            for part in ("fine", "coarse"):
                report = read_json(folder/part/"rank-pass-summary.json", {})
                gpkg = folder/part/"01-ranked/01-ranked.gpkg"
                if not gpkg.is_file() or report.get("status") != "RANKED_REQUIRES_MAP_REVIEW":
                    raise RuntimeError(f"Не подтверждён проход {part}.")
                stats = report.get("ranking", {})
                if stats.get("version") != "ural-mac-inzer-v2-scc-rivers-headwaters" or "fixed_rank_streams" not in stats:
                    raise RuntimeError(f"{part}: прогон ещё по старым правилам.")
                dates.append(datetime.fromisoformat(report["stages"]["01-ranked"]["completed_at"]))
                data[part] = {"river_segments": stats["natural_segments"],
                              "rank_one_streams": stats["fixed_rank_streams"], "gpkg":str(gpkg)}
            moment = max(dates)
            if moment > now():
                raise ValueError("У отчёта дата из будущего.")
            previous = self.last("rivers").get("finished")
            if previous and moment < datetime.fromisoformat(previous):
                raise ValueError("Этот прогон старее уже учтённого успешного расчёта.")
            save(self.state / "rivers-last-ok.json",
                 {"job":"rivers", "status":"complete", "run":str(folder), "finished":moment.isoformat(),
                  "result":data, "adopted": True})
            print(f"Оба прохода учтены с {moment.astimezone(self.tz):%Y-%m-%d %H:%M %Z}; файлы не менялись.")

    def daemon(self, action):
        if action == "status":
            print(f"Планировщик: {unit_state(TIMER)}; автоматический расчёт: {unit_state(SERVICE)}")
            return
        if action == "stop":
            ctl("disable", "--now", TIMER)
            print("Новые автоматические запуски отключены. Уже запущенные расчёты продолжаются.")
            return
        self.doctor()
        directory = Path(os.environ.get("XDG_CONFIG_HOME", str(Path.home()/".config"))) / "systemd/user"
        argv = [self.python, "-u", Path(__file__).resolve(), "--config", self.config, "worker", "rivers", "--scheduled"]
        systemd_args = " ".join(systemd_quote(str(item)) for item in argv)
        existing = ctl("is-active", "--quiet", TIMER, check=False)
        if existing.returncode == 0:
            print("Планировщик уже включён.")
            return
        account = pwd.getpwuid(os.getuid()).pw_name
        linger = subprocess.check_output(["loginctl","show-user",account,"-p","Linger","--value"], text=True).strip()
        if linger != "yes":
            subprocess.run(["sudo","loginctl","enable-linger",account],check=True)
        atomic(directory / SERVICE, "[Unit]\nDescription=River Range automatic update\n"
               "[Service]\nType=oneshot\n"
               f"ExecStart={systemd_args}\nNice=15\nCPUQuota=150%\nMemoryHigh=65%\nMemoryMax=80%\n"
               "TimeoutStartSec=infinity\n")
        atomic(directory / TIMER, "[Unit]\nDescription=Check the River Range update window\n"
               "[Timer]\nOnCalendar=*-*-* *:00/10:00\nAccuracySec=30sec\n"
               f"Unit={SERVICE}\n[Install]\nWantedBy=timers.target\n")
        ctl("daemon-reload")
        ctl("enable", "--now", TIMER)
        print("Планировщик включён. Реальный расчёт стартует только в подходящее ночное окно.")


def systemd_quote(text):
    if any(c in text for c in "\r\n\0"):
        raise ValueError("Пути к запуску не должны содержать переводы строк.")
    return '"' + text.replace("\\","\\\\").replace('"','\\"').replace('%','%%').replace('$','$$') + '"'


def menu(manager):
    choices = {"1":manager.status, "2":lambda: manager.launch("rivers", False),
               "3":lambda: manager.launch("relief", False), "4":lambda: manager.daemon("status"),
               "5":lambda: manager.daemon("start"), "6":lambda: manager.daemon("stop"),
               "7":manager.doctor, "8":manager.publish_relief}
    while True:
        print("\nRiver Range\n1. Состояние и результаты\n2. Обработать реки\n3. Подготовить рельеф\n"
              "4. Статус планировщика\n5. Включить планировщик\n6. Отключить планировщик\n"
              "7. Проверить окружение\n8. Подключить готовый рельеф к карте\n0. Выход")
        try:
            answer = input("Выбор: ").strip()
        except (EOFError, KeyboardInterrupt):
            return
        if answer == "0":
            return
        if answer not in choices:
            print("Выберите пункт меню.")
            continue
        try:
            choices[answer]()
        except (OSError, ValueError, RuntimeError, sqlite3.Error, subprocess.SubprocessError) as err:
            print(f"Не выполнено: {err}", file=sys.stderr)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=DEFAULT_ROOT/"backend-config.json")
    sub = parser.add_subparsers(dest="action")
    for action in ("status","doctor","menu","schedule-check","publish-relief"):
        sub.add_parser(action)
    for action in ("run", "worker"):
        p = sub.add_parser(action)
        p.add_argument("job", choices=JOBS)
        p.add_argument("--force", action="store_true", help="Перестроить даже готовый рельеф")
        if action == "worker":
            p.add_argument("--scheduled", action="store_true")
    p = sub.add_parser("daemon")
    p.add_argument("operation", choices=("status","start","stop"))
    sub.add_parser("adopt-rivers").add_argument("folder", type=Path)
    p = sub.add_parser("logs")
    p.add_argument("job", choices=(*JOBS, "daemon"))
    p.add_argument("--follow", "-f", action="store_true")
    args = parser.parse_args()
    action = args.action or "menu"
    if os.getuid() == 0:
        parser.exit(1, "Запускайте rrctl как владелец рабочего каталога, не через sudo.\n")
    try:
        m = Manager(args.config)
        if action == "menu":
            if not sys.stdin.isatty():
                parser.error("Для скрипта укажите команду, например status.")
            menu(m)
        elif action == "status":
            m.status()
        elif action == "doctor":
            m.doctor()
        elif action == "run":
            if args.force and args.job != "relief":
                parser.error("--force действует только на рельеф")
            m.launch(args.job, args.force)
        elif action == "worker":
            if args.scheduled and (args.job != "rivers" or args.force):
                parser.error("По расписанию можно пересчитывать только реки")
            m.worker(args.job, scheduled=args.scheduled, force=args.force)
        elif action == "schedule-check":
            eligible, why = m.can_schedule(now())
            print(why)
            if eligible:
                with m.guard():
                    print("Реки и Garmin не заняты. Проверка не запускает сборку.")
        elif action == "daemon":
            m.daemon(args.operation)
        elif action == "publish-relief":
            m.publish_relief()
        elif action == "adopt-rivers":
            m.adopt(args.folder)
        elif action == "logs":
            service = SERVICE if args.job == "daemon" else unit(args.job)
            subprocess.run(["journalctl","--user","-u",service,"-o","cat","-n","30",
                            *(["-f"] if args.follow else ["--no-pager"])], check=True)
    except KeyboardInterrupt:
        raise SystemExit(130)
    except (OSError, ValueError, RuntimeError, sqlite3.Error, subprocess.SubprocessError) as err:
        parser.exit(1, f"Не выполнено: {err}\n")


if __name__ == "__main__":
    main()
