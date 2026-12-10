#!/usr/bin/env python3
"""Extract the national OSM waterway network into a reusable GeoPackage."""
import argparse
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import tempfile

WATERWAYS = ("river", "stream", "canal", "ditch", "drain")


def source_version(source):
    stat = source.stat()
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


def extract(source, output):
    if not source.is_file() or source.stat().st_size == 0:
        raise ValueError(f"Дамп отсутствует или пуст: {source}")
    if output.exists():
        raise FileExistsError(f"GeoPackage уже существует: {output}")
    for command in ("osmium", "ogr2ogr"):
        if shutil.which(command) is None:
            raise ValueError(f"Команда не найдена: {command}")
    version = source_version(source)
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".river-extract-", dir=output.parent) as tmp:
        work = Path(tmp)
        filtered = work / "waterways.osm.pbf"
        gpkg = work / "waterways.gpkg"
        print("1/2: извлекаю водотоки из OSM PBF", flush=True)
        # osmium keeps the nodes referenced by each matching way.
        subprocess.run(
            ["osmium", "tags-filter", str(source), "w/waterway=" + ",".join(WATERWAYS),
             "-o", str(filtered)],
            check=True,
        )
        if version != source_version(source):
            raise ValueError("OSM-дамп изменился во время чтения. Повторите после загрузки.")
        print("2/2: записываю линии и индекс в GeoPackage", flush=True)
        predicate = "waterway IN (" + ", ".join(f"'{kind}'" for kind in WATERWAYS) + ")"
        subprocess.run(
            ["ogr2ogr", "--config", "CPL_TMPDIR", str(work), "-f", "GPKG",
             "-nln", "waterways", "-where", predicate, str(gpkg), str(filtered), "lines"],
            check=True,
        )
        # GDAL's OSM driver carries non-promoted tags (including intermittent)
        # in other_tags. Also accept custom driver configs promoting that field.
        with sqlite3.connect(gpkg) as db:
            fields = {r[1] for r in db.execute("PRAGMA table_info(waterways)")}
            if not fields.intersection({"intermittent", "other_tags"}):
                raise ValueError("OGR не сохранил атрибуты intermittent/other_tags.")
            if db.execute("SELECT 1 FROM waterways LIMIT 1").fetchone() is None:
                raise ValueError("В GeoPackage нет речных линий.")
        # Publish only the validated output and refuse to replace a concurrent result.
        os.link(gpkg, output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="Скачанный исходный .osm.pbf")
    parser.add_argument("output", type=Path, help="Путь к новому .gpkg")
    args = parser.parse_args()
    source = Path(os.path.abspath(args.source))
    output = Path(os.path.abspath(args.output))
    if output.suffix.lower() != ".gpkg":
        parser.error("У выходного файла должно быть расширение .gpkg")
    if not source.name.lower().endswith(".osm.pbf"):
        parser.error("У входного файла должно быть расширение .osm.pbf")
    try:
        extract(source, output)
    except (OSError, ValueError, sqlite3.Error, subprocess.CalledProcessError) as exc:
        parser.exit(1, f"Ошибка: {exc}\n")
    print(output)


if __name__ == "__main__":
    main()
