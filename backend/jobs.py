"""Offline compilation jobs for the River Range manager.

This module produces candidates only. The manager owns scheduling and locks;
nothing here edits the active web map or publishes files.
"""
from __future__ import annotations

from contextlib import closing, suppress
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import tempfile

if __package__:
    from .osm_snapshot import read_pbf_snapshot
else:
    from osm_snapshot import read_pbf_snapshot


SHARED = Path("/mnt/nod/geofabrik")
GARMIN_RUSSIA = Path("/mnt/nod/garmin_dev/input/russia-latest.osm.pbf")


def shared_russia(source, backend):
    if source != GARMIN_RUSSIA or not (SHARED / "enabled").is_file():
        return source
    pin = backend / "sources" / source.name
    result = subprocess.check_output(
        ["/usr/bin/python3", SHARED / "git/sources.py", "get",
         "https://download.geofabrik.de/russia-latest.osm.pbf",
         "--seed", source, "--pin", pin], text=True)
    info = json.loads(result)
    print(f"Geofabrik {info['timestamp']} {info['action']}", flush=True)
    return pin


REGIONS = ("eu", "si", "as", "ar")
RANKED = Path("01-ranked/01-ranked.gpkg")
RESULT_MARKER = "river-candidate.json"
PNG = b"\x89PNG\r\n\x1a\n"


def _file(path: Path) -> bool:
    return path.is_file() and path.stat().st_size > 0


def _json(path: Path) -> dict:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"В JSON ожидается объект: {path}")
    return data


def _write_json(path: Path, data: dict) -> None:
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, encoding="utf-8",
                                     prefix=f".{path.name}.", delete=False) as out:
        temp = Path(out.name)
        try:
            json.dump(data, out, ensure_ascii=False, indent=2)
            out.write("\n")
            out.flush()
            os.fsync(out.fileno())
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)


def _identity(path: Path, *, source: bool = False) -> dict:
    s = path.stat()
    fields = {"dev": s.st_dev, "ino": s.st_ino, "size": s.st_size, "mtime_ns": s.st_mtime_ns}
    if source:
        fields["ctime_ns"] = s.st_ctime_ns
    return fields


def _extract_input(repo: Path, pbf: Path) -> dict:
    source = pbf.resolve(strict=True)
    if not _file(source):
        raise ValueError(f"Пустой OSM PBF: {pbf}")
    return {"schema": 1, "source": str(source), "stat": _identity(source, source=True),
            "extractor": sha256((repo / "extract_waterways.py").read_bytes()).hexdigest()}


def _cache_record(backend: Path, identity: dict) -> Path:
    key = sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
    return backend / "cache" / "waterways" / f"{key}.json"


def _valid_raw(path: Path) -> bool:
    if not _file(path):
        return False
    try:
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            fields = {r[1] for r in db.execute("PRAGMA table_info(waterways)")}
            layer = db.execute(
                "SELECT srs_id, geometry_type_name FROM gpkg_geometry_columns WHERE table_name='waterways'"
            ).fetchone()
            return ({"osm_id", "waterway"} <= fields and bool(fields & {"intermittent", "other_tags"})
                    and layer is not None and layer[0] == 4326 and "LINESTRING" in layer[1].upper()
                    and db.execute("SELECT 1 FROM waterways LIMIT 1").fetchone() is not None)
    except (OSError, sqlite3.Error):
        return False


def _cached_raw(backend: Path, identity: dict) -> Path | None:
    try:
        record = _json(_cache_record(backend, identity))
        if record.get("input") != identity:
            return None
        raw = Path(record["raw"]).resolve(strict=True)
        if (not raw.is_relative_to((backend / "runs").resolve())
                or record.get("raw_stat") != _identity(raw) or not _valid_raw(raw)):
            return None
        return raw
    except (OSError, ValueError, TypeError, KeyError):
        return None


def _command(python: Path, script: Path, *args: object, cwd: Path) -> None:
    if not _file(script):
        raise ValueError(f"Не найден скрипт расчёта: {script}")
    # Keep the venv interpreter path as configured. Resolving its symlink
    # would silently switch to the system Python without the venv packages.
    subprocess.run([str(x) for x in (python, "-u", script, *args)], cwd=cwd, check=True)


