"""Write one persistent, combined journal per managed calculation."""
from contextlib import contextmanager
from datetime import datetime, timezone
import os
from pathlib import Path
import sys
import threading
import time


def note(message):
    print(f"{datetime.now(timezone.utc).isoformat(timespec='seconds')}  {message}", flush=True)


def _quiet_heartbeat(fd, stop, interval, started_size):
    last_output = time.monotonic()
    size = started_size
    while not stop.wait(interval):
        try:
            current = os.fstat(fd).st_size
            if current != size:
                size, last_output = current, time.monotonic()
                continue
            seconds = int(time.monotonic() - last_output)
            stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
            line = (f"\n{stamp}  Задача ещё запущена; новых строк около {seconds // 60} мин. "
                    "Это не подтверждает прогресс расчёта.\n").encode()
            os.write(fd, line)
            size = current + len(line)
        except OSError:
            # A journal error should not raise asynchronously inside a calculation.
            return


@contextmanager
def capture(path: Path, *, heartbeat_seconds=300):
    """Capture both Python and inherited child output. Keep systemd's service log outside."""
    stdout, stderr = sys.stdout, sys.stderr
    stdout.flush()
    stderr.flush()
    stop = threading.Event()
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_APPEND, 0o600)
    saved = []
    thread = None
    try:
        for target in (1, 2):
            saved.append((target, os.dup(target)))
            os.dup2(fd, target)
        thread = threading.Thread(target=_quiet_heartbeat,
                                  args=(fd, stop, heartbeat_seconds, os.fstat(fd).st_size),
                                  daemon=True)
        thread.start()
        yield
    finally:
        stop.set()
        if thread is not None and thread.is_alive():
            thread.join()
        try:
            stdout.flush()
            stderr.flush()
        finally:
            for target, original in reversed(saved):
                try:
                    os.dup2(original, target)
                finally:
                    os.close(original)
            os.close(fd)
