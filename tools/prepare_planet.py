#!/usr/bin/env python3
"""Prepare OSM waterways for complete HydroBASINS with seeds in western Russia."""
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time

from osgeo import ogr, gdal

REPO = Path(__file__).resolve().parents[1]
PLANET = "https://planet.openstreetmap.org/pbf"
NE_SHA256 = "22d0e3ad85eb3e27f17cabf8ba2d50e554fbc27a87796ff891d958185da62fb5"
NE = ("https://raw.githubusercontent.com/nvkelso/natural-earth-vector/v5.1.2/"
      "geojson/ne_10m_admin_1_states_provinces.geojson")
MERIDIAN = 92.9
VOLUME = 1024**3
WATERWAY = "w/waterway=river,stream,canal,ditch,drain"


def say(message):
    print(message, flush=True)


def polygon_parts(shape):
    kind = ogr.GT_Flatten(shape.GetGeometryType())
    if kind == ogr.wkbPolygon:
        if not shape.IsEmpty():
            yield shape
    elif kind in (ogr.wkbMultiPolygon, ogr.wkbGeometryCollection):
        for i in range(shape.GetGeometryCount()):
            yield from polygon_parts(shape.GetGeometryRef(i))


def union(shapes):
    polygons = ogr.Geometry(ogr.wkbMultiPolygon)
    for shape in shapes:
        shape = shape if shape.IsValid() else shape.MakeValid()
        for part in polygon_parts(shape):
            polygons.AddGeometry(part)
    if not polygons.GetGeometryCount():
        raise ValueError("Не найдено ни одного полигона")
    merged = polygons.UnionCascaded()
    if merged is None or merged.IsEmpty() or not merged.IsValid():
        raise ValueError("Некорректная геометрия объединения")
    return merged


def scope(path, *, nationwide=False):
    ds = ogr.Open(str(path))
    layer = ds.GetLayer()
    layer.SetAttributeFilter("adm0_a3 = 'RUS'")
    shapes, members = [], []
    for row in layer:
        ident = row["iso_3166_2"] or ""
        if not re.fullmatch(r"RU-[A-Z]{2,3}", ident):
            continue
        geom = row.GetGeometryRef()
        if geom is None or geom.IsEmpty():
            continue
        # Reject detached dateline pieces when testing whether a region is west
        # of the meridian. Include the whole selected administrative region.
        if nationwide or ident == "RU-KYA" or any(15 < p.GetEnvelope()[1] and p.GetEnvelope()[0] < MERIDIAN
                                    for p in polygon_parts(geom)):
            shapes.append(geom.Clone())
            members.append(ident)
    if not {"RU-KYA", "RU-KGD"} <= set(members):
        raise ValueError("В охвате нет Красноярского края или Калининградской области")
    return union(shapes), sorted(members)


def terminals(downstream):
    """Trace each L08 subbasin to its terminal; retain missing/cyclic as None."""
    answers = {}
    for start in downstream:
        path, seen = [], set()
        cur = start
        while cur not in answers and cur in downstream and cur not in seen:
            path.append(cur)
            seen.add(cur)
            nxt = downstream[cur]
            if nxt == 0:
                answers[cur] = cur
                break
            cur = nxt
        root = answers.get(cur)
        answers.update(dict.fromkeys(path, root))
    return answers


def layers(paths):
    for path in paths:
        ds = ogr.Open(str(path))
        if ds is None or ds.GetLayerCount() != 1:
            raise ValueError(f"Нет однослойного HydroBASINS: {path}")
        layer = ds.GetLayer()
        srs = layer.GetSpatialRef()
        if not srs or srs.GetAuthorityCode(None) != "4326":
            raise ValueError(f"Ожидается HydroBASINS в EPSG:4326: {path}")
        if any(layer.FindFieldIndex(key, 1) < 0 for key in ("HYBAS_ID", "NEXT_DOWN")):
            raise ValueError(f"Нет HYBAS_ID или NEXT_DOWN: {path}")
        yield layer