def _hydro_paths(work: Path) -> list[Path]:
    paths = [work / "data" / "static" / f"hydrobasins-{region}-lev08-valid.gpkg" for region in REGIONS]
    missing = [str(path) for path in paths if not _file(path)]
    if missing:
        raise ValueError("Нужны все четыре проверенных слоя HydroBASINS L08 (EU, SI, AS, AR). "
                         "Отсутствуют или пусты: " + "; ".join(missing))
    return paths


def _rank(repo: Path, python: Path, root: Path, raw: Path, output: Path,
          basins: list[Path]) -> tuple[Path, dict]:
    opts = []
    for basin in basins:
        opts.extend(["--basins", basin])
    _command(python, repo / "water_print_pipeline.py", raw, "--layer", "waterways",
             "--runtime-dir", root / "work" / "runtime", "--offline", "--rank-only",
             "--output", output, *opts, cwd=root)
    result = output / RANKED
    if not _file(result):
        raise ValueError(f"Расчёт не оставил итогового GeoPackage: {result}")
    summary = output / "rank-pass-summary.json"
    data = _json(summary)
    ranks = data.get("ranking")
    if data.get("status") != "RANKED_REQUIRES_MAP_REVIEW" or not isinstance(ranks, dict):
        raise ValueError(f"Ранговый проход не подтверждён: {summary}")
    counts = {"river_segments": ranks.get("natural_segments"), "rank_one_streams": ranks.get("fixed_rank_streams")}
    if any(type(n) is not int or n < 0 for n in counts.values()):
        raise ValueError(f"Не найдены счётчики рек и ручьёв: {summary}")
    return result, counts


def _need_extraction_space(folder: Path, pbf_bytes: int) -> None:
    available = shutil.disk_usage(folder).free
    required = 3 * pbf_bytes + 20 * (1 << 30)
    if available < required:
        raise ValueError(f"Недостаточно места для извлечения: есть {available / (1<<30):.1f} ГиБ, "
                         f"нужно {required / (1<<30):.1f} ГиБ (3 размера PBF + 20 ГиБ).")


