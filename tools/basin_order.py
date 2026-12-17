"""Compact, display-only basin outlines. No edits to the ranking masks."""
import argparse
import json
from pathlib import Path
import tempfile
from osgeo import ogr


def encode(ring):
    result = []
    x = y = 0
    for lon, lat in ring.GetPoints(2):
        a,b = round(lon*100000), round(lat*100000)
        result.extend((a-x,b-y))
        x,y = a,b
    return result


def polygons(shape):
    kind = shape.GetGeometryName()
    if kind == "POLYGON" and not shape.IsEmpty():
        yield [encode(shape.GetGeometryRef(i)) for i in range(shape.GetGeometryCount())]
    elif kind in ("MULTIPOLYGON","GEOMETRYCOLLECTION"):
        for i in range(shape.GetGeometryCount()):
            yield from polygons(shape.GetGeometryRef(i))


def publish(http, meta, masks):
    rings = {}
    for entry in meta["basins"]:
        key = str(entry["id"])
        if not key.isdecimal():
            raise ValueError(key)
        path = masks / (key+".geojson")
        data = json.loads(path.read_text())
        shape = ogr.CreateGeometryFromJson(json.dumps(data["features"][0]["geometry"]))
        if not shape.IsValid():
            shape = shape.MakeValid()
        simplified = shape.SimplifyPreserveTopology(0.002)
        rings[key] = list(polygons(simplified))
        if not rings[key]:
            raise ValueError(f"Нет контуров бассейна {key}")
    dest = http/"basin-overlay.json"
    with tempfile.TemporaryDirectory(dir=http.parent) as tmp:
        stage = Path(tmp)/dest.name
        stage.write_text(json.dumps(dict(release=meta["release"],rings=rings),separators=(",",":")))
        stage.replace(dest)
    print("Контуры для сортировки",len(rings),dest.stat().st_size,"байт")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root",type=Path,required=True)
    parser.add_argument("--masks",type=Path)
    args = parser.parse_args()
    ogr.UseExceptions()
    http = args.root.resolve(strict=True)
    meta = json.loads((http/"current.json").read_text())
    if meta.get("basins"):
        work = Path(__file__).resolve().parents[2]/"work"
        catalog = work/"data/basins"
        masks = args.masks
        if not masks and meta.get("subbasinCatalog"):
            masks = catalog/meta["subbasinCatalog"]/"masks"
        if not masks and (catalog/"current.json").exists():
            masks = catalog/json.loads((catalog/"current.json").read_text())["version"]/"masks"
        if not masks or not masks.is_dir():
            masks = work/"national/261207/masks"
        publish(http,meta,masks)
