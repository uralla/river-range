"""Static HydroBASINS masks and conservative river attribution from a reference Planet."""
import argparse
from collections import Counter
import fcntl
import json
from pathlib import Path
import shutil
import sys
import tempfile
import uuid

from osgeo import ogr, gdal, osr
import prepare_planet as planet

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "web"))
from publish_qa_context import shared_edges, projection

WORK = ROOT.parent / "work"
save = planet.atomic_json


def read(path):
    return json.loads(path.read_text())


def static_inputs(inputs):
    return {k:v for k,v in inputs.items() if k.endswith(".gpkg") or k == "boundaries"}


def current(work, inputs=None):
    root = work / "data/basins"
    pointer = root / "current.json"
    if not pointer.exists():
        return None
    ref = read(pointer)
    if inputs is not None and ref["static"] != static_inputs(inputs):
        return None
    return root / ref["version"]


def use_masks(work, inputs, target):
    if (target / "plan.json").exists():
        return
    version = current(work, inputs)
    if version:
        with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
            stage = Path(tmp) / "masks"
            shutil.copytree(version / "masks", stage)
            if not target.exists():
                stage.rename(target)


def directed(line, left, right, edge):
    # Require a directed transition across the actual shared edge. A touch,
    # an upstream crossing or a line running along the divide is insufficient.
    points = line.GetPoints()
    prev = None
    for xy in points:
        p = ogr.Geometry(ogr.wkbPoint)
        p.AddPoint_2D(*xy[:2])
        side = 1 if left.Contains(p) else 2 if right.Contains(p) else 0
        if prev == 1 and side == 2:
            seg = ogr.Geometry(ogr.wkbLineString)
            seg.AddPoint_2D(*last[:2])
            seg.AddPoint_2D(*xy[:2])
            if seg.Crosses(edge):
                return True
        prev, last = side, xy
    return False


def outlet(left, right, rivers):
    edge = left.Boundary().Intersection(right.Boundary())
    if edge.IsEmpty() or edge.GetDimension() != 1:
        return None, "no_edge", []
    a, b = left.CreatePreparedGeometry(), right.CreatePreparedGeometry()
    rivers.SetSpatialFilter(edge)
    ways = {}
    for row in rivers:
        line = row.GetGeometryRef()
        if line and line.Intersects(edge) and directed(line, a, b, edge):
            ways[str(row["osm_id"])] = (row["name"] or "").strip() or None
    candidates = [dict(way=k, name=v) for k,v in sorted(ways.items())]
    names = set(ways.values())
    if len(names) == 1 and None not in names:
        return names.pop(), "osm_crossing", candidates
    return None, "ambiguous" if ways else "no_crossing", candidates


def geometry(folder, paths, plan):
    members = {int(k):int(v) for k,v in plan["subbasins"].items()}
    db = ogr.GetDriverByName("GPKG").CreateDataSource(str(folder / "subbasins.gpkg"))
    layer = db.CreateLayer("subbasins", projection(), ogr.wkbMultiPolygon)
    for name in ("id","next_down","basin_id","river","basin_river","status","basin_status"):
        layer.CreateField(ogr.FieldDefn(name, ogr.OFTString))
    layer.CreateField(ogr.FieldDefn("area_km2", ogr.OFTReal))
    equal = osr.SpatialReference()
    equal.ImportFromEPSG(6933)
    transform = osr.CoordinateTransformation(projection(), equal)
    rows, fids = {}, {}
    layer.StartTransaction()
    for src in planet.layers(paths):
        for f in src:
            ident = int(f["HYBAS_ID"])
            if ident not in members:
                continue
            key = str(ident)
            shape = f.GetGeometryRef().Clone()
            if key in rows or shape.IsEmpty() or not shape.IsValid():
                raise ValueError(f"Проверьте HYBAS_ID {key}")
            projected = shape.Clone()
            projected.Transform(transform)
            w,e,s,n = shape.GetEnvelope()
            row = dict(id=key, next_down=str(int(f["NEXT_DOWN"])), basin_id=str(members[ident]),
                       area_km2=round(projected.GetArea()/1e6, 4))
            feature = ogr.Feature(layer.GetLayerDefn())
            for k,v in row.items():
                feature[k] = v
            feature.SetGeometry(ogr.ForceToMultiPolygon(shape))
            layer.CreateFeature(feature)
            fids[key] = feature.GetFID()
            rows[key] = dict(row, bounds=[w,s,e,n])
    layer.CommitTransaction()
    if len(rows) != len(members) or planet.terminals({int(k):int(v["next_down"]) for k,v in rows.items()}) != members:
        raise ValueError("Нарушена цепочка NEXT_DOWN")
    layer.ResetReading()
    graph = shared_edges(layer)
    adjacent = {str(k):set() for k in plan["ids"]}
    for k, others in graph.items():
        root = rows[k]["basin_id"]
        adjacent[root].update(rows[v]["basin_id"] for v in others if rows[v]["basin_id"] != root)
    save(folder / "neighbours.json", dict(
        basins={k:sorted(v) for k,v in adjacent.items()},
        subbasins={k:sorted(v) for k,v in graph.items()}))
    return db, layer, rows, fids


