#!/usr/bin/env python3
"""Publish a small GeoNames orientation overlay without rebuilding river tiles."""
import argparse
from collections import Counter
import fcntl
import json
import math
from pathlib import Path
import shutil
import tempfile
from urllib.request import urlopen
import zipfile

HERE = Path(__file__).resolve().parent
BASE = "https://download.geonames.org/export/dump/"
BOUNDS = (50.2, 50.2, 64.45, 56.55)
COUNTRIES = ("RU", "KZ")
CODES = {"PPL", "PPLA", "PPLA2", "PPLA3", "PPLA4", "PPLA5", "PPLC", "PPLL", "PPLS"}


def archive(cache, country, names=False, refresh=False):
    key = country + ("-names" if names else "")
    target = cache / f"{key}.zip"
    member = f"{country}.txt"
    if target.is_file() and not refresh:
        return target
    url = BASE + ("alternatenames/" if names else "") + f"{country}.zip"
    with tempfile.TemporaryDirectory(dir=cache) as temp:
        downloaded = Path(temp) / target.name
        with urlopen(url, timeout=35) as response, downloaded.open("wb") as file:
            limit = 80 * 1024 * 1024
            while chunk := response.read(64 * 1024):
                limit -= len(chunk)
                if limit < 0:
                    raise ValueError(f"Архив слишком большой: {url}")
                file.write(chunk)
        with zipfile.ZipFile(downloaded) as z:
            if z.getinfo(member).file_size == 0 or z.testzip() is not None:
                raise ValueError(f"Повреждённый архив: {url}")
        downloaded.replace(target)
    return target


def rows(path, country):
    with zipfile.ZipFile(path) as z, z.open(country + ".txt") as member:
        for raw in member:
            yield raw.decode("utf-8").rstrip("\r\n").split("\t")


def settlements(path, country, bounds=BOUNDS):
    w, s, e, n = bounds
    for p in rows(path, country):
        if len(p) < 19 or p[6] != "P" or p[7] not in CODES:
            continue
        lat, lon = float(p[4]), float(p[5])
        if w <= lon <= e and s <= lat <= n and p[1].strip():
            yield int(p[0]), p[1].strip(), round(lon, 5), round(lat, 5), int(p[14] or 0), p[7]


def russian_names(path, country, wanted):
    result = {}
    for p in rows(path, country):
        if (len(p) < 8 or p[2] != "ru" or p[6:8] != ["", ""] or
                (len(p) > 9 and p[9]) or not p[3].strip()):
            continue  # Discard historic, colloquial and expired aliases.
        ident = int(p[1])
        if ident not in wanted:
            continue
        score = (p[4] != "1", p[5] == "1", int(p[0]))
        if ident not in result or score < result[ident][0]:
            result[ident] = (score, p[3].strip())
    return {i: value[1] for i, value in result.items()}


def tier(pop, code):
    if pop >= 250_000:
        return "major", 5
    if pop >= 100_000 or code in {"PPLA", "PPLC"}:
        return "major", 5
    if pop >= 8_000 or (code == "PPLA2" and pop >= 5_000):
        return "town", 7
    if pop >= 1_000:
        return "village", 8
    return "village", 9 if pop >= 100 else 10


def load(cache, refresh, *, bounds=BOUNDS, countries=COUNTRIES):
    result = []
    for country in countries:
        places = list(settlements(archive(cache, country, refresh=refresh), country, bounds))
        if not places:
            raise ValueError(f"Нет населённых пунктов в выбранной области: {country}")
        names = russian_names(archive(cache, country, names=True, refresh=refresh),
                              country, {p[0] for p in places})
        for i, source_name, lon, lat, pop, code in places:
            size, zoom = tier(pop, code)
            result.append([names.get(i, source_name), lon, lat, size, zoom, pop, i])
    result.sort(key=lambda p: (p[4], -p[5], p[6]))
    # Keep the more prominent record when equivalent names refer to the same spot.
    grid, unique = {}, []
    for name, lon, lat, size, zoom, pop, i in result:
        key = name.casefold().replace("ё", "е")
        x, y = math.floor(lon / .02), math.floor(lat / .02)
        if any(math.hypot((lon-a)*math.cos(math.radians(lat)), lat-b) < .008
               for u in (-1, 0, 1) for v in (-1, 0, 1)
               for a, b in grid.get((key, x+u, y+v), ())):
            continue
        grid.setdefault((key, x, y), []).append((lon, lat))
        unique.append([name, lon, lat, size, zoom, pop])
    return unique


def publish(root, places):
    if not (root / "current.json").is_file() or not (root / "assets/maplibre-gl.js").is_file():
        raise ValueError("Сначала соберите хотя бы один выпуск карты")
    with (root.parent / (root.name + ".build.lock")).open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with tempfile.TemporaryDirectory(prefix=".map-places-", dir=root.parent) as directory:
            tmp = Path(directory)
            (tmp / "places.json").write_text(json.dumps({
                "source": "GeoNames", "license": "https://creativecommons.org/licenses/by/4.0/",
                "places": places}, ensure_ascii=False, separators=(",", ":"), allow_nan=False),
                encoding="utf-8")
            for name in ("tasks.js", "map.js", "map.css", "index.html"):
                shutil.copyfile(HERE / name, tmp / name)
            for name in ("places.json", "tasks.js", "map.js", "map.css", "index.html"):
                (tmp / name).replace(root / name)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--refresh", action="store_true")
    args = parser.parse_args()
    try:
        args.cache.mkdir(parents=True, exist_ok=True)
        places = load(args.cache, args.refresh)
        publish(args.root.resolve(), places)
        print(json.dumps(Counter(p[3] for p in places), ensure_ascii=False))
    except (OSError, ValueError, KeyError, zipfile.BadZipFile) as error:
        parser.exit(1, f"Слой не опубликован: {error}\n")


if __name__ == "__main__":
    main()
