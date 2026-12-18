"""Check coverage and build independent Geofabrik basins or an unpublished national map."""
import argparse
from datetime import datetime
import fcntl
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from urllib.request import Request, urlopen

from osgeo import ogr, gdal
import night_basins as night
import lake_transfer
import compose_geofabrik
import antimeridian

CACHE = Path("/mnt/nod/geofabrik")
INDEX = "https://download.geofabrik.de/index-v1.json"


def polygon(data):
    shape = ogr.CreateGeometryFromJson(json.dumps(data))
    if not shape.IsValid():
        shape = shape.MakeValid()
    if shape.IsEmpty() or not shape.GetArea():
        raise ValueError("Пустая маска")
    return shape


def regions(index):
    result = {}
    for feature in index["features"]:
        props = feature["properties"]
        name = props["id"]
        # Prefer single country extracts. Districts are redundant with Russia.
        if name != "russia" and (props.get("parent") not in ("europe", "asia")
                or name.endswith("-fed-district") or name in ("alps", "dach", "sea", "britain-and-ireland")):
            continue
        url = props.get("urls", {}).get("pbf")
        if url and feature.get("geometry"):
            shape = polygon(feature["geometry"])
            result[name] = (url, shape, shape.CreatePreparedGeometry())
    if "russia" not in result:
        raise ValueError("Нет России в индексе")
    return result


def cover(mask, catalog):
    rest = mask.Clone()
    selected = []
    for name in sorted(catalog, key=lambda x: (x != "russia", x)):
        _, boundary, prepared = catalog[name]
        if not prepared.Intersects(rest):
            continue
        if prepared.Contains(rest):
            selected.append(name)
            return selected, None
        if not rest.Intersection(boundary).GetArea():
            continue
        selected.append(name)
        rest = rest.Difference(boundary)
        if rest.IsEmpty() or not rest.GetArea():
            return selected, None
    return selected, rest


def size(url):
    try:
        with urlopen(Request(url, method="HEAD"), timeout=20) as response:
            value = int(response.headers.get("Content-Length", 0))
            return value if value > 0 else None
    except (OSError, ValueError):
        return None


def analyze(masks, ids, index, planet_size, probe=size, cache=None):
    signature = hashlib.sha256(json.dumps(index, sort_keys=True).encode()).hexdigest()
    prior = night.read(cache) if cache and cache.is_file() else {}
    saved = prior.get("rows", {}) if prior.get("index") == signature else {}
    catalog = None
    reused = 0
    basins, gaps, used = {}, [], set()
    for i, key in enumerate(ids, 1):
        path = masks / f"{key}.geojson"
        digest = night.sha(path)
        row = saved.get(str(key))
        if row and row["sha"] == digest:
            reused += 1
        else:
            if catalog is None:
                catalog = regions(index)
            data = night.read(path)["features"][0]["geometry"]
            selected, rest = cover(polygon(data), catalog)
            row = saved[str(key)] = dict(sha=digest, regions=selected,
                gap=None if rest is None else json.loads(rest.ExportToJson()))
        selected, rest = row["regions"], row["gap"]
        used.update(selected)
        basins[str(key)] = dict(regions=selected, complete=rest is None, mask_sha256=digest)
        if rest is not None:
            gaps.append(dict(type="Feature", properties=dict(basin=str(key)),
                             geometry=rest))
        if i % 100 == 0:
            night.say(f"Масок {i}/{len(ids)}")
    if cache and reused != len(ids):
        night.save(cache, dict(index=signature, rows=saved))
    urls = {f["properties"]["id"]:f["properties"].get("urls",{}).get("pbf") for f in index["features"]}
    files = {}
    for name in sorted(used):
        url = urls[name]
        files[name] = dict(url=url, bytes=probe(url))
    known = sum(f["bytes"] or 0 for f in files.values())
    unknown = [k for k, f in files.items() if not f["bytes"]]
    summary = dict(reused_masks=reused, basins=len(ids), gaps=len(gaps), regions=len(files), known_bytes=known,
                   unknown_sizes=unknown, planet_bytes=planet_size,
                   saving_bytes=planet_size-known if planet_size and not unknown and not gaps else None)
    return dict(summary=summary, files=files, basins=basins), dict(type="FeatureCollection", features=gaps)