def select_members(seed, paths):
    prepared = seed.CreatePreparedGeometry()
    downstream, hits = {}, set()
    xmin, xmax, ymin, ymax = seed.GetEnvelope()
    for layer in layers(paths):
        for row in layer:
            ident, nxt = int(row["HYBAS_ID"]), int(row["NEXT_DOWN"])
            if ident in downstream:
                raise ValueError(f"Повтор HYBAS_ID: {ident}")
            downstream[ident] = nxt
            shape = row.GetGeometryRef()
            if shape is None or shape.IsEmpty():
                raise ValueError(f"Пустой полигон HydroBASINS: {ident}")
            x0,x1,y0,y1 = shape.GetEnvelope()
            if x1 <= xmin or x0 >= xmax or y1 <= ymin or y0 >= ymax:
                continue
            if prepared.Contains(shape) or (prepared.Intersects(shape) and any(
                    p.GetArea() > 0 for p in polygon_parts(seed.Intersection(shape)))):
                hits.add(ident)
    roots = terminals(downstream)
    missing = sorted(i for i in hits if roots[i] is None)
    if missing:
        raise ValueError(f"Не найден выход для {len(missing)} суббассейнов: {missing[:10]}")
    selected = {roots[i] for i in hits}
    if not selected:
        raise ValueError("Не найдено водосборов в выбранной зоне")
    members = {i: root for i, root in roots.items() if root in selected}
    return selected, members


def collect(seed, paths):
    selected, members = select_members(seed, paths)
    geometries = []
    for layer in layers(paths):
        for row in layer:
            if int(row["HYBAS_ID"]) in members:
                geometries.append(row.GetGeometryRef().Clone())
    return union(geometries), selected, members


def atomic_json(path, data):
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    tmp.replace(path)


def mask_geometry(path, geom):
    atomic_json(path, {"type": "FeatureCollection", "features": [
        {"type": "Feature", "properties": {}, "geometry": json.loads(geom.ExportToJson())}]})


def run(*args, **kwargs):
    subprocess.run([str(x) for x in args], check=True, **kwargs)


def download(url, dest, resume=False):
    if dest.is_file() and dest.stat().st_size:
        return
    part = dest.with_name(dest.name + ".part")
    command = ["curl", "--fail", "--location", "--silent", "--show-error",
               "--connect-timeout", "20", "--output", str(part)]
    if resume:
        # A fresh curl reads the current .part size every time. Do not have curl
        # retry from the old offset internally after a partial transfer.
        command += ["--continue-at", "-", "--speed-limit", "1024", "--speed-time", "120"]
    else:
        command += ["--retry", "4"]

    def size():
        return part.stat().st_size if part.is_file() else 0

    failures = 0
    while True:
        before = size()
        transfer = [*command, "--write-out", "%{http_code}", url]
        with subprocess.Popen(transfer, stdout=subprocess.PIPE, text=True) as proc:
            while True:
                try:
                    status = proc.wait(timeout=30)
                    break
                except subprocess.TimeoutExpired:
                    say(f"Загружено: {size() / VOLUME:.2f} ГиБ")
            http = proc.stdout.read().strip()
        if status == 0:
            break
        transient = (status in {5, 6, 7, 16, 18, 28, 35, 52, 55, 56, 92}
                     or (status == 22 and http in {"408", "429", "500", "502", "503", "504"}))
        if not resume or not transient:
            raise subprocess.CalledProcessError(status, transfer)
        after = size()
        failures = 0 if after - before >= 16 * 1024**2 else failures + 1
        if failures >= 8:
            raise RuntimeError(f"Восемь попыток без заметного прогресса; сохранено {after / VOLUME:.2f} ГиБ: {part}")
        delay = min(120, 10 * 2**max(0, failures - 1))
        say(f"Передача прервалась (curl {status}); сохранено {after / VOLUME:.2f} ГиБ. "
            f"Продолжу через {delay} с.")
        time.sleep(delay)

    if not size():
        raise ValueError(f"Пустая загрузка: {url}")
    part.replace(dest)

