#!/usr/bin/env python3
"""Dissolve a single HydroBASINS catchment and clip original waterways for a coarse run."""
import argparse
from collections import defaultdict, deque
from pathlib import Path
import subprocess

from osgeo import ogr
from display_basins import ANCHORS


def collect_upstream(next_down, outlet):
    upstream = defaultdict(list)
    for basin, lower in next_down.items():
        upstream[lower].append(basin)
    if outlet not in next_down:
        raise ValueError(f"В слое нет выходного суббассейна {outlet}")
    result, todo = set(), deque([outlet])
    while todo:
        key = todo.popleft()
        if key not in result:
            result.add(key)
            todo.extend(upstream[key])
    return result


def prepare(hydro, water, root, group, outlet_override=None):
    ogr.UseExceptions()
    source = ogr.Open(str(hydro), 0)
    if source is None or source.GetLayerCount() != 1:
        raise ValueError("Нужен однослойный HydroBASINS уровня 08")
    layer = source.GetLayer(0)
    fields = {f.GetName() for f in layer.schema}
    if not {"HYBAS_ID", "NEXT_DOWN"} <= fields or layer.GetSpatialRef() is None:
        raise ValueError("Нужны HYBAS_ID, NEXT_DOWN и система координат")
    raw = ogr.Open(str(water), 0)
    water_layer = raw.GetLayerByName("waterways") if raw else None
    if (layer.GetSpatialRef().GetAuthorityCode(None) != "4326" or water_layer is None or
            water_layer.GetSpatialRef() is None or
            water_layer.GetSpatialRef().GetAuthorityCode(None) != "4326"):
        raise ValueError("Слой HydroBASINS и исходный waterways должны быть в EPSG:4326")
    next_down = {int(f["HYBAS_ID"]): int(f["NEXT_DOWN"]) for f in layer}
    if outlet_override is None and not set(ANCHORS.values()) <= next_down.keys():
        raise ValueError("Не совпадают контрольные ID HydroBASINS Europe v1c level 08")
    outlet = ANCHORS[group] if outlet_override is None else outlet_override
    members = collect_upstream(next_down, outlet)
    geoms = ogr.Geometry(ogr.wkbMultiPolygon)
    layer.ResetReading()
    for f in layer:
        if int(f["HYBAS_ID"]) not in members:
            continue
        geom = f.GetGeometryRef()
        if ogr.GT_Flatten(geom.GetGeometryType()) == ogr.wkbPolygon:
            geoms.AddGeometry(geom)
        else:
            for i in range(geom.GetGeometryCount()):
                geoms.AddGeometry(geom.GetGeometryRef(i))
    merged = geoms.UnionCascaded()
    if merged is None or merged.IsEmpty() or not merged.IsValid():
        raise ValueError("Водосбор не удалось объединить в корректный полигон")
    root.mkdir(exist_ok=False)
    boundary = root / "catchment.gpkg"
    output = ogr.GetDriverByName("GPKG").CreateDataSource(str(boundary))
    mask = output.CreateLayer("catchment", layer.GetSpatialRef(), ogr.wkbMultiPolygon)
    record = ogr.Feature(mask.GetLayerDefn())
    record.SetGeometry(ogr.ForceToMultiPolygon(merged))
    mask.CreateFeature(record)
    xmin, xmax, ymin, ymax = merged.GetEnvelope()
    output = None
    clipped = root / "raw-waterways.gpkg"
    subprocess.run(["ogr2ogr", "-f", "GPKG", str(clipped), str(water), "waterways",
                    "-spat", str(xmin), str(ymin), str(xmax), str(ymax), "-clipsrc", str(boundary), "-nln", "waterways", "-nlt", "MULTILINESTRING"], check=True)
    opened = ogr.Open(str(clipped), 0)
    if opened.GetLayerByName("waterways").GetFeatureCount() < 1:
        raise ValueError("Нет исходных линий внутри выбранного бассейна")
    print(f"{group}: {len(members)} суббассейнов, {opened.GetLayerByName('waterways').GetFeatureCount()} исходных линий")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("hydrobasins", type=Path)
    parser.add_argument("waterways", type=Path)
    parser.add_argument("output", type=Path, help="Новый каталог результатов")
    parser.add_argument("--group", choices=ANCHORS, default="belaya")
    args = parser.parse_args()
    try:
        prepare(args.hydrobasins, args.waterways, args.output, args.group)
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as err:
        parser.exit(1, f"Подготовка остановлена: {err}\n")


if __name__ == "__main__":
    main()
