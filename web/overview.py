#!/usr/bin/env python3
"""Build and validate high-precision z5 overview tiles without re-ranking rivers."""
import argparse
import fcntl
import json
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import tempfile

from publish_viewer import publish_viewer

MAX_SIZE = 2 * 1024 * 1024
MIN_RANK = 6
OVERVIEW_FILTER = (f"COALESCE(river_index,0)>={MIN_RANK} OR "
                   f"COALESCE(baseline_rank,0)>={MIN_RANK} OR COALESCE(mainstem,0)=1")
EXTENT = 4096


def overview_options():
    return ["-where", OVERVIEW_FILTER, "-dsco", f"MAX_SIZE={MAX_SIZE}", "-dsco", f"EXTENT={EXTENT}",
            "-dsco", "MAX_FEATURES=500000"]


def fields(blob):
    """Read protobuf wire tags, skipping nested fields without copying."""
    data = memoryview(blob)
    i = 0

    def varint():
        nonlocal i
        value = 0
        for shift in range(0, 70, 7):
            if i >= len(data):
                raise ValueError("Неполный MVT varint")
            byte = data[i]
            i += 1
            value |= (byte & 127) << shift
            if byte < 128:
                return value
        raise ValueError("Некорректный MVT varint")

    while i < len(data):
        tag = varint()
        kind = tag & 7
        if kind == 0:
            yield tag >> 3, varint()
        elif kind == 2:
            n = varint()
            end = i+n
            if end > len(data):
                raise ValueError("Неполное поле MVT")
            yield tag >> 3, data[i:end]
            i = end
        elif kind in (1, 5):
            i += 8 if kind == 1 else 4
            if i > len(data):
                raise ValueError("Неполное поле MVT")
        else:
            raise ValueError("Неподдерживаемое поле MVT")


def precision(blob):
    extents = []
    for field, layer in fields(blob):
        if field == 3 and isinstance(layer, memoryview):
            extents.append(next((v for k,v in fields(layer) if k == 5), EXTENT))
    return extents


def verify(tiles, index=None, *, zoom=5):
    paths = sorted(tiles.glob(f"{zoom}/*/*.mvt"))
    if not paths:
        if index is not None:
            with sqlite3.connect(index.resolve().as_uri() + "?mode=ro", uri=True) as db:
                if db.execute(f"SELECT 1 FROM main WHERE {OVERVIEW_FILTER} LIMIT 1").fetchone() is None:
                    return []  # A small area may deliberately have no overview rivers.
        raise ValueError(f"Не создано ни одного обзорного тайла z{zoom}, хотя есть крупные реки")
    for path in paths:
        extents = precision(path.read_bytes())
        if not extents or any(n != EXTENT for n in extents):
            raise ValueError(f"{path.relative_to(tiles)}: снижена точность MVT ({extents}); старые тайлы сохранены")
    return paths


def build_z6(index, stage):
    """Build z6 in one GDAL pass with the same main layer as on-demand z6."""
    subprocess.run(["ogr2ogr", "-q", "-f", "MVT", str(stage), str(index), "main",
                    "-dsco", "FORMAT=DIRECTORY", "-dsco", "TILE_EXTENSION=mvt",
                    "-dsco", "COMPRESS=NO", "-dsco", "MINZOOM=6", "-dsco", "MAXZOOM=6",
                    "-dsco", "SIMPLIFICATION=1", "-dsco", "SIMPLIFICATION_MAX_ZOOM=0",
                    "-dsco", f"MAX_SIZE={MAX_SIZE}", "-dsco", f"EXTENT={EXTENT}",
                    "--config", "GDAL_NUM_THREADS", "2"], check=True)
    return verify(stage, zoom=6)


def refresh(run):
    run = run.resolve(strict=True)
    root = run/"http"
    indexes = run/"index"
    current = json.loads((root/"current.json").read_text())
    if not current.get("basin_clip"):
        raise ValueError("Нужен готовый предпросмотр бассейна с речным индексом")
    names = []
    with (run/(root.name + ".build.lock")).open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        for db in sorted(indexes.glob("*.gpkg")):
            release = db.stem
            target = root/"river-tiles"/release
            if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", release) or not (target/"manifest.json").is_file():
                continue
            with tempfile.TemporaryDirectory(prefix=".z5-", dir=run) as tmp:
                stage = Path(tmp)/"mvt"
                subprocess.run(["ogr2ogr", "-q", "-f", "MVT", str(stage), str(db), "main",
                                "-dsco", "FORMAT=DIRECTORY", "-dsco", "TILE_EXTENSION=mvt",
                                "-dsco", "COMPRESS=NO", "-dsco", "MINZOOM=5", "-dsco", "MAXZOOM=5",
                                "-dsco", "SIMPLIFICATION_MAX_ZOOM=0", *overview_options()], check=True)
                tiles = verify(stage, db)
                old_extents = sorted({extent for tile in (target/"5").glob("*/*.mvt")
                                      for extent in precision(tile.read_bytes())})
                print(f"{release}: прежняя точность z5: {old_extents or 'нет тайлов'}", flush=True)
                before = indexes/("z5-before-"+release)
                if (target/"5").is_dir() and not before.exists():
                    shutil.copytree(target/"5", before)
                new = set()
                for tile in tiles:
                    rel = tile.relative_to(stage)
                    new.add(rel)
                    dest = target/rel
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    tile.replace(dest)
                for stale in (target/"5").glob("*/*.mvt"):
                    if stale.relative_to(target) not in new:
                        stale.unlink()
                names.append(release)
                print(f"{release}: {len(tiles)} тайлов z5, точность {EXTENT}", flush=True)
    if not names:
        raise ValueError("Нет готового локального речного индекса")
    publish_viewer(root)
    print("Обзор z5 обновлён; z6–12 и данные не изменились.")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--run", type=Path, required=True, help="Каталог готового прогона volga-lazy.* / belaya-lazy.*")
    args = p.parse_args()
    try:
        refresh(args.run)
    except (OSError, ValueError, subprocess.SubprocessError) as err:
        p.exit(1, f"Обзор не обновлён: {err}\n")
