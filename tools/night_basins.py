"""Independent terminal catchments from a local Planet. Never switch work/current."""
import argparse
from collections import defaultdict
from contextlib import closing, contextmanager
import errno
import fcntl
import os
import resource
import hashlib
import json
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import traceback

from osgeo import ogr, gdal
import prepare_planet as planet
import volga_channels
import basin_catalog
from export_all import combine, verify_export

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from backend.manager import Manager, Deferred
from backend.osm_snapshot import snapshot

VOLGA = 2080068680
WORK = ROOT.parent / "work"
say, save, run = planet.say, planet.atomic_json, planet.run


def read(path):
    return json.loads(path.read_text())


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


@contextmanager
def guard(manager):
    # Release Garmin's lease between basins, including during retries.
    while True:
        try:
            with manager.guard():
                yield
            return
        except Deferred as exc:
            say(f"Отложено на 5 минут: {exc}")
            time.sleep(300)


def masks(admin, hydro, target):
    if (target / "plan.json").exists():
        return read(target / "plan.json")
    country, regions = planet.scope(admin, nationwide=True)
    if "RU-CHU" not in regions:
        raise ValueError("Нет Чукотки в восточной части охвата")
    outlets, members = planet.select_members(country, hydro)
    if VOLGA not in outlets:
        raise ValueError("Не найден водосбор Волги")
    grouped = defaultdict(list)
    for layer in planet.layers(hydro):
        for row in layer:
            ident = int(row["HYBAS_ID"])
            if ident in members:
                grouped[members[ident]].append(row.GetGeometryRef().Clone())
    target.mkdir(exist_ok=True)
    sizes = {k: len(v) for k, v in grouped.items()}
    for key, shapes in grouped.items():
        path = target / f"{key}.geojson"
        if not path.exists():
            planet.mask_geometry(path, planet.union(shapes))
        shapes.clear()
    plan = dict(regions=regions, ids=[VOLGA] + sorted(outlets - {VOLGA},
                key=lambda k: (-sizes[k], k)), subbasins=members)
    save(target / "plan.json", plan)
    return plan


