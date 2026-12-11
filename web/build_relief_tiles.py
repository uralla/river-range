#!/usr/bin/env python3
"""Build a sparse, same-origin hillshade pyramid from the local Garmin HGT tree."""
import argparse
from collections import defaultdict
import fcntl
import json
from math import asinh, ceil, floor, pi, radians, tan
import os
from pathlib import Path
import re
import stat
import tempfile

import numpy as np
from osgeo import gdal, ogr

from publish_relief import MAX_ALPHA

TILE = 256
BLOCK = 4
HALO = 6
WORLD = 20037508.342789244
MAX_LAT = 85.0511287798066
HGT = re.compile(r"([NS])(\d{2})([EW])(\d{3})\.hgt", re.I)
SLUG = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
NODATA = -9999
CREDIT = ("Подложка из локального DEM проекта OSM-Topo. Статический рельеф, "
          "а не данные ранжирования рек. Поставщик высот зависит от исходного набора HGT.\n")


def inventory(root):
    if not root.is_dir():
        raise ValueError(f"Нет каталога DEM: {root}")
    cells = {}
    for folder, dirs, names in os.walk(root, followlinks=False):
        for name in names:
            m = HGT.fullmatch(name)
            if not m:
                continue
            ns, lat, ew, lon = m.groups()
            cell = (int(lon) * (-1 if ew.upper() == "W" else 1),
                    int(lat) * (-1 if ns.upper() == "S" else 1))
            if not (-180 <= cell[0] < 180 and -85 <= cell[1] < 85):
                continue
            path = Path(folder) / name
            if path.stat().st_size not in (2*1201**2, 2*3601**2):
                continue
            prior = cells.get(cell)
            # Prefer the nearest apparent source over deeper copies/subsets.
            if prior is None or (len(path.parts), str(path)) < (len(prior.parts), str(prior)):
                cells[cell] = path
    if not cells:
        raise ValueError("В DEM не найдены стандартные квадратные файлы HGT")
    return cells


def intersects_box(a, b):
    return min(a[2], b[2]) > max(a[0], b[0]) and min(a[3], b[3]) > max(a[1], b[1])


def coverage(stock, raw, bbox):
    ds = ogr.Open(str(raw), 0)
    layer = ds.GetLayerByName("waterways") if ds else None
    if layer is None or layer.GetSpatialRef() is None or layer.GetSpatialRef().GetAuthorityCode(None) != "4326":
        raise ValueError("Нужен исходный GeoPackage, слой waterways в EPSG:4326")
    hits = set()
    for x, y in sorted(stock):
        if bbox and not intersects_box((x,y,x+1,y+1), bbox):
            continue
        layer.SetSpatialFilterRect(x, y, x+1, y+1)
        for f in layer:
            geom = f.GetGeometryRef()
            if geom:
                west, east, _, _ = geom.GetEnvelope()
                if east - west < 180:  # no false neighbours from a date-line envelope
                    hits.add((x,y))
                    break
    if not hits:
        raise ValueError("Ни одна ячейка DEM не пересекается с сетью рек")
    # Use one-cell DEM padding around covered cells, including across 180°.
    padded = {((x+dx+180)%360-180,y+dy) for x,y in hits
              for dx in (-1,0,1) for dy in (-1,0,1)}
    usable = padded & stock.keys()
    rendered = {c for c in usable if not bbox or intersects_box((*c,c[0]+1,c[1]+1), bbox)}
    return hits, usable, rendered


def tiles_for(box, z):
    n = 1 << z
    w, s, e, top = box
    def x(lon):
        return (lon+180)/360*n

    def y(lat):
        phi = radians(max(-MAX_LAT, min(MAX_LAT, lat)))
        return (1-asinh(tan(phi))/pi)/2*n

    return {(a,b) for a in range(max(0, floor(x(w))), min(n, ceil(x(e))))
            for b in range(max(0, floor(y(top))), min(n, ceil(y(s))))}


def palette():
    colors = gdal.ColorTable()
    for alpha in range(256):
        colors.SetColorEntry(alpha, (26,50,47,alpha))
    return colors


def write_tile(path, pixels, colors):
    path.parent.mkdir(parents=True, exist_ok=True)
    ds = gdal.GetDriverByName("MEM").Create("", TILE, TILE, 1, gdal.GDT_Byte)
    band = ds.GetRasterBand(1)
    band.SetColorTable(colors)
    band.SetColorInterpretation(gdal.GCI_PaletteIndex)
    band.WriteArray(pixels)
    out = gdal.GetDriverByName("PNG").CreateCopy(str(path), ds, options=["ZLEVEL=6"])
    if out is None:
        raise RuntimeError(f"Не записан тайл {path}")
    out = None