def verify(planet, checksum):
    expected = checksum.read_text().split()[0].lower()
    if not re.fullmatch(r"[a-f0-9]{32}", expected):
        raise ValueError("Не удалось прочитать официальный MD5")
    stamp = planet.stat()
    receipt = {"size": stamp.st_size, "mtime_ns": stamp.st_mtime_ns, "md5": expected}
    marker = planet.with_suffix(".verified.json")
    if marker.is_file() and json.loads(marker.read_text()) == receipt:
        return expected
    say("Сверяю MD5 полного снимка…")
    with planet.open("rb") as stream:
        actual = hashlib.file_digest(stream, "md5").hexdigest()
    if actual != expected:
        raise ValueError(f"MD5 не совпала. Не использую снимок {planet}")
    atomic_json(marker, receipt)
    return expected


def osm_step(output, args):
    if output.is_file() and output.stat().st_size:
        return
    partial = output.with_name(output.stem + ".part.pbf")
    run("osmium", *args, "-o", partial, "--overwrite")
    partial.replace(output)


def latest_snapshot():
    listing = subprocess.check_output(
        ["curl", "-fsSL", "--retry", "3", "--max-time", "90", PLANET + "/"], text=True)
    dates = set(re.findall(r'href="planet-([0-9]{6})\.osm\.pbf"', listing))
    checks = set(re.findall(r'href="planet-([0-9]{6})\.osm\.pbf\.md5"', listing))
    if not dates.intersection(checks):
        raise ValueError("В каталоге OSM нет пары снимок + MD5. Укажите --snapshot ГГММДД")
    return max(dates & checks)