def check_gaps(report, gaps, base):
    if not gaps["features"] or not (base / "waterways.gpkg").is_file():
        return
    receipt = night.read(base / "inputs.json")
    if receipt["filter"] != night.planet.WATERWAY:
        raise ValueError("Другой фильтр эталона Planet")
    db = ogr.Open(str(base / "waterways.gpkg"))
    layer = db.GetLayerByName("waterways")
    if layer is None or layer.GetFeatureCount() <= 0:
        raise ValueError("Нет водотоков эталона")
    for item in gaps["features"]:
        key = item["properties"]["basin"]
        shape = polygon(item["geometry"])
        layer.SetSpatialFilter(shape)
        hits = 0
        for row in layer:
            part = row.GetGeometryRef().Intersection(shape)
            if part is None:
                raise ValueError(f"Ошибка пересечения {key}")
            if any(night.lines(part)):
                hits += 1
        report["basins"][key]["gap_review"] = dict(planet=receipt["osm"], lines=hits)
        night.say(f"Пробел {key}: линий Planet {hits}. Проверка относится только к эталону.")


def acquire(report, keys, masks, tmp):
    if not (CACHE / "enabled").is_file():
        raise ValueError("Общий кэш отключён")
    wanted = set()
    for key in keys:
        row = report["basins"][str(key)]
        if ((not row["complete"] and row.get("gap_review", {}).get("lines") != 0)
                or not row["regions"] or row["mask_sha256"] != night.sha(masks / f"{key}.geojson")):
            raise ValueError(f"Маска {key} изменилась или покрыта не полностью")
        wanted.update(row["regions"])
    sources = {}
    for i, name in enumerate(sorted(wanted)):
        url = report["files"][name]["url"]
        pin = tmp / f"{i}.osm.pbf"
        night.say(f"Проверяю {name}")
        info = json.loads(subprocess.check_output(
            ["/usr/bin/python3", CACHE / "git/sources.py", "get", url, "--pin", pin], text=True))
        sources[name] = dict(url=url, timestamp=info["timestamp"], md5=info["md5"])
    times = {f["timestamp"] for f in sources.values()}
    if len(times) != 1:
        raise ValueError(f"Разные метки OSM, повторите после обновления Geofabrik: {sources}")
    return sources


def waterways(tmp, sources):
    parts = []
    for i in range(len(sources)):
        part = tmp / f"part-{i}.osm.pbf"
        night.run("osmium", "tags-filter", tmp / f"{i}.osm.pbf", night.planet.WATERWAY, "-o", part)
        parts.append(part)
    out = parts[0]
    if len(parts) > 1:
        out = tmp / "merged.osm.pbf"
        night.run("osmium", "merge", *parts, "-o", out)
    night.run("osmium", "check-refs", out)
    return out


def lake_plan(masks, ids, mode="batch"):
    rules = [r for r in night.read(lake_transfer.REFERENCE) if r["mode"] == mode]
    points = {}
    for rule in rules:
        if "anchor" in rule:
            point = ogr.Geometry(ogr.wkbPoint)
            point.AddPoint_2D(*rule["anchor"])
            points[rule["wikidata"]] = point
    matches = {q: [] for q in points}
    for key in ids:
        geom = night.read(masks / f"{key}.geojson")["features"][0]["geometry"]
        shape = ogr.CreateGeometryFromJson(json.dumps(geom))
        west, east, south, north = shape.GetEnvelope()
        for q, point in points.items():
            if west <= point.GetX() <= east and south <= point.GetY() <= north and shape.Contains(point):
                matches[q].append(key)
    resolved = {}
    for rule in rules:
        q = rule["wikidata"]
        hits = matches.get(q, [rule.get("basin")])
        if len(hits) != 1 or hits[0] not in ids:
            raise ValueError(f"{q}: проверьте маски бассейнов {hits}")
        rule["basin"] = resolved[q] = hits[0]
        if "requires" in rule and resolved.get(rule["requires"]) != hits[0]:
            raise ValueError("Цепочка озёр разорвана границей бассейна")
    if not rules:
        raise ValueError("Нет озёр для проверки")
    return rules


def production_rules(masks, ids, keys):
    rules = [r for r in night.read(lake_transfer.REFERENCE)
             if r["mode"] == "pilot" and r["basin"] in keys]
    # Resolve anchors against the full static catalog even for a single rebuild.
    if set(keys) - {r["basin"] for r in rules}:
        rules.extend(r for r in lake_plan(masks, ids) if r["basin"] in keys)
    return rules


