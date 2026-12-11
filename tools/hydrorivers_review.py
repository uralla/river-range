#!/usr/bin/env python3
"""Read-only directed reference checks near explicitly selected anchors."""
import argparse
from collections import defaultdict, deque
from contextlib import closing
import json
import math
import os
from pathlib import Path
import sqlite3
import tempfile

from osgeo import ogr, osr


def open_layer(path, name=None):
    db = ogr.Open(str(path), 0)
    if db is None or (not name and db.GetLayerCount() != 1):
        raise ValueError(f"Нужен читаемый однослойный файл: {path}")
    layer = db.GetLayerByName(name) if name else db.GetLayer()
    if layer is None:
        raise ValueError(f"Не найден слой {name}: {path}")
    return db, layer


def require(layer, required):
    names = {f.GetName() for f in layer.schema}
    if not set(required) <= names:
        raise ValueError(f"В слое {layer.GetName()} нет полей: {sorted(set(required)-names)}")


def crs(epsg):
    ref = osr.SpatialReference()
    ref.ImportFromEPSG(epsg)
    ref.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    return ref


def candidates(layer, point, radius, fields, key, *, way=None):
    lon, lat = point
    geo = crs(4326)
    source = layer.GetSpatialRef()
    if source is None:
        raise ValueError(f"Система координат не определена: {layer.GetName()}")
    source.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    metre = osr.SpatialReference()
    metre.ImportFromProj4(f"+proj=aeqd +lat_0={lat} +lon_0={lon} +datum=WGS84 +units=m +no_defs")
    metre.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    transform = osr.CoordinateTransformation(source, metre)
    to_source = osr.CoordinateTransformation(geo, source)
    dy = radius/108000
    dx = dy/max(.05, math.cos(math.radians(lat)))
    box = to_source.TransformBounds(lon-dx, lat-dy, lon+dx, lat+dy, 21)
    p = ogr.CreateGeometryFromWkt("POINT (0 0)")
    found = {}
    layer.SetSpatialFilterRect(*box)
    try:
        for f in layer:
            if way is not None and str(f["osm_id"]) != str(way):
                continue
            if key == "FID" and f["waterway"] != "river":
                continue
            shape = f.GetGeometryRef()
            if shape is None or shape.IsEmpty():
                continue
            g = shape.Clone()
            g.Transform(transform)
            d = g.Distance(p)
            if not 0 <= d <= radius:
                continue
            ident = f.GetFID() if key == "FID" else f[key]
            if ident in found:
                raise ValueError(f"Повтор идентификатора {ident} в {layer.GetName()}")
            found[ident] = {"id":ident, "distance_m":round(d, 1),
                            **{k:f[k] for k in fields}}
    finally:
        layer.SetSpatialFilter(None)
    rows = sorted(found.values(), key=lambda a: (a["distance_m"],a["id"]))
    # Nearby alternatives are deliberately left unresolved, never chosen by rank.
    margin = 180 if key == "HYRIV_ID" else 45
    if not rows:
        status = "not_covered"
    elif len(rows) > 1 and rows[1]["distance_m"]-rows[0]["distance_m"] < margin:
        status = "ambiguous"
    else:
        status = "matched"
    return {"status":status, "candidates":rows[:3]}


def reference_graph(layer):
    ignored = [f.GetName() for f in layer.schema if f.GetName() not in ("HYRIV_ID","NEXT_DOWN")]
    layer.SetIgnoredFields(ignored + ["OGR_GEOMETRY"])
    graph = {}
    try:
        for f in layer:
            ident, nxt = f["HYRIV_ID"], f["NEXT_DOWN"]
            if ident is None or nxt is None or ident in graph:
                raise ValueError("Повтор или пропуск HYRIV_ID/NEXT_DOWN")
            graph[ident] = nxt
    finally:
        layer.SetIgnoredFields([])
        layer.ResetReading()
    return graph


def graph_path(graph, a, b, limit=1200):
    seen = set()
    for _ in range(limit):
        if a == b:
            return "connected"
        if not a:
            return "outlet"
        if a in seen:
            return "cycle"
        if a not in graph:
            return "source_boundary"
        seen.add(a)
        a = graph[a]
    return "limit"


def osm_graph(path):
    out = defaultdict(list)
    uri = path.resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        for a,b in db.execute("SELECT node_from,node_to FROM osm_segments WHERE waterway='river'"):
            if a is not None and b is not None:
                out[a].append(b)
    return out


