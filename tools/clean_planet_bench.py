"""Remove only known scratch PBFs of one interrupted legacy Planet benchmark."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import re


def clean(work, relative, delete=False):
    if not re.fullmatch(r"[0-9]{6}-[a-z0-9_]{8}/scratch-[a-z0-9_]{8}", relative):
        raise ValueError("Ожидается имя прогона и его scratch-каталога")
    scratch = work / "planet-diffs" / relative
    if scratch.resolve(strict=True) != scratch or os.path.ismount(scratch):
        raise ValueError("Недопустимый путь к временному каталогу")
    with (work / "planet-west/prepare.lock").open("r") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        report = json.loads((scratch.parent / "report.json").read_text())
        if report.get("status") not in {"running", "failed"} or report.get("cache_only"):
            raise ValueError("Не найден отчёт прерванного теста")
        files = list(scratch.iterdir())
        for path in files:
            if (path.name not in {"candidate.osm.pbf", "waterways.osm.pbf"}
                    or path.is_symlink() or not path.is_file() or path.stat().st_nlink != 1):
                raise ValueError(f"Неожиданный файл, очистка отменена: {path}")
            print(f"{path}  {path.stat().st_size / 2**30:.2f} ГиБ")
        if delete:
            for path in files:
                path.unlink()
            scratch.rmdir()
            print("Временные данные удалены. Отчёт сохранён.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("relative")
    parser.add_argument("--delete", action="store_true")
    args = parser.parse_args()
    work = Path(__file__).resolve().parents[2] / "work"
    if work.is_relative_to("/mnt/nod") and not os.path.ismount("/mnt/nod"):
        parser.error("NOD не смонтирован")
    try:
        clean(work, args.relative, args.delete)
    except BlockingIOError:
        parser.error("Planet занята. Очистка отменена.")
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
