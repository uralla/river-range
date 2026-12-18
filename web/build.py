#!/usr/bin/env python3
"""Build a static pilot map from an already calculated GeoPackage."""
import argparse
import base64
import fcntl
import hashlib
import io
import json
import math
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
from urllib.request import urlopen

from osgeo import ogr, osr

from scale_sample import sample
from isolation import isolated_segments
from overview import build_z6, overview_options, verify as verify_overview
from progressive_rank import EPS, spans, split_line

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from backend.osm_snapshot import for_build

VERSION = "5.24.1"
INTEGRITY = "HyiYBwtsbk3L1n1EPLJHWqdoyMiF80n7tEYXFZyu2m1TjvaNx6KMLiFeDdmszt1/mq2zvsR1TJuX/NMu5BonXQ=="
NUMERIC = ("river_index", "raw_index", "upstream_unique_km", "length_m", "mainstem", "baseline_rank",
           "fork_baseline_rank", "fork_baseline_raw")
TEXT_FIELDS = ("name", "waterway", "basin_id", "osm_id", "rank_status", "braid_id", "intermittent", "macro_basin", "progressive_status", "channel_class")
ASSETS = {"maplibre-gl.js": "dist/maplibre-gl.js",
          "maplibre-gl.css": "dist/maplibre-gl.css", "LICENSE.txt": "LICENSE.txt"}
LAYERS = {"main": {"minzoom": 5}, "tributaries": {"minzoom": 8},
          "details": {"minzoom": 11}}


def vendor(cache, target):
    archive = cache / f"maplibre-gl-{VERSION}.tgz"
    url = f"https://registry.npmjs.org/maplibre-gl/-/{archive.name}"
    if archive.exists():
        data = archive.read_bytes()
    else:
        with urlopen(url, timeout=30) as response:
            data = response.read(24 * 1024 * 1024)
    if base64.b64encode(hashlib.sha512(data).digest()).decode() != INTEGRITY:
        raise ValueError(f"Контрольная сумма MapLibre не совпала: {archive}")
    if not archive.exists():
        cache.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=cache, delete=False) as f:
            f.write(data)
        Path(f.name).replace(archive)
    target.mkdir()
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        for name, member in ASSETS.items():
            (target / name).write_bytes(tar.extractfile(f"package/{member}").read())


def rank_comparison_points(audit):
    raw = audit["features"]
    if not 1 <= len(raw) <= 10:
        raise ValueError("Для карты сверки нужно от одной до десяти точек.")
    def edge(p, side, osm):
        value = p.get(side)
        if value is None and side.startswith("coarse_"):
            return None
        if not isinstance(value, dict) or type(value.get("rank")) is not int:
            raise ValueError(f"В отчёте неверный ранг: {side}.")
        return {"name": str(value.get("name") or ""), "rank": value["rank"], "osm_way_id": osm}
    result = []
    for f in raw:
        p = f["properties"]
        status = p.get("basin_scale_check")
        osm = str(p.get("osm_way_id") or "")
        if not isinstance(status, str) or not re.fullmatch(r"[a-z_]+", status) or not osm.isdigit():
            raise ValueError("В отчёте неверный статус или идентификатор OSM.")
        a, b = edge(p, "upstream", osm), edge(p, "downstream", osm)
        b["name"] = b["name"] or a["name"]
        result.append({"type": "Feature", "geometry": f["geometry"], "properties": {
            "incoming": [a], "outgoing": b, "basin_scale_check": status,
            "coarse_upstream": edge(p, "coarse_upstream", osm),
            "coarse_downstream": edge(p, "coarse_downstream", osm)}})
    priority = {"review_coarse_not_joined": 0, "review_cycle_or_braid": 2, "continuous_in_coarse": 3}
    result.sort(key=lambda f: priority.get(f["properties"]["basin_scale_check"], 1))
    return {"type": "FeatureCollection", "features": result}