def populate(folder, paths, base, overrides):
    plan = read(folder / "masks/plan.json")
    db, layer, rows, fids = geometry(folder, paths, plan)
    data = ogr.Open(str(base / "waterways.gpkg"))
    rivers = data.GetLayerByName("waterways")
    rivers.SetAttributeFilter("waterway IN ('river','stream','canal')")
    basins = {}
    for ident in plan["ids"]:
        key = str(ident)
        parent = base / "basins" / key
        done = read(parent / "done.json")
        if str(done.get("id", key)) != key or (parent / "failed.json").exists():
            raise ValueError(f"Нет готового расчёта {key}")
        candidate = None if done.get("empty") else done.get("name")
        if candidate == "Водосбор":
            candidate = None
        w,e,s,n = ogr.CreateGeometryFromJson(json.dumps(
            read(folder / "masks" / f"{key}.geojson")["features"][0]["geometry"])).GetEnvelope()
        basins[key] = dict(bounds=[w,s,e,n], area_km2=0, candidate=candidate)
    if overrides.keys() - rows.keys():
        raise ValueError("Неизвестный ID ручной привязки")
    for i,(k,row) in enumerate(rows.items(),1):
        parent = basins[row["basin_id"]]
        parent["area_km2"] += row["area_km2"]
        name, status, candidates = None, "terminal_review", []
        if k in overrides:
            name, status = overrides[k]["name"].strip(), "verified"
            if not name or not overrides[k]["source"].strip():
                raise ValueError(f"Пустая ручная привязка {k}")
        elif row["next_down"] != "0":
            left = layer.GetFeature(fids[k])
            right = layer.GetFeature(fids[row["next_down"]])
            name,status,candidates = outlet(left.GetGeometryRef(),right.GetGeometryRef(),rivers)
        else:
            name = parent["candidate"]
            status = "terminal_candidate" if name else "unknown"
        row.update(river=name, status=status, candidates=candidates, reference=overrides.get(k))
        if i % 500 == 0:
            print("Привязка рек", i, "/", len(rows), flush=True)
    for k,b in basins.items():
        b.update(river=rows[k]["river"], status=rows[k]["status"], area_km2=round(b["area_km2"],3))
    layer.StartTransaction()
    for k,row in rows.items():
        parent = basins[row["basin_id"]]
        row.update(basin_river=parent["river"], basin_status=parent["status"])
        feature = layer.GetFeature(fids[k])
        for attr in ("river","status","basin_river","basin_status"):
            if row[attr]:
                feature[attr] = row[attr]
        layer.SetFeature(feature)
    layer.CommitTransaction()
    feature = left = right = layer = db = None
    save(folder / "catalog.json", dict(basins=basins, subbasins=rows))
    print("Статусы", dict(Counter(r["status"] for r in rows.values())))


def publish(work, base, manifest, meta):
    version = current(work, read(base / "inputs.json"))
    if not version:
        return
    catalog = read(version / "catalog.json")
    if read(version / "masks/plan.json") != read(base / "masks/plan.json"):
        raise ValueError("Справочник не соответствует плану")
    names = {k:[v["river"],v["status"],v["basin_id"],v["basin_river"],v["basin_status"]]
             for k,v in catalog["subbasins"].items()}
    save(manifest.parent / "subbasins.json", names)
    meta["subbasinCatalog"] = version.name
    meta["subbasinReference"] = read(version / "source.json")["reference"]


def main():
    import night_basins as night
    parser = argparse.ArgumentParser()
    parser.add_argument("--snapshot", default="261207")
    parser.add_argument("--rebuild", action="store_true")
    args = parser.parse_args()
    if not args.snapshot.isdigit() or len(args.snapshot)!=6:
        parser.error("YYMMDD")
    gdal.UseExceptions()
    ogr.UseExceptions()
    root = WORK / "data/basins"
    root.mkdir(exist_ok=True, parents=True)
    base = WORK / "national" / args.snapshot
    with (root / "catalog.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        inputs = read(base / "inputs.json")
        paths = [WORK / f"data/static/hydrobasins-{r}-lev08-valid.gpkg" for r in ("eu","si","as","ar")]
        static = {p.name:night.sha(p) for p in paths}
        static["boundaries"] = planet.NE_SHA256
        if static != static_inputs(inputs):
            raise ValueError("Снимок и статические слои не совпадают")
        overrides = read(ROOT / "data-reference/subbasin-rivers.json")
        if not args.rebuild and current(WORK, inputs) and read(root/"current.json")["overrides"] == overrides:
            print("Используется готовый справочник", current(WORK, inputs))
            return
        with tempfile.TemporaryDirectory(dir=root) as tmp:
            folder = Path(tmp) / "data"
            shutil.copytree(base / "masks", folder / "masks")
            print("Строю справочник, определяю общие границы и реки", flush=True)
            populate(folder, paths, base, overrides)
            version = uuid.uuid4().hex
            ref = dict(version=version, static=static, overrides=overrides, reference=inputs["osm"])
            save(folder / "source.json", ref)
            folder.rename(root/version)
            save(root / "current.json", ref)
            print("Готово", root/version)


if __name__ == "__main__":
    main()
