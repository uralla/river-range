"""Small reproducible map for qa-context.cjs (provide existing MapLibre assets)."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import sys

from osgeo import ogr

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "web"))
import publish_qa_context as ctx


def basin_file(path, polygons):
    ds = ogr.GetDriverByName("GPKG").CreateDataSource(str(path))
    layer = ds.CreateLayer(path.stem, ctx.projection(), ogr.wkbPolygon)
    layer.CreateField(ogr.FieldDefn("HYBAS_ID", ogr.OFTInteger64))
    for ident, (w, s, e, n) in polygons:
        item = ogr.Feature(layer.GetLayerDefn())
        item["HYBAS_ID"] = ident
        item.SetGeometry(ogr.CreateGeometryFromWkt(f"POLYGON (({w} {s},{w} {n},{e} {n},{e} {s},{w} {s}))"))
        layer.CreateFeature(item)


def fixture(directory, assets):
    directory.mkdir()
    root = directory / "public"
    root.mkdir()
    shutil.copytree(assets, root / "assets")
    current = root / "current.json"
    current.write_text(json.dumps({
        "release": "coarse", "bounds": [-180, 41, 180, 81], "maxzoom": 12,
        "layers": {"main": 5}, "audit_kind": "rank-comparison", "audit_points": 0
    }))
    river = root / "river-tiles/coarse"
    river.mkdir(parents=True)
    (river / "audit.geojson").write_text('{"type":"FeatureCollection","features":[]}')
    before = hashlib.sha256(current.read_bytes()).digest()
    macro, sub = directory / "macro.gpkg", directory / "sub.gpkg"
    basin_file(macro, [(123, (55, 53, 57, 56)), (888, (-180, 65, -170, 68))])
    basin_file(sub, [(1231, (55, 53, 56, 56)), (1232, (56, 53, 57, 56)), (8881, (-180, 65, -170, 68))])
    ctx.load = lambda *a, **k: [
        ["Уфа", 56, 54.73, "major", 5, 1_000_000],
        ["Анадырь", 177.51, 64.73, "town", 8, 13_000],
        ["Чукотка (проверка)", -173, 66, "town", 8, 15_000],
        ["Посёлок", 56.2, 54.6, "village", 12, 20],
    ]
    ctx.publish(root, macro, [sub], directory / "cache")
    assert hashlib.sha256(current.read_bytes()).digest() == before
    assert {p.name for p in river.iterdir()} == {"audit.geojson"}
    print(root)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("directory", type=Path)
    cli.add_argument("assets", type=Path)
    args = cli.parse_args()
    ogr.UseExceptions()
    fixture(args.directory, args.assets)
