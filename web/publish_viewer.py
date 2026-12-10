#!/usr/bin/env python3
"""Update static map presentation without touching any data or releases."""
import argparse
import fcntl
from pathlib import Path
import shutil
import tempfile

HERE = Path(__file__).resolve().parent
FILES = ("map.js", "map.css", "index.html")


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
    parser.add_argument("--root", type=Path, required=True)
    args = parser.parse_args()
    try:
        publish_viewer(args.root)
    except (OSError, ValueError) as error:
        parser.exit(1, f"Интерфейс не обновлён: {error}\n")
    print("Оформление карты обновлено. Текущий выпуск и данные не изменены.")


if __name__ == "__main__":
    main()
