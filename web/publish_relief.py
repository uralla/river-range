#!/usr/bin/env python3
"""Publish a small, subdued local DEM hillshade for the Inzer pilot."""
import argparse
import hashlib
import json
from pathlib import Path
import tempfile

import numpy as np
from osgeo import gdal, osr

BOUNDS = (57.13, 54.08, 57.96, 54.71)
MAX_ALPHA = 54
CREDIT = """produced using Copernicus WorldDEM-30 © DLR e.V. 2010-2014 and © Airbus Defence and Space GmbH 2014-2018 provided under COPERNICUS by the European Union and ESA; all rights reserved

Организации, отвечающие за программу Copernicus в силу закона или по поручению, не несут ответственности за использование Copernicus WorldDEM-30.

Источник: https://registry.opendata.aws/copernicus-dem/
Условия: https://dataspace.copernicus.eu/explore-data/data-collections/copernicus-contributing-missions/collections-description/COP-DEM
"""


def publish(source, root, attribution=None):
    root = root.resolve()
    if not (root / "current.json").is_file():
        raise ValueError("Нужен существующий каталог карты с current.json")
    dem = gdal.Open(str(source))
    if dem is None or dem.RasterCount != 1 or dem.GetSpatialRef() is None:
        raise ValueError("Нужен геопривязанный однослойный HGT или GeoTIFF")
    raster = gdal.Warp("", dem, format="MEM", dstSRS="EPSG:3857",
                      outputBoundsSRS="EPSG:4326", outputBounds=BOUNDS,
                      xRes=145, yRes=145, resampleAlg="bilinear",
                      outputType=gdal.GDT_Float32, dstNodata=-9999)
    z = raster.ReadAsArray()
    if np.count_nonzero(z == -9999) > .002 * z.size:
        raise ValueError("Входная модель не покрывает район пилота")
    hillshade = gdal.DEMProcessing("", raster, "hillshade", format="MEM",
                                 multiDirectional=True, computeEdges=True,
                                 zFactor=0.9, scale=1.65)
    pixels = hillshade.ReadAsArray()
    height, width = pixels.shape
    x = np.arange(width)
    y = np.arange(height)
    edges = np.minimum(np.minimum(x, width-1-x)[None,:],
                       np.minimum(y, height-1-y)[:,None])
    fade = np.clip(edges / 19, 0, 1)
    alpha = np.rint(MAX_ALPHA * np.clip((205.0-pixels)/135, 0, 1) * fade)
    alpha[(pixels == 0) | (z == -9999)] = 0

    image = gdal.GetDriverByName("MEM").Create("", width, height, 4, gdal.GDT_Byte)
    for i, (color, role) in enumerate(((26,gdal.GCI_RedBand), (50,gdal.GCI_GreenBand),
                                       (47,gdal.GCI_BlueBand)), 1):
        band = image.GetRasterBand(i)
        band.Fill(color)
        band.SetColorInterpretation(role)
    band = image.GetRasterBand(4)
    band.WriteArray(alpha.astype(np.uint8))
    band.SetColorInterpretation(gdal.GCI_AlphaBand)

    merc = osr.SpatialReference()
    merc.ImportFromEPSG(3857)
    wgs = osr.SpatialReference()
    wgs.ImportFromEPSG(4326)
    wgs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    tx = osr.CoordinateTransformation(merc, wgs)
    gt = raster.GetGeoTransform()
    corners = [gdal.ApplyGeoTransform(gt, i, j) for i, j in
               ((0,0), (width,0), (width,height), (0,height))]
    coords = [list(tx.TransformPoint(*xy)[:2]) for xy in corners]

    with tempfile.TemporaryDirectory(prefix=".relief-", dir=root.parent) as tmp:
        tmp = Path(tmp)
        png = tmp / "shade.png"
        ds = gdal.GetDriverByName("PNG").CreateCopy(str(png), image, options=["ZLEVEL=9"])
        ds = None
        name = "inzer-relief-" + hashlib.sha256(png.read_bytes()).hexdigest()[:16] + ".png"
        copernicus = source.name.startswith("Copernicus_DSM_COG_10_")
        label = "Copernicus DEM GLO-30" if copernicus else "DEM проекта OSM-Topo"
        if attribution:
            notice = attribution.read_text(encoding="utf-8")
        elif copernicus:
            notice = CREDIT
        else:
            notice = f"Подложка из локального DEM проекта OSM-Topo, ячейка {source.name}.\n"
            notice += "Формат HGT сам по себе не определяет поставщика высот.\n"
        meta = {"image": name, "coordinates": coords, "credit": label}
        (tmp / "relief.json").write_text(json.dumps(meta) + "\n", encoding="utf-8")
        (tmp / "relief-credit.txt").write_text(notice, encoding="utf-8")
        png.replace(root / name)
        (tmp / "relief-credit.txt").replace(root / "relief-credit.txt")
        (tmp / "relief.json").replace(root / "relief.json")
    print(f"Рельеф Инзера: {width}×{height}, {(root / name).stat().st_size/1024:.0f} КиБ")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dem", type=Path)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--credit", type=Path, help="Текст атрибуции исходного DEM")
    args = parser.parse_args()
    gdal.UseExceptions()
    try:
        publish(args.dem, args.root, args.credit)
    except (OSError, RuntimeError, ValueError) as err:
        parser.exit(1, f"Подложка не обновлена: {err}\n")


if __name__ == "__main__":
    main()