def prepare_world(result, snapshot):
    planet = result / f"planet-{snapshot}.osm.pbf"
    part = planet.with_name(planet.name + ".part")
    partial_bytes = part.stat().st_size if part.is_file() else 0
    if not planet.is_file() and shutil.disk_usage(result).free + partial_bytes < 180*VOLUME:
        raise ValueError("Для первого запуска нужно минимум 180 ГиБ свободного места")
    say("Скачиваю и проверяю снимок OSM Planet")
    expected = planet.with_suffix(".pbf.md5")
    download(f"{PLANET}/{expected.name}", expected)
    download(f"{PLANET}/{planet.name}", planet, resume=True)
    digest = verify(planet, expected)
    stamp = subprocess.run(["osmium", "fileinfo", "-g",
                            "header.option.osmosis_replication_timestamp", str(planet)],
                           capture_output=True, text=True, check=False).stdout.strip()

    say("Готовлю мировой PBF водотоков")
    world = result / "world-waterways.osm.pbf"
    # Run the first filter globally; subsequent clipping reads only water
    # ways and their original nodes rather than all objects in Planet.

    manifest = result / "world-source.json"
    previous = json.loads(manifest.read_text()) if manifest.is_file() else {}
    if previous and (previous.get("md5") != digest or previous.get("filter") != WATERWAY):
        raise ValueError("Изменились источник или фильтр. Нужен отдельный каталог сборки")
    osm_step(world, ["tags-filter", planet, WATERWAY])
    info = world.stat()
    if not info.st_size:
        raise ValueError("Пустой мировой PBF водотоков")
    record = {"file": world.name, "size": info.st_size, "mtime_ns": info.st_mtime_ns,
              "planet": planet.name, "md5": digest, "filter": WATERWAY,
              "osm_timestamp": stamp or None}
    if previous != record:
        run("osmium", "check-refs", world)
        atomic_json(manifest, record)
    say(f"Мировые водотоки: {world} ({info.st_size / VOLUME:.2f} ГиБ)")
    return world, planet, digest, stamp


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot", default="261207", help="ГГММДД или latest для последнего полного снимка")
    parser.add_argument("--work", type=Path, default=REPO.parent / "work")
    parser.add_argument("--admin", type=Path, help="Локальный Natural Earth ADM1 v5.1.2")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--world-only", action="store_true", help="Только Planet и мировой PBF водотоков")
    mode.add_argument("--scope-only", action="store_true", help="Только граница и список полных водосборов")
    args = parser.parse_args()
    if args.snapshot == "latest":
        args.snapshot = latest_snapshot()
        say(f"Выбран снимок Planet {args.snapshot}")
    if not re.fullmatch(r"[0-9]{6}", args.snapshot):
        parser.error("--snapshot: шесть цифр")
    work = args.work.resolve()
    if work.is_relative_to(Path("/mnt/nod")) and not os.path.ismount("/mnt/nod"):
        parser.error("NOD не смонтирован")
    commands = ["curl"]
    if not args.scope_only:
        commands.append("osmium")
        if not args.world_only:
            commands.append("ogr2ogr")
    for command in commands:
        if not shutil.which(command):
            parser.error(f"Нет команды {command}")
    hydro = [work / f"data/static/hydrobasins-{region}-lev08-valid.gpkg" for region in ("eu", "si", "as", "ar")]
    if not args.world_only and not all(path.is_file() for path in hydro):
        parser.error("Нужны четыре локальных HydroBASINS L08: eu, si, as, ar (файлы *-lev08-valid.gpkg)")
    result = work / "planet-west" / args.snapshot
    result.mkdir(parents=True, exist_ok=True)
    say(f"Каталог: {result}")
    gdal.UseExceptions()
    ogr.UseExceptions()
    with (work / "planet-west" / "prepare.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if args.world_only:
            prepare_world(result, args.snapshot)
            return
        manifest = result / "coverage.json"
        mask = result / "extraction-mask.geojson"
        if not (manifest.is_file() and mask.is_file() and (result / "catchments.geojson").is_file()):
            say("[1/4] Определяю полные водосборы по HydroBASINS L08")
            admin = args.admin or work / "planet-west" / "natural-earth-admin1-v5.1.2.geojson"
            if not args.admin:
                download(NE, admin)
                with admin.open("rb") as stream:
                    if hashlib.file_digest(stream, "sha256").hexdigest() != NE_SHA256:
                        raise ValueError(f"Контрольная сумма Natural Earth не совпадает: {admin}")
            seed, regions = scope(admin)
            geometry, outlets, members = collect(seed, hydro)
            if 2080068680 not in outlets:
                raise ValueError("Контроль охвата: основной водосбор Волги не найден")
            mask_geometry(result / "catchments.geojson", geometry)
            # Tiny halo for boundary vertices; complete_ways preserves their refs.
            mask_geometry(mask, geometry.Buffer(.01, 4))
            atomic_json(manifest, {"regions": regions, "meridian": MERIDIAN,
                                   "outlets": sorted(outlets), "subbasins": members,
                                   "bounds": geometry.GetEnvelope()})
            say(f"Терминальных водосборов: {len(outlets)}; суббассейнов: {len(members)}")
        if args.scope_only:
            return

        world, planet, digest, stamp = prepare_world(result, args.snapshot)
        output = result / "waterways.gpkg"
        metadata = result / "source.json"
        if output.is_file() and metadata.is_file() and output.stat().st_size:
            prior = json.loads(metadata.read_text())
            if prior.get("md5") != digest:
                raise ValueError("Региональный выпуск относится к другому снимку")
            say(f"Подготовка уже завершена: {output}")
            return
        say("[3/4] Вырезаю область полных водосборов")
        subset = result / "basin-waterways.osm.pbf"
        osm_step(subset, ["extract", "-p", mask, "-s", "complete_ways", world])
        run("osmium", "check-refs", subset)
        say("[4/4] Подготавливаю GeoPackage для расчёта")
        if not output.is_file():
            run(sys.executable, "-u", REPO / "extract_waterways.py", subset, output)
        atomic_json(metadata, {"file": planet.name, "planet_url": f"{PLANET}/{planet.name}",
                               "md5": digest, "osm_timestamp": stamp or None,
                               "coverage": "coverage.json", "world": world.name, "waterways": output.name,
                               "ranked": False, "published": False})
        say(f"ГОТОВО: {output} (ранжирование и карта не запускались)")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        sys.exit(f"Подготовка не завершена: {error}")