def progressive_pieces(row, geometry, distance):
    if (row["rank_status"] != "normal" or row["braid_id"] not in (None, 0, "0", "") or
        row["raw_index"] != row["river_index"]):
        return "topology_review", []
    length, total = row["length_m"], row["upstream_unique_km"]
    if (length is None or total is None or not math.isfinite(length) or not math.isfinite(total) or
        length <= EPS or total*1000 < length - .01 or
        ogr.GT_Flatten(geometry.GetGeometryType()) != ogr.wkbLineString):
        return "unavailable", []
    points = [(a,b) for a,b,*_ in geometry.GetPoints()]
    if any(abs(a[0]-b[0]) > 180 for a,b in zip(points,points[1:])):
        return "unavailable", []
    upstream = max(0, total*1000-length)
    seed = 2 if upstream < .01 and row["headwater_hint"] == 2 else 1
    plan = list(spans(upstream, length, seed))
    if len(plan) == 1:
        return "progressive", [(geometry, plan[0][2], length, upstream+length)]
    parts = []
    for path, (a,b,rank) in zip(split_line(points, plan, distance), plan, strict=True):
        section = ogr.Geometry(ogr.wkbLineString)
        for x,y in path:
            section.AddPoint_2D(x,y)
        parts.append((section, rank, b-a, upstream+b))
    return "progressive", parts


