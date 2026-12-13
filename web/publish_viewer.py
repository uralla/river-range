#!/usr/bin/env python3
"""Update static map presentation without touching any data or releases."""
import argparse
import fcntl
import json
from pathlib import Path
import shutil
import tempfile

HERE = Path(__file__).resolve().parent
FILES = ("tasks.js", "map.js", "map.css", "index.html")


def stage_viewer(directory):
    for name in FILES:
        shutil.copyfile(HERE / name, directory / name)


def publish_viewer(root):
    root = root.resolve()
    with (root.parent / (root.name + ".build.lock")).open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if not (root / "current.json").is_file() or not (root / "assets/maplibre-gl.js").is_file():
            raise ValueError("Сначала соберите хотя бы один выпуск карты")
        with tempfile.TemporaryDirectory(prefix=".map-viewer-", dir=root.parent) as tmp:
            directory = Path(tmp)
            stage_viewer(directory)
            # Replace HTML last so its cache-busted asset exists when it is loaded.
            for name in FILES:
                (directory / name).replace(root / name)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    scope = parser.add_mutually_exclusive_group(required=True)
    scope.add_argument("--root", type=Path)
    scope.add_argument("--preview-work", type=Path, help="Обновить интерфейс готовых локальных предпросмотров")
    args = parser.parse_args()
    try:
        if args.root:
            publish_viewer(args.root)
        else:
            work = args.preview_work.resolve(strict=True)
            roots = []
            for prefix in ("volga-lazy", "volga-fork", "belaya-lazy", "chapaevka-fork"):
                for run in sorted(work.glob(f"{prefix}.*")):
                    root = run / "http"
                    if run.is_symlink() or root.is_symlink() or not (root/"assets/maplibre-gl.js").is_file():
                        continue
                    if not (root/"current.json").is_file():
                        continue
                    current = json.loads((root/"current.json").read_text())
                    if current.get("basin_clip"):
                        roots.append(root)
            if not roots:
                raise ValueError("Нет готовых локальных предпросмотров.")
            for root in roots:
                publish_viewer(root)
                print(root.parent.name, flush=True)
    except (OSError, ValueError) as error:
        parser.exit(1, f"Интерфейс не обновлён: {error}\n")
    print("Оформление карты обновлено. Текущий выпуск и данные не изменены.")


if __name__ == "__main__":
    main()