def lake_summary(base, rules, stamp):
    checks = []
    for rule in rules:
        folder = base / "basins" / str(rule["basin"])
        result = dict(basin=rule["basin"], lake=rule["name"], outlet=rule["outlet"],
                      wikidata=rule["wikidata"], status="review", reason="Нет результата")
        if (folder / "failed.json").exists():
            result["reason"] = night.read(folder / "failed.json").get("error", "Не завершено")
        elif (folder / "done.json").exists():
            entry = night.read(folder / "done.json")
            for item in entry.get("lakes", []):
                if item["wikidata"] == rule["wikidata"]:
                    result = dict(item, basin=rule["basin"], version=entry["version"], sha256=entry["sha256"])
        checks.append(result)
        night.say(f"Контроль озера {result}")
    ok = all(r["status"] in ("applied", "connected") for r in checks)
    summary = dict(osm=night.snapshot(stamp), path=str(base), lakes=checks, status="passed" if ok else "review")
    night.save(base / "lake-results.json", summary)
    night.save(base.parent / ("survey-results.json" if rules[0]["mode"] == "survey" else "lake-results.json"), summary)
    return ok


def trial(root, masks, report, keys, *, build=False, batch=None, osm_not_before=None):
    # Independent work tree and no publication. Reuse the national job's lock policy.
    cfg = night.ROOT.parent / "backend-config.json"
    if not cfg.is_file():
        cfg = night.WORK / "national" / root.name / "guard.json"
    manager = night.Manager(cfg)
    python = next((p for p in [*sorted((night.WORK / "runtime").glob("*/venv/bin/python")),
                              night.WORK / "quality-venv/bin/python", Path(sys.executable)]
                   if p.exists() and not subprocess.call([p, "-c", "from shapely import force_2d; import pyproj"],
                                                        stderr=subprocess.DEVNULL)), None)
    if not python or manager.root != night.ROOT.parent:
        raise ValueError("Проверьте окружение River Range")
    with night.guard(manager), tempfile.TemporaryDirectory(dir=root) as folder:
        tmp = Path(folder)
        sources = acquire(report, keys, masks, tmp)
        stamp = next(iter(sources.values()))["timestamp"]
        if osm_not_before is not None and parse_osm_time(stamp) < osm_not_before:
            raise ValueError(f"Дамп OSM {stamp} старше требуемой даты {osm_not_before.isoformat()}")
        night.say(f"Данные OSM: {stamp}")
        plan = night.read(masks / "plan.json")
        rules = batch or production_rules(masks, plan["ids"], keys)
        static = night.basin_catalog.static_inputs(night.read(masks.parent / "inputs.json")) if not (
            masks.parent / "source.json").exists() else night.read(masks.parent / "source.json")["static"]
        code = [Path(__file__), Path(__file__).with_name("continuity.py"), Path(night.__file__), Path(lake_transfer.__file__),
                Path(night.volga_channels.__file__), Path(antimeridian.__file__),
                night.ROOT / "tools/pilot_volga_forks.py",
                night.ROOT / "tools/pilot_chapaevka_fork.py", *sorted((night.ROOT / "src/pipeline").glob("*.py"))]
        receipt = dict(**static, sources=sources, osm=night.snapshot(stamp),
                       lake_rules=rules, code={p.name:night.sha(p) for p in code},
                       plan_sha256=night.sha(masks / "plan.json"), masks={str(k):report["basins"][str(k)]["mask_sha256"] for k in keys},
                       filter=night.planet.WATERWAY)
        version = hashlib.sha256(json.dumps(receipt, sort_keys=True).encode()).hexdigest()[:20]
        base = root / version
        base.mkdir(exist_ok=True)
        night.save(base / "inputs.json", receipt)
        (base / "masks").mkdir(exist_ok=True)
        night.save(base / "masks/plan.json", dict(plan, ids=keys))
        for key in sorted({r["basin"] for r in rules}):
            target = base / f"lake-{key}.json"
            if target.exists():
                continue
            lakes = []
            country = tmp / f"{list(sources).index('russia')}.osm.pbf"
            for rule in (r for r in rules if r["basin"] == key):
                night.say(f"Проверяю полигон {rule['name']}")
                with tempfile.TemporaryDirectory(dir=tmp) as scratch:
                    try:
                        lakes.append(lake_transfer.extract(rule, country, Path(scratch), night.run))
                    except ValueError as exc:
                        if not batch:
                            raise
                        lakes.append(dict(rule=rule, error=str(exc)))
            night.save(target, lakes if batch or len(lakes)>1 else lakes[0])
        for k in keys:
            dest = base / "masks" / f"{k}.geojson"
            shutil.copyfile(masks / dest.name, dest)
            if night.sha(dest) != receipt["masks"][str(k)]:
                raise ValueError("Маска изменилась")
        gpkg = base / "waterways.gpkg"
        if not gpkg.exists():
            night.extract(waterways(tmp, sources), gpkg)
    night.say(f"Каталог Geofabrik: {base}")
    if batch:
        try:
            night.process(base, keys, manager, python)
        finally:
            ok = lake_summary(base, batch, stamp)
        if not ok:
            night.stage(base, "failed")
            raise ValueError(f"Есть озёра для проверки. См. {base}/lake-results.json")
        night.say(f"Результаты: {base}/lake-results.json")
        return
    entries = night.process(base, keys, manager, python)
    for rule in rules:
        result = next((item for e in entries if e["id"] == str(rule["basin"])
                       for item in e.get("lakes", [])
                       if item.get("wikidata") == rule["wikidata"]), None)
        night.say(f"Контроль озера {result}")
        if not result or result["status"] not in ("applied", "connected"):
            night.stage(base, "failed")
            raise ValueError(f"{rule['name']}: нужна ручная проверка, выпуск не собран. {base}")
    if build:
        if keys != plan["ids"]:
            raise ValueError("Нельзя собрать Россию по неполному плану")
        night.stage(base, "map_wait")
        with night.guard(manager):
            night.stage(base, "map")
            night.build_map(base, entries, stamp)
            night.stage(base, "ready")
        night.save(root / "candidate.json", night.read(base / "candidate.json"))
    night.say(f"Результаты: {base}/basins")
    return base