def render(vrt, release_dir, z, todo):
    groups = defaultdict(list)
    for x,y in todo:
        groups[x//BLOCK*BLOCK, y//BLOCK*BLOCK].append((x,y))
    pixel = 2*WORLD / ((1 << z)*TILE)
    dim = BLOCK*TILE + 2*HALO
    colors = palette()
    written = 0
    for i, ((x0,y0), tiles) in enumerate(sorted(groups.items()), 1):
        left = -WORLD + (x0*TILE - HALO)*pixel
        upper = WORLD - (y0*TILE - HALO)*pixel
        bounds = (left, upper-dim*pixel, left+dim*pixel, upper)
        data = gdal.Warp("", vrt, format="MEM", dstSRS="EPSG:3857",
                         outputBounds=bounds, width=dim, height=dim,
                         resampleAlg="bilinear", errorThreshold=0,
                         outputType=gdal.GDT_Float32, dstNodata=NODATA)
        heights = data.ReadAsArray()
        if np.any(heights != NODATA):
            shade = gdal.DEMProcessing("", data, "hillshade", format="MEM",
                        multiDirectional=True, computeEdges=True, zFactor=.9, scale=1.65)
            pix = shade.ReadAsArray()
            alpha = np.rint(MAX_ALPHA*np.clip((205.0-pix)/135, 0, 1)).astype(np.uint8)
            alpha[(pix == 0) | (heights == NODATA)] = 0
            for x,y in tiles:
                row, col = (y-y0)*TILE+HALO, (x-x0)*TILE+HALO
                area = alpha[row:row+TILE, col:col+TILE]
                if not area.any():
                    continue
                write_tile(release_dir / str(z) / str(x) / (str(y)+".png"), area, colors)
                written += 1
        if i % 25 == 0 or i == len(groups):
            print(f"z{z}: блоки {i}/{len(groups)}, сохранено {written} тайлов", flush=True)
    return written


def build(args):
    if not SLUG.fullmatch(args.release) or not 8 <= args.minzoom <= args.maxzoom <= 10:
        raise ValueError("Ожидается имя выпуска и диапазон зумов 8–10")
    if args.bbox:
        w,s,e,n = args.bbox
        if not (-180 <= w < e <= 180 and -MAX_LAT <= s < n <= MAX_LAT):
            raise ValueError("Ожидается прямоугольник West South East North")
    stock = inventory(args.dem_dir)
    print(f"Найдено локальных HGT-ячеек: {len(stock)}", flush=True)
    hits, usable, rendered = coverage(stock, args.waterways, args.bbox)
    print(f"Ячеек DEM с реками: {len(hits)}; с запасом: {len(usable)}", flush=True)
    out = args.output.resolve()
    out.mkdir(parents=True, exist_ok=False)
    layer_path = out / args.release
    layer_path.mkdir()
    with tempfile.TemporaryDirectory(prefix=".relief-vrt-", dir=out) as tmp:
        vrt = gdal.BuildVRT(str(Path(tmp)/"dem.vrt"), [str(stock[c]) for c in sorted(usable)],
                            VRTNodata=NODATA)
        if vrt is None:
            raise RuntimeError("Не удалось собрать VRT из локальных высот")
        counts = {}
        for z in range(args.minzoom,args.maxzoom+1):
            todo = set()
            for lon,lat in rendered:
                box = (lon,lat,lon+1,lat+1)
                if args.bbox:
                    w,s,e,n = args.bbox
                    box = (max(lon,w), max(lat,s), min(lon+1,e), min(lat+1,n))
                todo.update(tiles_for(box,z))
            counts[z] = render(vrt,layer_path,z,todo)
        vrt = None
    if not all(counts.values()):
        raise RuntimeError("Один из уровней не содержит рельефа; манифест не записан")
    manifest = {"release":args.release, "format":"png", "minzoom":args.minzoom,
                "maxzoom":args.maxzoom, "credit":"DEM проекта OSM-Topo",
                "tiles":counts, "dem_cells":len(hits),
                "bounds":[min(x for x,y in rendered), min(y for x,y in rendered),
                          max(x+1 for x,y in rendered), max(y+1 for x,y in rendered)]}
    if args.bbox:
        manifest["bounds"] = args.bbox
    notice = args.credit.read_text(encoding="utf-8") if args.credit else CREDIT
    (layer_path/"credit.txt").write_text(notice, encoding="utf-8")
    (out/"relief-tiles.json").write_text(json.dumps(manifest,ensure_ascii=False)+"\n", encoding="utf-8")
    print(f"ТАЙЛЫ РЕЛЬЕФА ГОТОВЫ: {out} | {sum(counts.values())} PNG")


def link_tiles(src, target, manifest):
    """Keep the original tiles; publish only regular files in the XYZ layout."""
    lo, hi = manifest["minzoom"], manifest["maxzoom"]
    if manifest.get("format") != "png" or not all(type(z) is int for z in (lo, hi)) or not 8 <= lo <= hi <= 10:
        raise ValueError("Ожидаются PNG-тайлы на зумах 8–10")
    def directory(path):
        if not stat.S_ISDIR(path.lstat().st_mode):
            raise ValueError(f"Необычный тип каталога тайлов: {path.name}")
    def link(source, destination):
        if not stat.S_ISREG(source.lstat().st_mode):
            raise ValueError(f"Необычный тип файла тайлов: {source.name}")
        os.link(source, destination)
    def coordinate(name, limit):
        return re.fullmatch(r"0|[1-9][0-9]{0,3}", name) and int(name) < limit

    directory(src)
    target.mkdir()
    link(src/"credit.txt", target/"credit.txt")
    counts = {str(z): 0 for z in range(lo, hi+1)}
    for z in src.iterdir():
        if z.name == "credit.txt":
            continue
        if z.name not in counts:
            raise ValueError(f"Неизвестный уровень тайлов: {z.name}")
        directory(z)
        (target/z.name).mkdir()
        limit = 1 << int(z.name)
        for x in z.iterdir():
            if not coordinate(x.name, limit):
                raise ValueError(f"Некорректная колонка тайлов z{z.name}: {x.name}")
            directory(x)
            (target/z.name/x.name).mkdir()
            for y in x.iterdir():
                if y.suffix != ".png" or not coordinate(y.stem, limit):
                    raise ValueError(f"Некорректное имя тайла: {y.name}")
                link(y, target/z.name/x.name/y.name)
                counts[z.name] += 1
        print(f"z{z.name}: подключено {counts[z.name]} тайлов", flush=True)
    if not all(counts.values()) or counts != manifest.get("tiles"):
        raise ValueError("Количество готовых файлов не совпало с манифестом.")


def publish(args):
    root, staged = args.root.resolve(), args.staged.resolve()
    if not (root/"current.json").is_file():
        raise ValueError("Нет существующей карты")
    manifest = json.loads((staged/"relief-tiles.json").read_text(encoding="utf-8"))
    slug = manifest["release"]
    if not SLUG.fullmatch(slug):
        raise ValueError("Некорректное имя выпуска")
    src, dest = staged/slug, root/"relief-tiles"/slug
    keep_source = getattr(args, "keep_source", False)
    with (root.parent/(root.name + ".build.lock")).open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        active = root/"relief-tiles.json"
        if keep_source and (dest/"credit.txt").is_file() and (src/"credit.txt").is_file() and \
                (dest/"credit.txt").samefile(src/"credit.txt") and active.is_file() and \
                json.loads(active.read_text(encoding="utf-8")) == manifest:
            print(f"Рельеф уже подключён: {slug}")
            return
        if dest.exists() or dest.is_symlink() or not (src/"credit.txt").is_file():
            raise ValueError("Нет готового слоя или такой выпуск уже выложен")
        if dest.parent.is_symlink():
            raise ValueError("Каталог relief-tiles не должен быть символьной ссылкой")
        dest.parent.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=".terrain-publish-", dir=root.parent) as tmp:
            tmp = Path(tmp)
            meta = tmp/"relief-tiles.json"
            meta.write_text(json.dumps(manifest,ensure_ascii=False)+"\n",encoding="utf-8")
            if keep_source:
                link_tiles(src, tmp/"tiles", manifest)
                (tmp/"tiles").rename(dest)
            else:
                src.rename(dest)
            meta.replace(active)
    print(f"Рельеф выложен: {slug}; выпуск рек не менялся")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    ops = parser.add_subparsers(required=True, dest="operation")
    a = ops.add_parser("build")
    a.add_argument("--dem-dir", type=Path, required=True)
    a.add_argument("--waterways", type=Path, required=True)
    a.add_argument("--output", type=Path, required=True)
    a.add_argument("--release", required=True)
    a.add_argument("--minzoom", type=int, default=8)
    a.add_argument("--maxzoom", type=int, default=10)
    a.add_argument("--bbox", nargs=4, type=float, metavar=("WEST","SOUTH","EAST","NORTH"))
    a.add_argument("--credit", type=Path)
    p = ops.add_parser("publish")
    p.add_argument("--root", type=Path, required=True)
    p.add_argument("--staged", type=Path, required=True)
    p.add_argument("--keep-source", action="store_true",
                   help="Оставить исходные тайлы, не копируя их содержимое (та же файловая система)")
    args = parser.parse_args()
    gdal.UseExceptions()
    ogr.UseExceptions()
    gdal.SetCacheMax(96*1024*1024)
    gdal.SetConfigOption("GDAL_MAX_DATASET_POOL_SIZE","48")
    gdal.SetConfigOption("GDAL_PAM_ENABLED","NO")
    try:
        (build if args.operation == "build" else publish)(args)
    except (OSError, ValueError, RuntimeError, KeyError) as err:
        parser.exit(1,f"Подготовка рельефа остановлена: {err}\n")


if __name__ == "__main__":
    main()