def _rivers(repo: Path, cfg: dict, root: Path, python: Path, backend: Path, folder: Path,
            force: bool) -> dict:
    # Missing static data must fail before expensive extraction begins.
    hydro = _hydro_paths(root / "work")
    pbf = shared_russia(Path(cfg["pbf"]), backend)
    def identify():
        item = _extract_input(repo, pbf)
        if pbf != Path(cfg["pbf"]):
            # Adding/removing another hard link changes ctime without changing PBF.
            item["stat"].pop("ctime_ns", None)
        return item

    identity = identify()
    osm_snapshot = read_pbf_snapshot(Path(identity["source"]))
    if identity != identify():
        raise ValueError("OSM PBF изменился при чтении метаданных снимка.")
    raw = None if force else _cached_raw(backend, identity)
    reused = raw is not None
    if reused:
        print(f"[1/5] Использую проверенное извлечение из того же OSM PBF: {raw}", flush=True)
    else:
        _need_extraction_space(folder, identity["stat"]["size"])
        raw = folder / "waterways.gpkg"
        print(f"[1/5] Извлекаю водотоки из {identity['source']}", flush=True)
        _command(python, repo / "extract_waterways.py", identity["source"], raw, cwd=root)
        if identity != identify():
            raise ValueError("OSM PBF или скрипт извлечения изменились. Кэш не обновлён.")
        if not _valid_raw(raw):
            raise ValueError(f"Извлечение не оставило пригодный waterways (EPSG:4326, сезонность): {raw}")
        record = _cache_record(backend, identity)
        record.parent.mkdir(parents=True, exist_ok=True)
        _write_json(record, {"input": identity, "raw": str(raw), "raw_stat": _identity(raw)})

    print("[2/5] Считаю ранги в HydroBASINS L08", flush=True)
    fine, fine_counts = _rank(repo, python, root, raw, folder / "fine", hydro)

    print("[3/5] Объединяю L08 по конечному выходу и заново считаю крупные водосборы", flush=True)
    catchments = folder / "large-basins.gpkg"
    _command(python, repo / "tools" / "large_basins.py", catchments, *hydro, cwd=root)
    if not _file(catchments):
        raise ValueError(f"Не сформирован крупный водосбор: {catchments}")
    coarse, coarse_counts = _rank(repo, python, root, raw, folder / "coarse", [catchments])

    print("[4/5] Отбираю контрольные точки по новому L08, со свежими FID", flush=True)
    sample = folder / "rank-drops.geojson"
    _command(python, repo / "tools" / "russia_rank_review.py", fine, sample, cwd=root)
    audit = _json(sample)
    points = audit.get("features")
    if audit.get("type") != "FeatureCollection" or not isinstance(points, list) or len(points) > 10:
        raise ValueError(f"Ожидался отчёт GeoJSON с 0–10 точками: {sample}")

    print("[5/5] Сопоставляю новый L08 и крупный расчёт", flush=True)
    compare = folder / "compare.geojson"
    if points:
        _command(python, repo / "tools" / "russia_coarse_review.py", "--sample", sample,
                 "compare", fine, coarse, compare, cwd=root)
        comparison = _json(compare)
        if (comparison.get("type") != "FeatureCollection" or not isinstance(comparison.get("features"), list)
                or len(comparison["features"]) != len(points)):
            raise ValueError(f"Результат сверки не соответствует выборке: {compare}")
        qa = "compared"
    else:
        # The comparison tool intentionally rejects an empty selection. A
        # valid empty audit isn't an execution failure or proof of no issues.
        comparison = {"type": "FeatureCollection", "features": [], "summary": {},
                      "qa": "no_candidates", "note": "В этой ограниченной проверке нет контрольных точек."}
        _write_json(compare, comparison)
        qa = "no_candidates"
        print("Нет контрольных точек по критериям отбора; это не подтверждает отсутствие сбросов.", flush=True)

    result = {"status": "prepared", "job": "rivers", "raw": str(raw), "raw_reused": reused,
              "pbf_input": identity, "fine": str(fine), "coarse": str(coarse), "large_basins": str(catchments),
              "rank_drops": str(sample), "comparison": str(compare), "qa": qa, "qa_count": len(points),
              "counts": {"fine": fine_counts, "coarse": coarse_counts},
              "audit_stats": audit.get("stats", {}), "comparison_summary": comparison.get("summary", {}),
              "osm_snapshot": osm_snapshot, "published": False}
    _write_json(folder / RESULT_MARKER, result)
    print(f"Кандидат рек: {coarse}. Проверка: {compare}. Не опубликован.", flush=True)
    return result


def _sample_png(level: Path, z: int) -> bool:
    for column in level.iterdir():
        if not column.name.isascii() or not column.name.isdecimal() or int(column.name) >= 1 << z or not column.is_dir():
            continue
        for tile in column.glob("*.png"):
            if not tile.stem.isascii() or not tile.stem.isdecimal() or int(tile.stem) >= 1 << z or not tile.is_file():
                continue
            with tile.open("rb") as handle:
                if handle.read(len(PNG)) == PNG:
                    return True
    return False


