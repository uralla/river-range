#!/usr/bin/env python3
"""Dissolve HydroBASINS Level 08 by terminal NEXT_DOWN catchment."""
from argparse import ArgumentParser
from collections import defaultdict
import json
from pathlib import Path
import tempfile

from osgeo import ogr, osr


def roots(network):
    """Resolve terminals across input files; never treat an unknown ID as a mouth."""
    result = {}
    for seed in network:
        path, seen = [], set()
        current = seed
        while current not in result:
            if current in seen or current not in network:
                raise ValueError(f"Цикл или отсутствующий NEXT_DOWN от {seed}: {current}")
            path.append(current)
            seen.add(current)
            lower = network[current]
            if not lower:
                result[current] = current
                break
            current = lower
        root = result[current]
        result.update((node, root) for node in path)
    return result


def group(paths):
    network, rows, layers = {}, {}, []
    for path in paths:
        db = ogr.Open(str(path), 0)
        if db is None or db.GetLayerCount() != 1:
            raise ValueError(f"Нужен однослойный файл HydroBASINS: {path}")
        layer = db.GetLayer(0)
        if not {"HYBAS_ID", "NEXT_DOWN"} <= {f.GetName() for f in layer.schema}:
            raise ValueError(f"Нет HYBAS_ID или NEXT_DOWN: {path}")
        srs = layer.GetSpatialRef()
        if not srs or srs.GetAuthorityCode(None) != "4326":
            raise ValueError(f"Ожидается EPSG:4326: {path}")
        index = len(layers)
        layers.append((db, layer))
        for f in layer:
            node = int(f["HYBAS_ID"])
            if node <= 0 or node in network or f["NEXT_DOWN"] is None:
                raise ValueError(f"Дублирующийся или неполный суббассейн {node}: {path}")
            network[node] = int(f["NEXT_DOWN"])
            rows[node] = (index, f.GetFID())
    by_root = defaultdict(list)
    for node, root in roots(network).items():
        by_root[root].append(rows[node])
    return layers, by_root


def polygon_parts(shape):
    kind = ogr.GT_Flatten(shape.GetGeometryType())
    if kind == ogr.wkbPolygon:
        yield shape
    elif kind == ogr.wkbMultiPolygon:
        for i in range(shape.GetGeometryCount()):
            yield shape.GetGeometryRef(i)
    else:
        raise ValueError(f"Не полигональная геометрия: {shape.GetGeometryName()}")


def build(paths, output):
    if output.exists():
        raise ValueError(f"Файл уже существует: {output}")
    layers, groups = group(paths)
    if not groups:
        raise ValueError("Нет водосборов")
    srs = osr.SpatialReference()
    srs.ImportFromEPSG(4326)
    with tempfile.TemporaryDirectory(prefix=".large-basins-", dir=output.parent) as stage:
        dst = Path(stage) / "basins.gpkg"
        db = ogr.GetDriverByName("GPKG").CreateDataSource(str(dst))
        layer = db.CreateLayer("large_basins", srs, ogr.wkbMultiPolygon)
        layer.CreateField(ogr.FieldDefn("HYBAS_ID", ogr.OFTInteger64))
        layer.CreateField(ogr.FieldDefn("l08_count", ogr.OFTInteger))
        layer.StartTransaction()
        for i, (root, members) in enumerate(sorted(groups.items()), 1):
            geom = ogr.Geometry(ogr.wkbMultiPolygon)
            for index, fid in members:
                f = layers[index][1].GetFeature(fid)
                shape = f.GetGeometryRef()
                if shape is None or shape.IsEmpty():
                    raise ValueError(f"Пустой полигон: выход {root}, FID {fid}")
                for part in polygon_parts(shape):
                    geom.AddGeometry(part)
            # Union removes the inner L08 boundaries without moving vertices by snapping.
            merged = geom.UnionCascaded() if geom.GetGeometryCount() > 1 else geom
            if merged is None or merged.IsEmpty() or not merged.IsValid():
                raise ValueError(f"Не удалось корректно объединить водосбор {root}")
            feature = ogr.Feature(layer.GetLayerDefn())
            feature.SetField("HYBAS_ID", root)
            feature.SetField("l08_count", len(members))
            feature.SetGeometry(ogr.ForceToMultiPolygon(merged))
            layer.CreateFeature(feature)
            if i % 100 == 0:
                print(f"Крупных водосборов: {i}/{len(groups)}", flush=True)
        layer.CommitTransaction()
        feature = layer = db = None
        # Link fails if a concurrent run has already published the same path.
        output.hardlink_to(dst)
    return {"large_basins": len(groups), "subbasins": sum(map(len, groups.values())),
            "largest_subbasin_count": max(map(len, groups.values()))}


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("hydro", nargs="+", type=Path)
    args = parser.parse_args()
    ogr.UseExceptions()
    try:
        stats = build(args.hydro, args.output)
        print(json.dumps(stats))
        print(f"Границы крупных водосборов: {args.output}")
    except (OSError, ValueError, RuntimeError) as err:
        parser.exit(1, f"Подготовка границ остановлена: {err}\n")


if __name__ == "__main__":
    main()