def compose(root, masks, keys, *, survey_preview=False, update_current=False, ranked_run=None, seam_check=None, boundary_files=None, verified_transfers=None):
    plan = night.read(masks / "plan.json")
    rules = () if survey_preview else production_rules(masks, plan["ids"], keys)
    if seam_check is not None:
        if keys or not update_current or survey_preview:
            raise ValueError("Проверка тайлов требует полного действующего выпуска")
        selected = []
    else:
        selected = compose_geofabrik.verified(root, masks, keys, rules, survey_only=survey_preview,
                                            ranked_run=ranked_run)
    cfg = night.ROOT.parent / "backend-config.json"
    if not cfg.is_file():
        cfg = night.WORK / "national" / root.name / "guard.json"
    manager = night.Manager(cfg)
    if manager.root != night.ROOT.parent:
        raise ValueError("Проверьте окружение River Range")
    base = Path(tempfile.mkdtemp(prefix="assembled-", dir=root))
    origins = {entry["id"]: folder for folder, entry, _ in selected}
    sources = {entry["id"]: {"run": folder.name, "version": entry["version"],
                            "timestamp": stamp, "sha256": entry["sha256"]}
               for folder, entry, stamp in selected}
    entries = [entry for _, entry, _ in selected]
    inherited = {}
    if update_current:
        active = (night.WORK / "current").resolve(strict=True)
        prior, inherited, prior_sources, previous_ids = compose_geofabrik.live_inputs(
            night.WORK, active, set(origins))
        entries.extend(prior)
        sources.update(prior_sources)
        night.save(base / "publication.json", {"previous": str(active), "coverage": sorted(previous_ids)})
    if verified_transfers is None:
        verified_transfers = []
        if update_current:
            for link in night.read(active/"http/current.json").get("verified_transfers",[]):
                if not any(str(k) in origins for k in link["basins"]):
                    verified_transfers.append(link)
    if boundary_files is not None:
        if not seam_check or not boundary_files or not set(boundary_files)<=set(inherited):
            raise ValueError("Нет проверенных исходных бассейнов")
        for entry in entries:
            key = entry["id"]
            if key in boundary_files:
                inherited[key] = boundary_files[key]
                digest = night.sha(inherited[key])
                entry["sha256"] = digest
                sources[key] = dict(sources[key],sha256=digest,boundary_transfer=True)
    dates = sorted({item["timestamp"] for item in sources.values()})
    static = (night.read(masks.parent / "source.json")["static"]
              if (masks.parent / "source.json").exists()
              else night.basin_catalog.static_inputs(night.read(masks.parent / "inputs.json")))
    (base / "masks").mkdir()
    shutil.copyfile(masks / "plan.json", base / "masks/plan.json")
    night.save(base / "inputs.json", dict(**static, sources=sources,
                                         plan_sha256=night.sha(masks / "plan.json")))
    night.progress(base, "map_wait", completed=len(entries), total=len(entries), empty=0, failed=[])
    try:
        with night.guard(manager):
            night.stage(base, "map")
            night.build_map(base, entries, dates[0], inherited=inherited, order_masks=masks,
                            origins=origins, extra_meta={"basin_sources": sources, "verified_transfers":verified_transfers,
                                                        "production_update": update_current,
                                                        "osm_snapshot_range": [dates[0], dates[-1]],
                                                        "survey_preview": survey_preview})
        result = night.read(base / "candidate.json")
        if seam_check is not None:
            seam_check(Path(result["path"]))
        night.stage(base, "ready")
        if update_current:
            night.run(sys.executable, night.ROOT / "deploy/production/switch-map.py",
                      result["release"], "--assembled", base)
        else:
            night.save(root / "assembled.json", result)
    except Exception:
        night.stage(base, "failed")
        raise