def osm_path(graph, a, b, limit=20000):
    queue = deque([a])
    visited = {a}
    while queue:
        node = queue.popleft()
        if node == b:
            return "connected"
        for nxt in graph.get(node, ()):
            if nxt not in visited:
                visited.add(nxt)
                if len(visited) > limit:
                    return "limit"
                queue.append(nxt)
    return "not_joined_in_input"


def pair(a, b, path, *, osm=False):
    if any(x["status"] != "matched" for x in (a,b)):
        return "unresolved"
    one,two = a["candidates"][0], b["candidates"][0]
    if one["id"] == two["id"]:
        return "same_reach_unresolved"
    if osm:
        forward = path(one["node_to"],two["node_from"])
        reverse = path(two["node_to"],one["node_from"])
        if forward == reverse == "connected":
            return "cycle_or_bidirectional"
    else:
        forward = path(one["id"],two["id"])
        reverse = path(two["id"],one["id"])
    if forward == "connected":
        return "connected"
    if reverse == "connected" and forward != "limit":
        return "reverse"
    return forward


def points(row):
    for name in ("up","down"):
        p = row[name]
        if (not isinstance(p,list) or len(p) != 2 or not all(isinstance(v,(int,float)) and math.isfinite(v) for v in p)
            or not (-179.8 < p[0] < 179.8 and -80 < p[1] < 80)):
            raise ValueError(f"Некорректная точка {name}: {p}")
    return row["up"],row["down"]


def run(hydro, catalog, ranked=None):
    rows = json.loads(catalog.read_text(encoding="utf-8"))
    if not isinstance(rows,list) or not 1 <= len(rows) <= 10:
        raise ValueError("В списке должно быть от 1 до 10 контрольных пар")
    hdb, h = open_layer(hydro)
    hf = ("NEXT_DOWN","UPLAND_SKM","ORD_STRA")
    require(h,("HYRIV_ID",*hf))
    hg = reference_graph(h)
    if ranked:
        odb, o = open_layer(ranked,"osm_segments")
        of = ("osm_id","name","waterway","node_from","node_to","rank_status",
              "river_index","upstream_unique_km")
        require(o,of)
        # A dissolved whole-catchment run has no subbasin membership column.
        if any(f.GetName() == "basin_id" for f in o.schema):
            of += ("basin_id",)
        og = osm_graph(ranked)
    features = []
    for row in rows:
        print(f"Проверяю: {row['name']}",flush=True)
        a,b = points(row)
        ha,hb = [candidates(h,p,1200,hf,"HYRIV_ID") for p in (a,b)]
        ref = pair(ha,hb,lambda a,b:graph_path(hg,a,b))
        props = {"name":row["name"],"reference_path":ref,"reference_up":ha,"reference_down":hb,"osm_path":"not_checked"}
        if ranked:
            oa,ob = [candidates(o,p,450,of,"FID",way=row.get(k)) for p,k in ((a,"up_way"),(b,"down_way"))]
            current = pair(oa,ob,lambda a,b:osm_path(og,a,b),osm=True)
            props.update(osm_path=current,osm_up=oa,osm_down=ob,
                         review=ref in ("connected","reverse") and current in ("connected","reverse","not_joined_in_input") and ref!=current)
        features.append({"type":"Feature","geometry":{"type":"MultiPoint","coordinates":[a,b]},"properties":props})
    return {"type":"FeatureCollection","reference":"HydroRIVERS v1 · HydroSHEDS © WWF", "features":features}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--hydro",required=True,type=Path,help="Локальный исходный HydroRIVERS Europe v1")
    p.add_argument("--controls",required=True,type=Path,help="JSON с 1–10 парами координат")
    p.add_argument("--ranked",type=Path,help="Слой osm_segments из расчёта по OSM")
    p.add_argument("--output",required=True,type=Path)
    a = p.parse_args()
    ogr.UseExceptions()
    osr.UseExceptions()
    try:
        report = run(a.hydro,a.controls,a.ranked)
        with tempfile.NamedTemporaryFile(mode="w",dir=a.output.parent,encoding="utf-8") as f:
            json.dump(report,f,ensure_ascii=False,allow_nan=False,indent=2)
            f.write("\n")
            f.flush()
            os.link(f.name,a.output)
        for item in report["features"]:
            r=item["properties"]
            print(f"{r['name']}: HydroRIVERS={r['reference_path']}; OSM={r['osm_path']}")
    except (OSError,ValueError,RuntimeError,KeyError,sqlite3.Error) as e:
        p.exit(1,f"Сверка остановлена: {e}\n")


if __name__ == "__main__":
    main()
