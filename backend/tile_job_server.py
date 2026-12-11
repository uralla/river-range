#!/usr/bin/env python3
"""A local persistent heavy-job queue, separate from the bounded map workers."""
from argparse import Namespace
from contextlib import contextmanager, closing
from datetime import datetime
import fcntl
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import threading
import time

UNIT = "river-range-preview-jobs.service"
JOBS = ("rivers", "relief")


def add_parser(sub):
    p = sub.add_parser("server", help="Очередь обработки и локальный предпросмотр")
    commands = p.add_subparsers(dest="server_action", required=True)
    for name in ("start", "serve"):
        cmd = commands.add_parser(name)
        cmd.add_argument("--preview", type=Path, help="Каталог work/belaya-lazy.*")
    for name in ("status", "stop"):
        commands.add_parser(name)
    cmd = commands.add_parser("submit")
    cmd.add_argument("job", choices=JOBS)
    cmd.add_argument("--force", action="store_true", help="Только для рельефа")


class Queue:
    def __init__(self, path):
        self.path = path
        with self.db() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS queue (
                id INTEGER PRIMARY KEY, job TEXT NOT NULL, force INTEGER NOT NULL,
                state TEXT NOT NULL, updated TEXT NOT NULL, detail TEXT NOT NULL,
                due REAL NOT NULL DEFAULT 0)""")

    @contextmanager
    def db(self, write=False):
        with closing(sqlite3.connect(self.path, timeout=5)) as db, db:
            db.row_factory = sqlite3.Row
            if write:
                db.execute("BEGIN IMMEDIATE")
            yield db

    @staticmethod
    def stamp():
        return datetime.now().astimezone().isoformat(timespec="seconds")

    def submit(self, job, force):
        if job not in JOBS or (force and job != "relief"):
            raise ValueError("Разрешены только rivers, relief и relief --force.")
        with self.db(True) as db:
            prior = db.execute("""SELECT id,force FROM queue WHERE job=? AND
                state IN ('queued','running','waiting')""", (job,)).fetchone()
            if prior:
                if bool(prior["force"]) != force:
                    raise ValueError("Такая задача уже есть с другим параметром --force.")
                return prior["id"], False
            if db.execute("SELECT COUNT(*) FROM queue WHERE state IN ('queued','waiting')").fetchone()[0] >= 16:
                raise RuntimeError("Очередь заполнена.")
            return db.execute("""INSERT INTO queue (job,force,state,updated,detail)
                VALUES (?,?,'queued',?,'')""", (job, int(force), self.stamp())).lastrowid, True

    def claim(self):
        with self.db(True) as db:
            row = db.execute("""SELECT * FROM queue WHERE state IN ('queued','waiting') AND due<=?
                ORDER BY id LIMIT 1""", (time.time(),)).fetchone()
            if row:
                db.execute("UPDATE queue SET state='running',updated=?,detail='' WHERE id=?",
                           (self.stamp(), row["id"]))
            return row

    def finish(self, ident, state, detail="", delay=0):
        with self.db(True) as db:
            db.execute("UPDATE queue SET state=?,updated=?,detail=?,due=? WHERE id=?",
                       (state, self.stamp(), detail, time.time()+delay, ident))

    def recover(self):
        with self.db(True) as db:
            db.execute("""UPDATE queue SET state='interrupted',updated=?,
                detail='Демон перезапущен; отдельный процесс проверяется через rrctl status'
                WHERE state='running'""", (self.stamp(),))

    def recent(self):
        with self.db() as db:
            return list(db.execute("""SELECT * FROM queue ORDER BY
                (state IN ('queued','running','waiting')) DESC,id DESC LIMIT 20"""))


def execute_one(queue, launch, deferred):
    row = queue.claim()
    if row is None:
        return False
    ident, job = row["id"], row["job"]
    print(f"#{ident} {job}: старт проверки", flush=True)
    try:
        launch(job, bool(row["force"]), wait=True)
    except deferred as err:
        queue.finish(ident, "waiting", str(err), 60)
    except subprocess.CalledProcessError as err:
        if err.returncode == 75:
            queue.finish(ident, "waiting", "Garmin или River Range занят; повтор через минуту", 60)
        else:
            queue.finish(ident, "failed", f"Код завершения {err.returncode}; ./rrctl logs {job}")
    except (OSError, ValueError, RuntimeError, sqlite3.Error) as err:
        queue.finish(ident, "failed", str(err))
    else:
        queue.finish(ident, "complete", f"Журнал: ./rrctl logs {job}")
    return True


def resolve_preview(manager, path):
    if path is None:
        return None
    work = (manager.root / "work").resolve(strict=True)
    path = path.resolve(strict=True)
    if path.parent != work or not re.fullmatch(r"belaya-lazy\.[A-Za-z0-9]+", path.name):
        raise ValueError("Ожидается каталог work/belaya-lazy.* непосредственно внутри work.")
    if not (path/"http/current.json").is_file() or not (path/"index").is_dir():
        raise ValueError("Предпросмотр ещё не подготовлен.")
    return path


def dispatch(manager, args):
    module = sys.modules[type(manager).__module__]
    Deferred, atomic, ctl, systemd_quote, unit_state = (
        module.Deferred, module.atomic, module.ctl, module.systemd_quote, module.unit_state)
    action = args.server_action
    if action == "stop":
        ctl("stop", UNIT)
        print("Очередь и карта остановлены. Уже запущенный отдельный расчёт не убит.")
        return
    if manager.root.is_relative_to("/mnt/nod") and subprocess.run(
            ["mountpoint", "-q", "/mnt/nod"]).returncode != 0:
        raise RuntimeError("NOD не смонтирован.")
    directory = manager.state / "server"
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    queue = Queue(directory / "tasks.sqlite3")
    snapshot = directory / "tiles.json"
    if action == "submit":
        ident, new = queue.submit(args.job, args.force)
        print(f"#{ident}: " + ("в очереди" if new else "уже в очереди или выполняется"))
        print("Состояние:", unit_state(UNIT))
        return
    if action == "status":
        state = unit_state(UNIT)
        print("Сервер обработки:", state)
        for row in queue.recent():
            print(f"#{row['id']} {row['job']} · {row['state']} · {row['updated']} {row['detail']}")
        if state == "active" and snapshot.is_file():
            tiles = json.loads(snapshot.read_text())
            print("Тайлы:", json.dumps(tiles, ensure_ascii=False))
        return
    preview = resolve_preview(manager, args.preview)
    if action == "start":
        if unit_state(UNIT) not in {"inactive", "failed"}:
            raise RuntimeError("Сервер уже работает. Для смены карты сначала ./rrctl server stop.")
        location = Path(os.environ.get("XDG_CONFIG_HOME", str(Path.home()/".config"))) / "systemd/user"
        argv = [sys.executable, "-u", Path(__file__).with_name("manager.py"), "--config",
                manager.config, "server", "serve", *(["--preview", preview] if preview else [])]
        command = " ".join(systemd_quote(str(x)) for x in argv)
        atomic(location / UNIT, "[Unit]\nDescription=River Range local job and tile server\n"
               "[Service]\nType=exec\nUMask=0077\nRestart=on-failure\nRestartSec=5\n"
               f"ExecStart={command}\n[Install]\nWantedBy=default.target\n")
        ctl("daemon-reload")
        snapshot.unlink(missing_ok=True)
        ctl("start", UNIT)
        for _ in range(25):
            if snapshot.is_file():
                print("Сервер запущен. Статус: ./rrctl server status")
                return
            time.sleep(.2)
        raise RuntimeError(f"Готовность не подтверждена: journalctl --user -u {UNIT} -n 25")
        return
    with (directory/"server.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        run(queue, manager.launch, Deferred, preview, snapshot, atomic)


def run(queue, launch, deferred, preview, snapshot, atomic, *, endpoint=("192.168.1.81", 18770)):
    http = None
    thread = None
    stop = threading.Event()
    queue.recover()
    if preview:
        from functools import partial
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "web"))
        from lazy_tiles import Handler, PreviewServer, Tiles
        root, store = preview/"http", preview/"index"
        # This is the existing LAN preview route, never the public map port.
        address, port = endpoint
        http = PreviewServer((address, port), partial(Handler, directory=str(root)))
        try:
            http.tiles = Tiles(root, store)
        except BaseException:
            http.server_close()
            raise
        thread = threading.Thread(target=http.serve_forever, daemon=True)
        thread.start()
        print(f"Карта: http://{address}:{http.server_port}/", flush=True)

    def report():
        prior = None
        while not stop.is_set():
            data = http.tiles.status() if http is not None else {"enabled": False}
            if data != prior:
                atomic(snapshot, json.dumps(data, ensure_ascii=False))
                prior = data
            stop.wait(2)

    reporter = threading.Thread(target=report, daemon=True)
    reporter.start()
    try:
        while True:
            if thread and not thread.is_alive():
                raise RuntimeError("Остановился HTTP-поток карты.")
            if not execute_one(queue, launch, deferred):
                time.sleep(2)
    finally:
        stop.set()
        if http:
            http.shutdown()
            http.server_close()


def prepared_previews(manager):
    """Offer ready local layouts only; never rebuild or pick one silently."""
    work = manager.root / "work"
    ready = []
    for path in work.glob("belaya-lazy.*"):
        try:
            path = resolve_preview(manager, path)
            meta = path/"http/current.json"
            release = json.loads(meta.read_text())["release"]
            if not isinstance(release, str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", release):
                continue
            if (path/"index"/(release + ".gpkg")).is_file() and (
                    path/"http/river-tiles"/release/"manifest.json").is_file():
                ready.append((meta.stat().st_mtime, path))
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return [path for _, path in sorted(ready, reverse=True)][:10]


def menu(manager):
    def call(action, **options):
        dispatch(manager, Namespace(server_action=action, **options))

    def start_with_map():
        ready = prepared_previews(manager)
        if not ready:
            print("Нет готового предпросмотра. Однократно подготовьте его: "
                  "RR_PREVIEW_PREPARE_ONLY=1 bash deploy/preview-belaya-lazy.sh")
            return
        print("Готовые предпросмотры:")
        for i, path in enumerate(ready, 1):
            print(f"{i}. {path.name}")
        print("0. Назад")
        choice = input("Предпросмотр [1]: ").strip() or "1"
        if choice == "0":
            return
        if choice not in {str(n) for n in range(1, len(ready)+1)}:
            raise ValueError("Выберите номер предпросмотра из списка.")
        call("start", preview=ready[int(choice)-1])

    actions = {
        "1": lambda: call("status"),
        "2": start_with_map,
        "3": lambda: call("start", preview=None),
        "4": lambda: call("stop"),
        "5": lambda: call("submit", job="rivers", force=False),
        "6": lambda: call("submit", job="relief", force=False),
        "7": lambda: manager.logs("rivers"),
        "8": lambda: manager.logs("relief"),
    }
    while True:
        print("\nСервер обработки и тайлов\n"
              "1. Статус, очередь и тайлы\n"
              "2. Запустить с картой\n3. Запустить только очередь\n"
              "4. Остановить сервер (текущий расчёт продолжится)\n"
              "5. Поставить реки в очередь\n6. Поставить рельеф в очередь\n"
              "7. Журнал рек\n8. Журнал рельефа\n0. Назад")
        try:
            action = input("Выбор: ").strip()
            if action == "0":
                return
            if action in actions:
                actions[action]()
            else:
                print("Выберите пункт меню.")
        except (EOFError, KeyboardInterrupt):
            return
        except (OSError, ValueError, RuntimeError, sqlite3.Error, subprocess.SubprocessError) as err:
            print(f"Не выполнено: {err}", file=sys.stderr)