def build(args):
    osm_snapshot = for_build(args.gpkg, getattr(args, "osm_snapshot_timestamp", None))
    national = getattr(args, "preclipped_basins", False)
    full = getattr(args, "full_network", False)
    progressive = getattr(args, "progressive_ranks", False)
    ogr.UseExceptions()
    source = ogr.Open(str(args.gpkg), 0)
    if source is None:
        raise ValueError("Исходный GeoPackage не открылся")
    layer = source.GetLayerByName(args.layer)
    if layer is None:
        raise ValueError("Слой не найден. Проверьте имена через ogrinfo -ro -so -al.")
    fields = {f.GetName() for f in layer.schema}
    if not {"river_index", "name", "waterway"} <= fields:
        raise ValueError("Нужны поля river_index, name и waterway")
    if (national or "print_source_fid" in fields) and progressive:
        raise ValueError("Печатный GPKG уже содержит окончательный river_index")
    if national and "basin_id" not in fields:
        raise ValueError("Нет basin_id в готовом наборе водосборов")
    srs = layer.GetSpatialRef()
    if not srs:
        raise ValueError("У входного слоя нет системы координат")
    srs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    wgs = osr.SpatialReference()
    wgs.ImportFromEPSG(4326)
    wgs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    distance = None
    if progressive:
        required = {"river_index","raw_index","upstream_unique_km","length_m","braid_id","rank_status","headwater_hint"}
        if not required <= fields or not srs.IsSame(wgs):
            raise ValueError("Для пилота нужен 01-ranked.gpkg с диагностикой и EPSG:4326.")
        try:
            from pyproj import Geod
        except ImportError as e:
            if not hasattr(ogr.Geometry, "GeodesicLength"):
                raise ValueError("Для прогрессии нужен GDAL с GeodesicLength или python3-pyproj.") from e

            def distance(a,b):
                edge = ogr.Geometry(ogr.wkbLineString)
                edge.AssignSpatialReference(wgs)
                edge.AddPoint_2D(*a)
                edge.AddPoint_2D(*b)
                return edge.GeodesicLength()
        else:
            geod = Geod(ellps="WGS84")
            distance = lambda a,b: geod.inv(*a, *b)[2]
    if full:
        print("Проверяю изолированные сегменты полного слоя…", flush=True)
    isolated = isolated_segments(layer, fields)
    from seam_ranks import constraints, limits
    rules = constraints(json.loads(args.seam_pairs.read_text())) if getattr(args,"seam_pairs",None) else {}
    connected = set()
    if getattr(args,"print_links",None):
        for link in json.loads(args.print_links.read_text()):
            for k,i in zip(link["basins"],(-1,0),strict=True):
                connected.add((str(k),str(link["way"]),i,tuple(link["xy"])))
    if args.bbox:
        reverse = osr.CoordinateTransformation(wgs, srs)
        layer.SetSpatialFilterRect(*reverse.TransformBounds(*args.bbox, 21))
    clip = None
    if args.clip_basin:
        mask = ogr.Open(str(args.clip_basin), 0)
        if mask is None or mask.GetLayerCount() != 1:
            raise ValueError("Нужен GeoPackage с одной границей бассейна")
        mask_layer = mask.GetLayer()
        mask_srs = mask_layer.GetSpatialRef()
        if mask_layer.GetFeatureCount() != 1 or mask_srs is None:
            raise ValueError("Нужен один полигон бассейна с системой координат")
        mask_srs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
        feature = mask_layer.GetNextFeature()
        shape = feature.GetGeometryRef()
        if shape is None or shape.IsEmpty() or ogr.GT_Flatten(shape.GetGeometryType()) not in (ogr.wkbPolygon, ogr.wkbMultiPolygon):
            raise ValueError("Нужна непустая полигональная граница бассейна")
        clip = shape.Clone()
        clip.Transform(osr.CoordinateTransformation(mask_srs, srs))
        if not clip.IsValid():
            raise ValueError("Некорректная геометрия границы бассейна")
        w, e, s, n = clip.GetEnvelope()
        layer.SetSpatialFilterRect(w, s, e, n)
    extent = clip.GetEnvelope() if clip is not None else layer.GetExtent()
    extent = osr.CoordinateTransformation(srs, wgs).TransformBounds(
        extent[0], extent[2], extent[1], extent[3], 21)
    bounds = args.bbox or list(extent)
    if not all(map(math.isfinite, bounds)) or bounds[0] >= bounds[2] or bounds[1] >= bounds[3]:
        raise ValueError("Нет непустых границ слоя")
    macro_lookup = json.loads((HERE.parent / "data-reference/south-ural-display-basins.json").read_text())["assignments"]
    used_groups = set()
    args.root.mkdir(parents=True, exist_ok=True)
    releases = args.root / "river-tiles"
    releases.mkdir(exist_ok=True)
    destination = releases / args.release
    detail_db = args.lazy_store / (args.release + ".gpkg") if args.lazy_store else None
    if detail_db and detail_db.exists():
        raise ValueError(f"Хранилище уже существует: {detail_db}")
    if destination.exists():
        raise ValueError(f"Выпуск уже существует: {destination}. Используйте новый идентификатор.")
    if args.no_activate and not (args.root / "current.json").is_file():
        raise ValueError("Для отдельного кандидата сначала нужен действующий выпуск")
    audit = None
    comparison_path = getattr(args, "rank_comparison", None)
    audit_path = args.scale_audit or args.audit or comparison_path
    if audit_path:
        if audit_path.stat().st_size > 16 * 1024 * 1024:
            raise ValueError("Отчёт больше 16 МиБ")
        audit = json.loads(audit_path.read_text(encoding="utf-8"))
        if not isinstance(audit, dict) or audit.get("type") != "FeatureCollection" or not isinstance(audit.get("features"), list):
            raise ValueError("Ожидается отчёт river_quality_audit.py в формате GeoJSON")
        for f in audit["features"]:
            if not isinstance(f, dict) or f.get("type") != "Feature" or not isinstance(f.get("geometry"), dict):
                raise ValueError("Некорректная запись отчёта")
            geometry = f["geometry"]
            xy = geometry.get("coordinates")
            if (geometry.get("type") != "Point" or not isinstance(xy, list) or len(xy) != 2 or
                not all(isinstance(v, (float, int)) and math.isfinite(v) for v in xy) or
                not (-180 <= xy[0] <= 180 and -90 <= xy[1] <= 90) or
                not isinstance(f.get("properties"), dict)):
                raise ValueError("Отчёт должен содержать только точки с корректными координатами")
    coverage_basin = None
    if comparison_path:
        audit = rank_comparison_points(audit)
    if args.scale_audit:
        coverage_basin = audit.get("group")
        if coverage_basin not in ("belaya", "kama", "ural"):
            raise ValueError("В отчёте не указана корневая группа независимого расчёта")
        audit = {"type": "FeatureCollection", "features": sample(audit["features"])}
    # Staging is a private sibling of the served directory, on the same filesystem.
    with tempfile.TemporaryDirectory(prefix=".map-build-", dir=args.root.parent) as temp:
        temp = Path(temp)
        vendor(args.root.parent / "map-cache", temp / "vendor")
        intermediate = temp / "tiers.gpkg"
        ds = ogr.GetDriverByName("GPKG").CreateDataSource(str(intermediate))
        tiers = {}
        for name, conf in LAYERS.items():
            if conf["minzoom"] > args.maxzoom:
                continue
            dst = ds.CreateLayer(name, srs, ogr.wkbUnknown)
            for column in NUMERIC:
                dst.CreateField(ogr.FieldDefn(column, ogr.OFTReal))
            dst.CreateField(ogr.FieldDefn("isolated", ogr.OFTInteger))
            for column in TEXT_FIELDS:
                dst.CreateField(ogr.FieldDefn(column, ogr.OFTString))
            tiers[name] = dst
        totals = dict.fromkeys(tiers, 0)
        has_basin = False
        isolated_visible = 0
        counts = {"progressive": 0, "topology_review": 0, "unavailable": 0}
        ds.StartTransaction()
        if full:
            print("Готовлю слои тайлов из GeoPackage…", flush=True)
        def display_shape(geometry):
            if clip is None or clip.Contains(geometry):
                return geometry
            result = geometry.Intersection(clip)
            parts = ogr.Geometry(ogr.wkbMultiLineString)

            def collect(g):
                kind = ogr.GT_Flatten(g.GetGeometryType())
                if kind == ogr.wkbLineString and not g.IsEmpty():
                    parts.AddGeometry(g)
                elif kind in (ogr.wkbMultiLineString, ogr.wkbGeometryCollection):
                    for child in g:
                        collect(child)

            if result is not None:
                collect(result)
            return parts

        for index, row in enumerate(layer, 1):
            if full and index % 100000 == 0:
                print(f"Обработано линий: {index}", flush=True)
            geom = row.GetGeometryRef()
            if geom is None or geom.IsEmpty():
                continue
            if ogr.GT_Flatten(geom.GetGeometryType()) not in (ogr.wkbLineString, ogr.wkbMultiLineString):
                raise ValueError("Ожидалась линейная геометрия; проверьте слой.")
            if clip is not None and not clip.Intersects(geom):
                continue
            # Zoom must not change in the middle of a mapped river when the
            # computed rank changes. Rank is a visual width, not a visibility gate.
            waterway = row["waterway"]
            tier = {"river": "main", "stream": "tributaries"}.get(waterway, "details")
            if tier not in tiers:
                continue
            dst = tiers[tier]
            f = ogr.Feature(dst.GetLayerDefn())
            seam_floor = limits(row, geom, rules)
            if seam_floor is None and isolated is not None and row.GetFID() in isolated:
                from isolation import line_parts
                if not connected or not any(
                    (str(row["basin_id"]),str(row["osm_id"]),i,
                     part.GetPoint(part.GetPointCount()-1 if i==-1 else 0)[:2]) in connected
                    for part in line_parts(geom) if part.GetPointCount() for i in (-1,0)):
                    f.SetField("isolated", 1)
                    isolated_visible += 1
            for column in NUMERIC:
                if column in fields:
                    number = row[column]
                    if number is not None and math.isfinite(number):
                        f.SetField(column, float(number))
            group = macro_lookup.get(str(row["basin_id"])) if "basin_id" in fields else None
            if group:
                f.SetField("macro_basin", group)
                used_groups.add(group)
            for column in TEXT_FIELDS:
                if column != "macro_basin" and column in fields and row[column] is not None:
                    f.SetField(column, str(row[column]))
                    has_basin |= column == "basin_id" and str(row[column]) != ""
            mode, parts = "", []
            if progressive and waterway == "river":
                mode, parts = progressive_pieces(row, geom, distance)
                counts[mode] += 1
                f.SetField("progressive_status", mode)
                if row["river_index"] is not None:
                    f.SetField("baseline_rank", float(row["river_index"]))
            if parts:
                for geometry, new_rank, length, end in parts:
                    # FIDs in the output must be separate, even when the way ID is shared.
                    f.SetFID(-1)
                    shown = display_shape(geometry)
                    if shown.IsEmpty():
                        continue
                    f.SetGeometry(shown)
                    f.SetField("river_index", float(max(new_rank,seam_floor or 0)))
                    f.SetField("length_m", float(length))
                    f.SetField("upstream_unique_km", float(end/1000))
                    dst.CreateFeature(f)
                    totals[tier] += 1
            else:
                shown = display_shape(geom)
                if shown.IsEmpty():
                    continue
                f.SetGeometry(shown)
                dst.CreateFeature(f)
                totals[tier] += 1
        ds.CommitTransaction()
        tiers.clear()
        ds = None
        active = [name for name, count in totals.items() if count]
        if not active:
            raise ValueError("В выбранной области нет линий подходящего ранга")
        tiles = temp / "tiles"
        static = [name for name in active if LAYERS[name]["minzoom"] == 5] if detail_db else active
        if not static:
            raise ValueError("Нет обзорных рек для z5")
        if full:
            print(f"Строю векторные тайлы до z{args.maxzoom}…", flush=True)
        subprocess.run(["ogr2ogr", "-f", "MVT", str(tiles), str(intermediate), *static,
                        "-dsco", "FORMAT=DIRECTORY", "-dsco", "TILE_EXTENSION=mvt",
                        "-dsco", "COMPRESS=NO", "-dsco", "MINZOOM=5",
                        "-dsco", f"MAXZOOM={5 if detail_db else args.maxzoom}", "-dsco", "SIMPLIFICATION=1",
                        "-dsco", "SIMPLIFICATION_MAX_ZOOM=0", "-dsco",
                        "CONF=" + json.dumps({n: LAYERS[n] for n in static}),
                        *(overview_options() if detail_db else (["-dsco", "MAX_SIZE=2097152"] if full else []))], check=True)
        if detail_db:
            verify_overview(tiles, intermediate)
            if national:
                print("Готовлю обзорные тайлы z2–4 и z6…", flush=True)
                overview = temp / "national"
                subprocess.run(["ogr2ogr", "-f", "MVT", str(overview), str(intermediate), "main",
                                "-where", "river_index >= 10 OR baseline_rank >= 10",
                                "-dsco", "FORMAT=DIRECTORY", "-dsco", "TILE_EXTENSION=mvt",
                                "-dsco", "COMPRESS=NO", "-dsco", "MINZOOM=2", "-dsco", "MAXZOOM=4",
                                "-dsco", "MAX_SIZE=4194304", "-dsco", "MAX_FEATURES=500000"], check=True)
                for z in ("2","3","4"):
                    if (overview / z).exists():
                        (overview / z).rename(tiles / z)
                z6 = temp / "national-z6"
                count = len(build_z6(intermediate, z6))
                (z6 / "6").rename(tiles / "6")
                print(f"Готово z6: {count} тайлов", flush=True)
        elif not any(tiles.glob("*/*/*.mvt")):
            raise ValueError("GDAL не создал ни одного тайла")
        meta = {"release": args.release, "bounds": bounds, "maxzoom": args.maxzoom,
                "layers": {n: LAYERS[n]["minzoom"] for n in active},
                "features": totals, "hasBasin": has_basin, "macroBasins": sorted(used_groups)}
        if national:
            meta["layers"]["main"] = 2
            meta["minzoom"] = 2
            if detail_db:
                meta["static_maxzoom"] = 6
        if clip is not None or national:
            meta["basin_clip"] = True
        if progressive:
            meta["progressive_ranks"] = counts
        if osm_snapshot is not None:
            meta["osm_snapshot"] = osm_snapshot
        if isolated is not None:
            meta["isolated_segments"] = isolated_visible
        if audit is not None:
            if args.scale_audit:
                meta["audit_kind"] = "basin-scales"
                meta["coverage_basin"] = coverage_basin
            if comparison_path:
                meta["audit_kind"] = "rank-comparison"
            meta["audit_points"] = len(audit["features"])
            (tiles / "audit.geojson").write_text(json.dumps(audit, ensure_ascii=False, allow_nan=False), encoding="utf-8")
        (tiles / "manifest.json").write_text(json.dumps(meta) + "\n")
        for name in ("tasks.js", "map.css", "map.js", "index.html"):
            shutil.copyfile(HERE / name, temp / name)
        shutil.copyfile(HERE.parent / "data-reference/south-ural-rivers.json", temp / "control.json")
        # No source paths, database, build logs or temporary files enter the HTTP root.
        for path in tiles.rglob("*"):
            if not (stat.S_ISDIR(path.lstat().st_mode) or stat.S_ISREG(path.lstat().st_mode)):
                raise ValueError("Необычный тип файла в каталоге тайлов")
        previous = args.root / "current.json"
        recent = []
        if previous.is_file():
            last = json.loads(previous.read_text())
            recent = [last["release"], *last.get("recent", [])]
        current = {**meta, "recent": list(dict.fromkeys(recent))[:8]}
        assets = args.root / "assets"
        if not assets.exists():
            (temp / "vendor").rename(assets)
        else:
            for name in ASSETS:
                (temp / "vendor" / name).replace(assets / name)
        for name in ("tasks.js", "map.css", "map.js", "index.html", "control.json"):
            (temp / name).replace(args.root / name)
        if detail_db:
            intermediate.rename(detail_db)
        tiles.rename(destination)
        if not args.no_activate:
            (temp / "current.json").write_text(json.dumps(current) + "\n")
            (temp / "current.json").replace(args.root / "current.json")
        print(json.dumps(meta, ensure_ascii=False))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("gpkg", type=Path)
    parser.add_argument("--seam-pairs", type=Path)
    parser.add_argument("--print-links", type=Path)
    parser.add_argument("--layer", required=True)
    parser.add_argument("--root", required=True, type=Path, help="Отдельный HTTP-каталог")
    parser.add_argument("--release", required=True, help="Новый идентификатор выпуска")
    parser.add_argument("--osm-snapshot-timestamp", help="Подтверждённая метка исходного PBF для старых расчётов (UTC)")
    audit_args = parser.add_mutually_exclusive_group()
    audit_args.add_argument("--scale-audit", type=Path, help="Сверка масштабов: отобрать до десяти точек")
    audit_args.add_argument("--audit", type=Path, help="GeoJSON с точками исходных расхождений")
    audit_args.add_argument("--rank-comparison", type=Path, help="Отчёт compare_rank_passes.py")
    parser.add_argument("--no-activate", action="store_true", help="Не менять активный выпуск")
    parser.add_argument("--maxzoom", type=int, choices=range(11, 15), default=13)
    parser.add_argument("--progressive-ranks", action="store_true", help="Пилот: делить обычные участки на порогах ранга")
    parser.add_argument("--full-network", action="store_true", help="Отчёт о прогрессе и лимит 2 МиБ на тайл")
    parser.add_argument("--bbox", nargs=4, type=float, metavar=("WEST", "SOUTH", "EAST", "NORTH"),
                        help="Отбор линий по WGS84; целые пересекающие линии сохраняются")
    parser.add_argument("--clip-basin", type=Path, help="Обрезать отображение по полигону водосбора, не меняя расчёт")
    parser.add_argument("--lazy-store", type=Path, help="Сохранить индекс деталей; заранее построить обзор (z5, для общей карты z2–6)")
    parser.add_argument("--preclipped-basins", action="store_true",
                        help="Отдельный новый каталог для независимо рассчитанных водосборов")
    args = parser.parse_args()
    if args.preclipped_basins and (args.clip_basin or args.bbox or not args.lazy_store
                                  or args.root.exists() and (args.root / "current.json").exists()):
        parser.error("Нужны новый HTTP-каталог и закрытый индекс готовых бассейнов")
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", args.release):
        parser.error("Неподходящий идентификатор выпуска")
    if args.clip_basin and (args.bbox or args.full_network or not args.no_activate):
        parser.error("--clip-basin требует --no-activate и несовместим с --bbox/--full-network.")
    if args.progressive_ranks and ((not args.bbox and not args.clip_basin) or not args.no_activate):
        parser.error("--progressive-ranks требует --bbox или --clip-basin, а также --no-activate.")
    if args.full_network and args.bbox:
        parser.error("--full-network несовместим с --bbox")
    if args.scale_audit and not args.no_activate:
        parser.error("--scale-audit публикуется только как отдельный выпуск: нужен --no-activate")
    if args.bbox:
        w, s, e, n = args.bbox
        if not (-180 <= w < e <= 180 and -85 <= s < n <= 85):
            parser.error("Неподходящие границы WGS84")
    try:
        args.root = args.root.resolve()
        if args.lazy_store:
            args.lazy_store = args.lazy_store.resolve()
            if not (args.clip_basin or args.preclipped_basins) or args.lazy_store.is_relative_to(args.root):
                raise ValueError("--lazy-store требует --clip-basin и закрытого каталога вне HTTP-корня")
            args.lazy_store.mkdir(parents=True, exist_ok=True, mode=0o700)
        args.root.parent.mkdir(parents=True, exist_ok=True)
        with (args.root.parent / (args.root.name + ".build.lock")).open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            build(args)
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as err:
        parser.exit(1, f"Карта не собрана: {err}\n")


if __name__ == "__main__":
    main()