def extract(world, dest):
    if dest.exists():
        with closing(sqlite3.connect(dest.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            if not db.execute("SELECT 1 FROM rtree_waterways_geom LIMIT 1").fetchone():
                raise ValueError("Нет индекса водотоков")
        return
    say("Строю единый пространственный индекс водотоков без расчёта рангов")
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        out = Path(tmp) / "waterways.gpkg"
        run("ogr2ogr", "--config", "CPL_TMPDIR", tmp, "-f", "GPKG", "-nln", "waterways",
            "-select", "osm_id,name,waterway,other_tags",
            "-where", "waterway IN ('river','stream','ditch','drain','canal')",
            "-wrapdateline", "-t_srs", "EPSG:4326", "-explodecollections", "-nlt", "GEOMETRY",
            "-lco", "SPATIAL_INDEX=YES", out, world, "lines")
        with closing(sqlite3.connect(out)) as db:
            if not db.execute("SELECT 1 FROM rtree_waterways_geom LIMIT 1").fetchone():
                raise ValueError("Пустой индекс водотоков")
        out.rename(dest)


def lines(shape):
    if shape is None or shape.IsEmpty():
        return
    kind = ogr.GT_Flatten(shape.GetGeometryType())
    if kind == ogr.wkbLineString:
        if shape.Length() > 0:
            yield shape
    elif kind in (ogr.wkbGeometryCollection, ogr.wkbMultiLineString):
        for i in range(shape.GetGeometryCount()):
            yield from lines(shape.GetGeometryRef(i))


def clip(source, mask, target):
    shape = ogr.CreateGeometryFromJson(json.dumps(read(mask)["features"][0]["geometry"]))
    prepared = shape.CreatePreparedGeometry()
    db = ogr.Open(str(source))
    layer = db.GetLayerByName("waterways")
    xmin, xmax, ymin, ymax = shape.GetEnvelope()
    layer.SetSpatialFilterRect(xmin, ymin, xmax, ymax)
    out = ogr.GetDriverByName("GPKG").CreateDataSource(str(target))
    dst = out.CreateLayer("waterways", layer.GetSpatialRef(), ogr.wkbLineString,
                          options=["SPATIAL_INDEX=NO"])
    for field in layer.schema:
        dst.CreateField(field)
    dst.StartTransaction()
    counts = defaultdict(int)
    boundary = None
    for row in layer:
        # Some GDAL versions wrap after exploding and return a MultiLineString.
        # Test each side independently; its combined envelope spans the globe.
        for geom in lines(row.GetGeometryRef()):
            west, east, _, _ = geom.GetEnvelope()
            if east - west > 180:
                # Never draw an OSM edge across Eurasia through the wrong hemisphere.
                raise ValueError(f"Не разделён переход 180° у OSM {row['osm_id']}")
            if not prepared.Intersects(geom):
                continue
            if prepared.Contains(geom):
                result = geom
            else:
                counts["boundary_candidates"] += 1
                if boundary is None:
                    boundary = shape.Boundary()
                result = geom.Intersection(shape)
                if any(lines(result.Intersection(boundary))):
                    counts["on_divide"] += 1
                    result = result.Difference(boundary)
            for part in lines(result):
                feature = ogr.Feature(dst.GetLayerDefn())
                feature.SetFrom(row)
                feature.SetFID(-1)
                feature.SetGeometry(part)
                dst.CreateFeature(feature)
                counts[row["waterway"]] += 1
    dst.CommitTransaction()
    dst = out = None
    return dict(counts)


def calculate(key, source, mask, parent, python):
    parent.mkdir(exist_ok=True, parents=True)
    with tempfile.TemporaryDirectory(dir=parent) as tmp:
        stage = Path(tmp)
        raw = stage / "waterways.gpkg"
        counts = clip(source, mask, raw)
        entry = dict(id=str(key), counts=counts, empty=not (counts.get("river") or counts.get("stream")))
        if entry["empty"]:
            return entry
        with tempfile.TemporaryFile(dir=stage) as errors:
            try:
                run(python, ROOT / "src/pipeline/pipeline_worker.py", "--source", raw,
                    "--output", stage / "rank", "--layer", "waterways", "--rank-only", stderr=errors)
            except subprocess.CalledProcessError as exc:
                errors.seek(max(0, errors.tell() - 4096))
                exc.stderr = errors.read().decode(errors="replace")
                print(exc.stderr, file=sys.stderr)
                raise
        ranking = stage / "rank/01-ranked"
        entry["antimeridian_river_junctions"] = read(ranking / "split-summary.json").get("antimeridian_river_junctions", 0)
        ranked = ranking / "01-ranked.gpkg"
        output = stage / "output"
        volga_channels.run(ranked, output, volga=key == VOLGA)
        gpkg = output / "candidate.gpkg"
        import continuity
        precision = continuity.check_new_run(source.parent, output, key)
        if key == continuity.YEN:
            entry["yenisei"] = precision
            say(f"Контроль Енисея {entry['yenisei']}")
        lake = source.parent / f"lake-{key}.json"
        if lake.exists():
            import lake_transfer
            lakes = read(lake)
            report = read(output / "comparison.json")
            if isinstance(lakes, list):
                results = lake_transfer.batch(gpkg, lakes, report)
                save(output / "lake-transfer.json", results)
            else:
                results = [dict(lake_transfer.apply(gpkg, lakes, report), wikidata=lakes["rule"]["wikidata"])]
                save(output / "lake-transfer.json", results[0])
            entry["lakes"] = [{k:v for k,v in item.items() if k not in ("inlet_nodes", "starts")}
                              for item in results]
            if len(results) == 1:
                entry["lake"] = entry["lakes"][0]
            for item in entry["lakes"]:
                say(f"Озеро {item}")
        with closing(sqlite3.connect(gpkg)) as db:
            db.execute(f"ALTER TABLE osm_segments ADD COLUMN basin_id TEXT NOT NULL DEFAULT '{int(key)}'")
            db.commit()
            if db.execute("""SELECT 1 FROM osm_segments WHERE waterway IN ('river','stream')
                              AND coalesce(river_index,0)<1 LIMIT 1""").fetchone():
                raise ValueError("Пропущен ранг")
            name = db.execute("""SELECT name FROM osm_segments WHERE waterway='river'
                AND trim(name)<>'' GROUP BY name ORDER BY sum(length_m) DESC,name LIMIT 1""").fetchone()
            entry.update(rows=db.execute("SELECT count(*) FROM osm_segments").fetchone()[0],
                         name="Волга" if key == VOLGA else (name[0] if name else "Водосбор"))
        ds = ogr.Open(str(gpkg))
        w, e, s, n = ds.GetLayerByName("osm_segments").GetExtent()
        ds = None
        entry.update(bounds=[w if w < e else max(-180,w-.001), s if s < n else s-.001,
                             e if w < e else min(180,e+.001), n if s < n else n+.001], sha256=sha(gpkg), version=f"run-{time.time_ns()}")
        output.rename(parent / entry["version"])
        return entry


def valid(parent, entry):
    return entry["empty"] or ((parent / entry["version"] / "candidate.gpkg").is_file()
            and sha(parent / entry["version"] / "candidate.gpkg") == entry["sha256"])


def descriptor_usage():
    soft, _ = resource.getrlimit(resource.RLIMIT_NOFILE)
    # listdir temporarily opens the directory itself.
    count = len(os.listdir("/proc/self/fd")) - 1
    return count, None if soft == resource.RLIM_INFINITY else soft


def system_failure(exc):
    if isinstance(exc, MemoryError):
        return True
    if isinstance(exc, OSError) and exc.errno in {
        errno.EMFILE, errno.ENFILE, errno.ENOSPC, errno.ENOMEM, errno.EDQUOT,
        errno.EROFS, errno.EIO, errno.EAGAIN,
    }:
        return True
    if isinstance(exc, subprocess.CalledProcessError) and exc.returncode < 0:
        return True
    if (getattr(exc, "sqlite_errorcode", 0) & 255) in {
        sqlite3.SQLITE_FULL, sqlite3.SQLITE_IOERR, sqlite3.SQLITE_NOMEM,
    }:
        return True
    # GDAL sometimes exposes OS errors as plain RuntimeError.
    detail = (str(exc) + str(getattr(exc, "stderr", ""))).lower()
    return any(s in detail for s in (
        "too many open files", "no space left on device", "cannot allocate memory",
        "disk quota exceeded", "read-only file system", "too many files open in system",
        "database or disk is full", "memoryerror", "cannot open shared object file"))


def progress(base, phase, **fields):
    used, limit = descriptor_usage()
    low = limit is not None and limit - used < 16
    if low:
        fields["error"] = f"Осталось меньше 16 дескрипторов ({used}/{limit})"
    save(base / "progress.json", dict(**fields, phase="stopped" if low else phase, pid=os.getpid(),
         updated=time.time(), fd_used=used, fd_limit=limit))
    if low:
        raise OSError(errno.EMFILE, fields["error"])


def process(base, ids, manager, python, force=None):
    completed, failures, pending = [], [], []
    # Count the entire verified cache first, even if failures are interleaved.
    for i, key in enumerate(ids):
        parent = base / "basins" / str(key)
        done = parent / "done.json"
        if i % 50 == 0:
            progress(base, "checking", total=len(ids), checked=i, completed=len(completed))
        if key != force and done.exists() and not (parent / "failed.json").exists():
            entry = read(done)
            if entry.get("id") == str(key) and valid(parent, entry):
                completed.append(entry)
                continue
        pending.append(key)
    reused = len(completed)
    say(f"Проверено и сохранено: {reused}. К расчёту: {len(pending)}.")
    last = None

    def report(phase, **extra):
        progress(base, phase, total=len(ids), reused=reused, completed=len(completed),
                 empty=sum(e["empty"] for e in completed), failed=failures, last=last, **extra)

    for i, key in enumerate(pending, 1):
        parent = base / "basins" / str(key)
        done, failed = parent / "done.json", parent / "failed.json"
        say(f"[{i}/{len(pending)}] Водосбор {key}")
        report("waiting", current=key)
        parent.mkdir(exist_ok=True, parents=True)
        with guard(manager):
            report("ranking", current=key)
            save(failed, dict(status="in_progress"))
            try:
                entry = calculate(key, base / "waterways.gpkg",
                                  base / "masks" / f"{key}.geojson", parent, python)
                if not entry["empty"] and entry.get("id") != str(key):
                    raise ValueError("ID результата не совпадает с заданием")
                if key == VOLGA and entry["empty"]:
                    raise ValueError("Нет рек Волги")
                save(done, entry)
                failed.unlink()
                completed.append(entry)
            except Exception as exc:
                traceback.print_exc()
                failures.append(key)
                last = key
                save(failed, dict(status="failed", error=str(exc)))
                if system_failure(exc) or key == VOLGA:
                    report("stopped", error=str(exc)[:240])
                    raise
        last = key
        report("ranking")
    report("failed" if failures else "ranked")
    if failures:
        raise RuntimeError(f"Выпуск остановлен, повторите запуск. Ошибки: {failures}")
    # Reuse must not change basin or feature order in the assembled map.
    by_id = {e["id"]: e for e in completed if not e["empty"]}
    if len(completed) != len(ids) or len(by_id) != sum(not e["empty"] for e in completed):
        raise ValueError("Нарушена полнота списка расчётов")
    if pending and (base/"inputs.json").is_file():
        from boundary_trial import report as boundary_report
        live = WORK/"current/http"
        active = read(live/"current.json").get("release") if (live/"current.json").exists() else None
        previous = live/"downloads"/active/"all.gpkg" if active else None
        updates = {e["id"]:base/"basins"/e["id"]/e["version"]/"candidate.gpkg"
                   for e in by_id.values()}
        if previous and previous.is_file() and len(ids)<len(read(live/"current.json").get("basins",[])):
            updates.update({e["id"]:None for e in completed if e["empty"]})
        else:
            previous = None
        boundary_report(previous,base/"boundary-calculation.json",save,base.name,updates)
    return [by_id[str(k)] for k in ids if str(k) in by_id]


def stage(base, phase):
    state = read(base / "progress.json")
    state.update(phase=phase, updated=time.time())
    save(base / "progress.json", state)


def build_map(base, entries, stamp, work=WORK, *, origins=None, extra_meta=None, inherited=None, order_masks=None):
    def result_folder(entry):
        source_base = origins[entry["id"]] if origins is not None else base
        return source_base / "basins" / entry["id"] / entry["version"]
    inherited = inherited or {}
    for entry in entries:
        if str(entry["id"]) == "3080004740" and entry["id"] not in inherited:
            import continuity
            folder = result_folder(entry)
            _, control = continuity.scan(folder/"candidate.gpkg", continuity.YEN, read(folder/"comparison.json"))
            save(base/"yenisei-control.geojson",dict(type="FeatureCollection",features=control))
            check = control[0]["properties"] if len(control) == 1 else None
            if (not check or check["loss"] or check["rank_drop"] or
                    check["kind"] == "way_gap" or check["after"] < 10):
                raise ValueError("Енисей: проверьте стык OSM 76080932 перед сборкой карты")
    release = "ru-" + time.strftime("%Y%m%d-%H%M%S")
    if inherited or (extra_meta and extra_meta.get("production_update")):
        release += f"-{time.time_ns() % 1000000000:09d}"
    dest = base / release
    with tempfile.TemporaryDirectory(dir=base) as tmp:
        stage = Path(tmp)
        http = stage / "http"
        downloads = http / "downloads" / release
        downloads.mkdir(parents=True)
        from collections import Counter
        import final_rank
        raw = stage/"calculation"
        raw.mkdir()
        files, catalog = [], []
        counts = Counter()
        def tick(stage_name, count):
            state = read(base / "progress.json")
            state.update(map_stage=stage_name, map_done=count, map_total=len(entries), updated=time.time())
            save(base / "progress.json",state)
        tick("copying",0)
        for e in entries:
            source = inherited.get(e["id"]) or result_folder(e) / "candidate.gpkg"
            target = downloads / (e["id"] + ".gpkg")
            shutil.copyfile(source, target)
            if sha(target) != e["sha256"]:
                raise ValueError(f"Изменён файл {source}")
            files.append(target)
            if len(files)%20 == 0:
                tick("copying",len(files))
            catalog.append({key:e[key] for key in ("id","name","bounds","rows")})
        links = (extra_meta or {}).get("verified_transfers",[])
        reference = work/"data/basins/antimeridian-context.json"
        pairs = []
        if reference.is_file():
            from seam_ranks import evidence
            pairs,_ = evidence(http,read(reference),release)
            save(base/"verified-seams.json",pairs)
        rules = final_rank.floors(links,pairs)
        from boundary_trial import report as boundary_report
        boundary_report(None,base/"boundary-source.json",save,release,{f.stem:f for f in files})
        from print_growth import plan_growth
        tick("headwaters",0)
        growth,summary = plan_growth(files,rules)
        save(base/"growth.json",summary)
        say(f"Рост от истоков {summary['counts']}")
        tick("print",0)
        for i,(target,item) in enumerate(zip(files,catalog,strict=True),1):
            shutil.copyfile(target,raw/target.name)
            item["calculation_rows"] = item["rows"]
            item["rows"],stats = final_rank.export(target,rules.get(item["id"],{}),growth.get(item["id"]))
            counts.update(stats)
            item["print_sha256"] = sha(target)
            if i%50==0:
                say(f"Печатный GPKG {i}/{len(files)}")
                tick("print",i)
        if pairs:
            final_pairs,_ = evidence(http,read(reference),release)
            from seam_ranks import constraints
            constraints(final_pairs)
            save(base/"verified-seams.json",final_pairs)
        merged = stage / "combined.gpkg"
        tick("combining",0)
        combine(files, merged, lambda n: tick("combining",n))
        verify_export(merged,catalog)
        final_rank.check_links(merged,links)
        expected = final_rank.digest(files)
        if expected!=final_rank.digest([merged]):
            raise ValueError("Геометрия или ранги all.gpkg отличаются от файлов бассейнов")
        save(base/"print-check.json",dict(release=release,counts=dict(counts),sha256=expected,
                                          transfers=len(links),seams=len(pairs)))
        say(f"Печатный слой проверен: {dict(counts)}, переходов {len(links)}, стыков {len(pairs)}")
        boundary_report(merged,base/"boundary-release.json",save,release)
        tick("tiles",0)
        cache = work / "map-http/map-cache"
        if cache.is_dir():
            (stage / "map-cache").symlink_to(cache)
        live = work / "current/http"
        if (live / "qa-context.json").is_file():
            ctx = read(live / "qa-context.json")["release"]
            if not re.fullmatch("ctx-[a-z0-9]+", ctx):
                raise ValueError("Неизвестный контекст")
            for name in (ctx, "qa-context.json", "relief-tiles", "relief-tiles.json"):
                if (live / name).exists():
                    (http / name).symlink_to((live / name).resolve())
        save(base/"print-links.json",links)
        run(sys.executable, ROOT / "web/build.py", merged, "--layer", "osm_segments",
            "--root", http, "--release", release, "--maxzoom", 12, "--preclipped-basins",
            "--lazy-store", stage / "index", "--osm-snapshot-timestamp", stamp,
            *(["--print-links",base/"print-links.json"] if links else ()),
            *(["--seam-pairs",base/"verified-seams.json"] if pairs else ()))
        if final_rank.digest([stage/"index"/(release+".gpkg")],"main")!=expected:
            raise ValueError("Речные ранги или геометрия индекса не совпадают с all.gpkg")
        merged.rename(downloads / "all.gpkg")
        manifest = http / "river-tiles" / release / "manifest.json"
        meta = read(manifest)
        meta.update(basins=catalog, print_version=1,print_digest=expected,progressive_ranks=dict(counts), minzoom=2, hasContext=(http / "qa-context.json").is_file(),
                    hasRelief=(http / "relief-tiles.json").is_file())
        if (base / "inputs.json").is_file() and "sources" in read(base / "inputs.json"):
            meta["osm_provider"] = "Geofabrik"
        if extra_meta:
            meta.update(extra_meta)
        from publish_waterbodies import collect
        waterbodies = collect(base, entries, origins, inherited, live, meta.get("basin_sources", {}))
        if waterbodies:
            save(manifest.with_name("waterbodies.geojson"), dict(type="FeatureCollection", features=waterbodies))
            meta["waterbody_count"] = len(waterbodies)
        basin_catalog.publish(work, base, manifest, meta)
        from basin_order import publish as publish_order
        try:
            publish_order(http, meta, order_masks or base / "masks")
        except (OSError, ValueError, RuntimeError, KeyError, AttributeError, IndexError) as exc:
            say(f"Сортировка по охватам вместо контуров: {exc}")
        save(manifest, meta)
        save(http / "current.json", meta)
        stage.rename(dest)
    save(base / "candidate.json", dict(path=str(dest), release=release, basins=len(entries)))
    say(f"Кандидат для проверки: {dest}. Действующая карта не изменена.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot", default="261207")
    parser.add_argument("--basin", type=int, help="Пересчитать только указанный выход")
    parser.add_argument("--rank-only", action="store_true")
    args = parser.parse_args()
    if not re.fullmatch("[0-9]{6}", args.snapshot):
        parser.error("Нужна дата YYMMDD")
    gdal.UseExceptions()
    ogr.UseExceptions()
    folder = WORK / "planet-west" / args.snapshot
    pbf = folder / f"planet-{args.snapshot}.osm.pbf"
    if not pbf.is_file():
        parser.error(f"Нет локального снимка {pbf}")
    hydro = [WORK / f"data/static/hydrobasins-{region}-lev08-valid.gpkg"
             for region in ("eu","si","as","ar")]
    python = next((p for p in [*sorted((WORK / "runtime").glob("*/venv/bin/python")),
                  WORK / "quality-venv/bin/python", Path(sys.executable)]
                  if p.exists() and not subprocess.call([p, "-c", "from shapely import force_2d; import pyproj"],
                                                       stderr=subprocess.DEVNULL)), None)
    if not python:
        parser.error("Не найдено окружение с Shapely и pyproj")
    base = WORK / "national" / args.snapshot
    base.mkdir(parents=True, exist_ok=True)
    with (base / "night.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        progress(base, "preparing")
        cfg = ROOT.parent / "backend-config.json"
        if not cfg.is_file():
            cfg = base / "guard.json"
            save(cfg, dict(root=str(ROOT.parent), python=str(python)))
        manager = Manager(cfg)
        if manager.root != ROOT.parent:
            parser.error("Чужая конфигурация")
        with guard(manager), (folder.parent / "prepare.lock").open("a") as lease:
            fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
            admin = folder.parent / "natural-earth-admin1-v5.1.2.geojson"
            planet.download(planet.NE, admin)
            if sha(admin) != planet.NE_SHA256:
                raise ValueError("Ошибка SHA256 Natural Earth")
            inputs = {p.name:sha(p) for p in hydro}
            record = folder / "world-source.json"
            cached = folder / "world-waterways.osm.pbf"
            if cached.exists():
                prior = read(record) if record.exists() else {}
                stat = cached.stat()
                if (prior.get("planet"),prior.get("size"),prior.get("mtime_ns")) != (
                        pbf.name,stat.st_size,stat.st_mtime_ns):
                    raise ValueError(f"Проверьте происхождение мирового PBF: {cached}")
            world, _, md5, stamp = planet.prepare_world(folder, args.snapshot)
            inputs.update(planet_md5=md5, osm=snapshot(stamp), filter=planet.WATERWAY,
                          boundaries=planet.NE_SHA256)
            receipt = base / "inputs.json"
            if receipt.exists() and read(receipt) != inputs:
                raise ValueError("Исходники изменились. Используйте отдельную сборку")
            save(receipt, inputs)
            basin_catalog.use_masks(WORK, inputs, base / "masks")
            plan = masks(admin, hydro, base / "masks")
            ids = plan["ids"]
            if args.basin is not None and args.basin not in ids:
                parser.error("Нет указанного водосбора в плане")
            say(f"Выбрано водосборов: {len(ids)}")
            progress(base, "index", total=len(ids))
            extract(world, base / "waterways.gpkg")
        if args.basin is not None:
            process(base, [args.basin], manager, python, args.basin)
            say("Готов один водосбор. Повторите обычный запуск для сборки карты.")
            return
        entries = process(base, ids, manager, python)
        if not args.rank_only:
            stage(base, "map_wait")
            with guard(manager):
                stage(base, "map")
                build_map(base, entries, stamp)
                stage(base, "ready")


if __name__ == "__main__":
    main()