def _relief_candidate(manifest: Path, payload_parent: Path, staged: Path | None) -> dict | None:
    try:
        data = _json(manifest)
        release = data.get("release")
        zmin, zmax, counts = data.get("minzoom"), data.get("maxzoom"), data.get("tiles")
        if (not isinstance(release, str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", release)
                or data.get("format") != "png" or type(zmin) is not int or type(zmax) is not int
                or not 8 <= zmin <= zmax <= 10 or not isinstance(counts, dict)):
            return None
        layers = payload_parent / release
        if not _file(layers / "credit.txt"):
            return None
        for z in range(zmin, zmax + 1):
            count = counts.get(str(z))
            if type(count) is not int or count < 1 or not _sample_png(layers / str(z), z):
                return None
        return {"job": "relief", "status": "ready" if staged else "already_published",
                "release": release, "relief_manifest": str(manifest), "relief_staged": str(staged) if staged else None,
                "tiles": counts, "published": staged is None, "reused": True}
    except (OSError, ValueError):
        return None


def ready_relief(root: Path, backend: Path) -> dict | None:
    work = root / "work"
    staged = [*work.glob("relief-russia.*/result"), *(backend / "runs").glob("relief-*/result")]
    public = work / "map-http"
    candidates = [_relief_candidate(public / "relief-tiles.json", public / "relief-tiles", None)]
    candidates.extend(_relief_candidate(path / "relief-tiles.json", path, path) for path in staged)
    ready = [entry for entry in candidates if entry]
    if not ready:
        return None
    return max(ready, key=lambda x: (Path(x["relief_manifest"]).stat().st_mtime_ns, x["published"]))


def _previous_river_raw(backend: Path) -> Path | None:
    base = (backend / "runs").resolve()
    records = sorted(base.glob(f"rivers-*/{RESULT_MARKER}"), reverse=True)
    for record in records:
        try:
            info = _json(record)
            if info.get("job") == "rivers" and info.get("status") == "prepared":
                raw = Path(info["raw"]).resolve(strict=True)
                if raw.is_relative_to(base) and _valid_raw(raw):
                    return raw
        except (OSError, ValueError, TypeError, KeyError):
            continue
    return None


def _relief(repo: Path, cfg: dict, root: Path, python: Path, backend: Path, folder: Path,
            force: bool) -> dict:
    if not force and (outcome := ready_relief(root, backend)):
        print(f"Рельеф уже готов: {outcome['relief_manifest']}. Новый DEM-прогон не нужен.", flush=True)
        return outcome
    dem = Path(cfg["dem"])
    if not dem.is_dir():
        raise ValueError(f"Не найден каталог HGT: {dem}")
    configured = cfg.get("relief_waterways")
    if configured:
        raw = Path(configured).resolve(strict=True)
        if not _valid_raw(raw):
            raise ValueError(f"Указанный relief_waterways не содержит исходного слоя waterways в EPSG:4326: {raw}")
    else:
        raw = None
        with suppress(OSError):
            raw = _cached_raw(backend, _extract_input(repo, Path(cfg["pbf"])))
        raw = raw or _previous_river_raw(backend)
        if raw is None:
            raise ValueError("Для рельефа нужен готовый исходный waterways.gpkg. Сначала подготовьте реки "
                             "или укажите проверенный GeoPackage в relief_waterways; рельеф сам OSM не извлекает.")
    print(f"Создаю статический рельеф из локальных HGT {dem}, покрытие: {raw}", flush=True)
    stage = folder / "result"
    release = "russia-relief-" + folder.name.removeprefix("relief-").lower().replace("_", "-")
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", release):
        raise ValueError(f"Недопустимый идентификатор выпуска рельефа: {release}")
    _command(python, repo / "web" / "build_relief_tiles.py", "build", "--dem-dir", dem,
             "--waterways", raw, "--output", stage, "--release", release, cwd=root)
    result = _relief_candidate(stage / "relief-tiles.json", stage, stage)
    if result is None or result["release"] != release:
        raise ValueError(f"Растровый выпуск не прошёл проверку: {stage}")
    result.update({"status": "prepared", "raw": str(raw), "dem": str(dem), "reused": False})
    print(f"Кандидат рельефа: {stage}. Не опубликован.", flush=True)
    return result


def run(repo: Path, cfg: dict, job: str, run: Path, *, force: bool = False) -> dict:
    """Return a JSON-serializable outcome for one candidate build."""
    if job not in {"rivers", "relief"}:
        raise ValueError(f"Неизвестный тип прогона: {job}")
    root = Path(cfg["root"]).resolve(strict=True)
    folder = Path(run).resolve(strict=True)
    if not folder.is_dir() or any(folder.iterdir()):
        raise ValueError(f"Нужен новый пустой каталог прогона: {folder}")
    python = Path(cfg["python"]).absolute()
    if not python.is_file() or not os.access(python, os.X_OK):
        raise ValueError(f"Нет настроенного Python с GDAL: {python}")
    backend = root / "work" / "backend"
    return (_rivers if job == "rivers" else _relief)(Path(repo).resolve(), cfg, root, python, backend, folder, force)
