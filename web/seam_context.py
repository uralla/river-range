"""Join display groups only at verified river crossings on the date line."""
from collections import defaultdict
from contextlib import closing
import json
import sqlite3

from osgeo import ogr


def verify(report, http):
    release = json.loads((http / "current.json").read_text())["release"]
    folder = http / "downloads" / release
    if report["review"] or not report["links"]:
        raise ValueError("Требуется однозначный отчёт о стыках")
    nodes = defaultdict(list)
    for key in report["basins"]:
        path = folder / f"{int(key)}.gpkg"
        with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro", uri=True)) as db:
            for a,b,way,rank in db.execute(
                    "SELECT node_from,node_to,osm_id,river_index FROM osm_segments WHERE waterway='river'"):
                nodes[key,a,"out"].append((str(way),rank))
                nodes[key,b,"in"].append((str(way),rank))
    for link in report["links"]:
        ranks = []
        for side, direction in (("upstream","in"),("downstream","out")):
            rows = nodes[(*link[side],direction)]
            if not rows or sorted({w for w,r in rows if w not in ("None","")}) != link[side+"_ways"]:
                raise ValueError(f"Стык не совпал с выпуском {release}: {link}")
            ranks.append([r for w,r in rows])
        if max(ranks[0]) > min(ranks[1]):
            raise ValueError(f"Падение ранга на 180°: {link}")
    print("Проверена непрерывность рангов", release, len(report["links"]), flush=True)


def segments(shape):
    if shape.IsEmpty():
        return
    if shape.GetGeometryName() == "LINESTRING":
        points = shape.GetPoints()
        for a,b in zip(points,points[1:]):
            if a[0] == b[0] and abs(a[0]) == 180 and a[1] != b[1]:
                yield a[0], min(a[1],b[1]), max(a[1],b[1])
    else:
        for part in shape:
            yield from segments(part)


def groups(intervals, latitudes):
    parent = {}
    def root(k):
        while k != parent.setdefault(k,k):
            k = parent[k]
        return k
    missing = []
    for y in sorted(set(latitudes)):
        sides = [{k for k,x,a,b in intervals if x == side and a <= y <= b}
                 for side in (-180,180)]
        if any(len(s)!=1 for s in sides):
            missing.append(y)
            continue
        a,b = sorted(root(next(iter(s))) for s in sides)
        parent[b] = a
    if missing:
        raise ValueError(f"Нет единственной пары полигонов на 180°: {missing}")
    return {k:root(k) for k in parent}


def meridian(x,a,b):
    line = ogr.Geometry(ogr.wkbLineString)
    line.AddPoint_2D(x,a)
    line.AddPoint_2D(x,b)
    return line


def stitch(db, layer, mode, links, graph, color_neighbors):
    layer.ResetReading()
    edges = []
    for f in layer:
        left,right,_,_ = f.GetGeometryRef().GetEnvelope()
        if left > -180 and right < 180:
            continue
        key = f["id"]
        edges.extend((key,x,a,b) for x,a,b in segments(f.GetGeometryRef().Boundary()))
    aliases = groups(edges,[link["lat"] for link in links])
    group = lambda k: aliases.get(k,k)
    neighbors = defaultdict(set)
    for k,others in graph.items():
        neighbors[group(k)].update(group(n) for n in others if group(k)!=group(n))
    cuts = defaultdict(list)
    for k,x,a,b in edges:
        for n,z,c,d in edges:
            if x != -z or min(b,d)<=max(a,c):
                continue
            if group(k)!=group(n):
                neighbors[group(k)].add(group(n))
            elif k in aliases:
                cuts[k].append(meridian(x,max(a,c),min(b,d)))
    if not cuts:
        raise ValueError(f"Нет совпадающих границ {mode}")
    colors = color_neighbors(neighbors)
    line = db.CreateLayer(mode+"_border",layer.GetSpatialRef(),ogr.wkbMultiLineString)
    layer.CreateField(ogr.FieldDefn("seam",ogr.OFTInteger))
    layer.ResetReading()
    fids = [f.GetFID() for f in layer]
    layer.StartTransaction()
    for fid in fids:
        f = layer.GetFeature(fid)
        k = f["id"]
        f["tone"] = colors[group(k)]
        if k in cuts:
            f["seam"] = 1
            shape = f.GetGeometryRef().Boundary()
            remove = ogr.Geometry(ogr.wkbMultiLineString)
            for cut in cuts[k]:
                remove.AddGeometry(cut)
            border = ogr.Feature(line.GetLayerDefn())
            border.SetGeometry(ogr.ForceToMultiLineString(shape.Difference(remove)))
            line.CreateFeature(border)
        layer.SetFeature(f)
    layer.CommitTransaction()
    print(mode, "фрагментов",len(cuts), "групп",len(set(aliases.values())),flush=True)
    return aliases


def main():
    import argparse
    from pathlib import Path
    from publish_qa_context import publish
    from tempfile import NamedTemporaryFile

    parser = argparse.ArgumentParser()
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    work = Path(__file__).resolve().parents[2] / "work"
    static = work / "data/basins"
    static.mkdir(exist_ok=True, parents=True)
    saved = static / "antimeridian-context.json"
    report = json.loads((args.report or saved).read_text())
    http = (work / "current/http").resolve(strict=True)
    ogr.UseExceptions()
    verify(report, http)
    macro = work / "processing/russia/large-basins.gpkg"
    sub = [work / f"data/static/hydrobasins-{region}-lev08-valid.gpkg"
           for region in ("eu","si","as","ar")]
    if not json.loads((http/"current.json").read_text()).get("basin_clip"):
        raise ValueError("Не найден выпуск бассейнов")
    publish(http, macro, sub, work / "places-cache", seam=report)
    with NamedTemporaryFile("w", dir=static, delete=False) as f:
        json.dump(report, f, indent=2)
    Path(f.name).replace(saved)
    print("Справочник",saved, "Контекст", (http/"qa-context.json").read_text())


if __name__ == "__main__":
    main()
