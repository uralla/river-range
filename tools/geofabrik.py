"""Plan full catchment coverage and rank isolated Geofabrik trials."""
import argparse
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


def trial(root, masks, report, keys):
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
        receipt = dict(sources=sources, masks={str(k):report["basins"][str(k)]["mask_sha256"] for k in keys},
                       filter=night.planet.WATERWAY)
        version = hashlib.sha256(json.dumps(receipt, sort_keys=True).encode()).hexdigest()[:20]
        base = root / version
        base.mkdir(exist_ok=True)
        night.save(base / "inputs.json", receipt)
        (base / "masks").mkdir(exist_ok=True)
        for k in keys:
            dest = base / "masks" / f"{k}.geojson"
            shutil.copyfile(masks / dest.name, dest)
            if night.sha(dest) != receipt["masks"][str(k)]:
                raise ValueError("Маска изменилась")
        gpkg = base / "waterways.gpkg"
        if not gpkg.exists():
            night.extract(waterways(tmp, sources), gpkg)
    night.process(base, keys, manager, python)
    night.say(f"Результаты: {base}/basins")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot", default="261207", type=lambda s: s if len(s)==6 and s.isdigit() else parser.error("YYMMDD"))
    parser.add_argument("--index", type=Path)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--basin", type=int)
    group.add_argument("--all", action="store_true")
    args = parser.parse_args()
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
        planet = night.WORK / "planet-west" / args.snapshot / f"planet-{args.snapshot}.osm.pbf"
        if args.index:
            index = night.read(args.index)
        else:
            with urlopen(INDEX, timeout=90) as response:
                index = json.load(response)
        keys = ids if args.basin is None else [args.basin]
        if args.basin is not None and args.basin not in ids:
            parser.error("Бассейна нет в плане")
        report, gaps = analyze(masks, keys, index, planet.stat().st_size if planet.exists() else None,
                               cache=static / "geofabrik.json" if static else None)
        if not static or ((base / "inputs.json").exists() and night.basin_catalog.current(
                night.WORK, night.read(base / "inputs.json")) == static):
            check_gaps(report, gaps, base)
        name = f"coverage-{args.basin}" if args.basin else "coverage"
        night.save(root / (name + ".json"), report)
        night.save(root / (name + "-gaps.geojson"), gaps)
        night.say(f"{root} {report['summary']} {sorted(report['files'])}")
        if args.basin is not None or args.all:
            trial(root, masks, report, keys)


if __name__ == "__main__":
    main()