def antimeridian_keys(manifest, planned, masks):
    """Shortlist by the live extent, then read the basin mask, not the river extent."""
    # The band is for discovery only, not for modifying coordinates or snapping nodes.
    edge = 179.75
    planned = set(planned)
    keys, inspected, missing = [], [], []
    sides = set()
    for row in manifest["basins"]:
        w, _, e, _ = row["bounds"]
        if w > -edge and e < edge:
            continue
        key = int(row["id"])
        if key not in planned:
            missing.append(key)
            continue
        shape = polygon(night.read(masks / f"{key}.geojson")["features"][0]["geometry"])
        west, east, _, _ = shape.GetEnvelope()
        inspected.append((key, round(west, 7), round(east, 7)))
        if west <= -179.995 or east >= 179.995:
            keys.append(key)
            if west <= -179.995:
                sides.add(-1)
            if east >= 179.995:
                sides.add(1)
    night.say(f"Маски у 180° (ID, запад, восток): {inspected}")
    if missing:
        night.say(f"У 180° есть ID действующей карты вне плана: {missing}")
    if sides != {-1, 1} or len(set(keys)) != len(keys):
        raise ValueError("Нет проверяемых масок с обеих сторон 180°; карта не изменена")
    return keys


def run_basin(root, masks, report, key, *, rank_only=False, osm_not_before=None):
    keys = [key]
    options = {} if osm_not_before is None else {"osm_not_before": osm_not_before}
    ranked_run = trial(root, masks, report, keys, **options)
    if not rank_only:
        night.say(f"Водосбор {key} проверен. Публикую обновление рабочей карты.")
        compose(root, masks, keys, update_current=True, ranked_run=ranked_run)


def run_antimeridian(root, masks, report, keys, *, rank_only=False):
    ranked_run = trial(root, masks, report, keys)
    try:
        stitched, affected_keys, count, review = antimeridian.stage(
            ranked_run, keys, night.read, night.save, night.sha)
    except Exception:
        night.stage(ranked_run, "failed")
        raise
    night.say(f"Подтверждённые межбассейновые стыки 180°: {count}; "
              f"бассейны {affected_keys}; на проверку {review}. "
              f"Отчёт: {stitched / 'antimeridian.json'}")
    if not rank_only:
        compose(root, masks, affected_keys, update_current=True, ranked_run=stitched)


def parse_osm_time(value):
    stamp = datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")
    if stamp.strftime("%Y-%m-%dT%H:%M:%SZ") != value:
        raise ValueError("Ожидается время UTC в формате YYYY-MM-DDTHH:MM:SSZ")
    return stamp


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot", default="261207", type=lambda s: s if len(s)==6 and s.isdigit() else parser.error("YYMMDD"))
    parser.add_argument("--index", type=Path)
    parser.add_argument("--rank-only", action="store_true", help="Только расчёт, без сборки и публикации карты")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--basin", type=int, help="Пересчитать бассейн и обновить рабочую карту")
    group.add_argument("--antimeridian", action="store_true",
                       help="Пересчитать опубликованные бассейны на 180° и обновить рабочую карту")
    group.add_argument("--survey", action="store_true")
    group.add_argument("--lakes", action="store_true")
    group.add_argument("--all", action="store_true")
    group.add_argument("--compose", nargs="+", type=int, metavar="ID", help="Собрать карту из готовых бассейнов")
    parser.add_argument("--survey-preview", action="store_true", help="Предпросмотр проверенных результатов --survey")
    parser.add_argument("--update-current", action="store_true", help="Обновить рабочую карту, сохранив остальные бассейны")
    parser.add_argument("--osm-not-before", type=parse_osm_time, metavar="UTC",
                        help="Для --basin: остановиться, если источник OSM старше указанного времени UTC")
    args = parser.parse_args()
    if args.osm_not_before is not None and args.basin is None:
        parser.error("--osm-not-before требует --basin")
    if args.update_current and (not args.compose or args.survey_preview):
        parser.error("--update-current требует --compose без --survey-preview")
    if args.survey_preview and not args.compose:
        parser.error("--survey-preview требует --compose")
    gdal.UseExceptions()
    ogr.UseExceptions()
    base = night.WORK / "national" / args.snapshot
    static = night.basin_catalog.current(night.WORK)
    if static:
        ref = night.read(static / "source.json")["static"]
        if ref["boundaries"] != night.planet.NE_SHA256 or any(
            night.sha(night.WORK / "data/static" / name) != checksum
            for name,checksum in ref.items() if name.endswith(".gpkg")
        ):
            raise ValueError("Изменились статические слои. Обновите справочник бассейнов.")
    masks = (static or base) / "masks"
    ids = night.read(masks / "plan.json")["ids"]
    root = night.WORK / "geofabrik" / args.snapshot
    root.mkdir(exist_ok=True, parents=True)
    with (root / "job.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if args.compose:
            if args.index or args.rank_only:
                parser.error("--compose не использует --index и --rank-only")
            compose(root, masks, args.compose, survey_preview=args.survey_preview, update_current=args.update_current)
            return
        keys = ids if args.basin is None else [args.basin]
        if args.antimeridian:
            keys = antimeridian_keys(night.read(night.WORK / "current/http/current.json"), ids, masks)
            night.say(f"Водосборы по обе стороны 180°: {keys}")
        planet = night.WORK / "planet-west" / args.snapshot / f"planet-{args.snapshot}.osm.pbf"
        if args.index:
            index = night.read(args.index)
        else:
            with urlopen(INDEX, timeout=90) as response:
                index = json.load(response)
        batch = lake_plan(masks, ids, "survey" if args.survey else "batch") if args.lakes or args.survey else None
        if batch:
            keys = list(dict.fromkeys(r["basin"] for r in batch))
            night.say(f"Пакет озёр, бассейны {keys}")
        if args.basin is not None and args.basin not in ids:
            parser.error("Бассейна нет в плане")
        report, gaps = analyze(masks, keys, index, planet.stat().st_size if planet.exists() else None,
                               cache=static / "geofabrik.json" if static else None)
        if not static or ((base / "inputs.json").exists() and night.basin_catalog.current(
                night.WORK, night.read(base / "inputs.json")) == static):
            check_gaps(report, gaps, base)
        name = ("coverage-lakes" if batch else "coverage-antimeridian" if args.antimeridian
                else f"coverage-{args.basin}" if args.basin else "coverage")
        night.save(root / (name + ".json"), report)
        night.save(root / (name + "-gaps.geojson"), gaps)
        night.say(f"{root} {report['summary']} {sorted(report['files'])}")
        if batch:
            trial(root, masks, report, keys, batch=batch)
        elif args.basin is not None:
            run_basin(root, masks, report, args.basin, rank_only=args.rank_only,
                      osm_not_before=args.osm_not_before)
        elif args.antimeridian:
            run_antimeridian(root, masks, report, keys, rank_only=args.rank_only)
        elif args.all:
            trial(root, masks, report, keys, build=not args.rank_only)


if __name__ == "__main__":
    main()
