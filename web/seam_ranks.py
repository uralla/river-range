"""Read-only comparison of directed seam ends in downloads, display index and MVT."""
from collections import defaultdict
import json
import math

from osgeo import gdal, ogr
from isolation import line_parts
from lazy_tiles import Tiles

HALF = math.pi * 6378137


def read(path):
    return json.loads(path.read_text())


def endpoints(layer, x, source=False):
    for row in layer:
        if source and row["waterway"] != "river":
            continue
        for line in line_parts(row.GetGeometryRef()):
            if line.GetPointCount() < 2:
                continue
            for side,i in (("upstream",line.GetPointCount()-1),("downstream",0)):
                lon,lat = line.GetPoint(i)[:2]
                if lon == x:
                    yield side, lat, row


def evidence(http, report, release=None):
    release = release or read(http/"current.json")["release"]
    folder = http/"downloads"/release
    wanted = defaultdict(set)
    for link in report["links"]:
        for side in ("upstream","downstream"):
            basin,node = link[side]
            wanted[basin].add((side,node,link["lat"]))
    rows = defaultdict(list)
    extra = []
    for basin, expected in wanted.items():
        path = folder/f"{int(basin)}.gpkg"
        if not path.is_file():
            raise FileNotFoundError(path)
        src = ogr.Open(str(path))
        layer = src.GetLayerByName("osm_segments")
        for x in (-180,180):
            layer.SetSpatialFilterRect(x-.000001,-90,x+.000001,90)
            for side,y,f in endpoints(layer,x,True):
                node = f["node_to" if side=="upstream" else "node_from"]
                item = dict(basin=str(basin), way=str(f["osm_id"]), side=side,
                            x=x, lat=y, gpkg=f["river_index"])
                if (side,node,y) in expected:
                    rows[basin,side,node,y].append(item)
                else:
                    extra.append(item)
    pairs = []
    for link in report["links"]:
        pair = {}
        for side in ("upstream","downstream"):
            basin,node = link[side]
            items = rows[basin,side,node,link["lat"]]
            if not items or sorted({r["way"] for r in items if r["way"] not in ("None","")}) != link[side+"_ways"]:
                raise ValueError(f"Устарел отчёт о стыках: {link}")
            pair[side] = items
        if len({r["x"] for items in pair.values() for r in items}) != 2:
            raise ValueError(f"Стык на одной стороне: {link}")
        pairs.append(pair)
    return pairs,extra


def tile_rows(server, release, z, x, y):
    data,_ = server.get(release,z,x,y)
    if not data:
        return []
    path = f"/vsimem/seam-{z}-{x}-{y}.mvt"
    gdal.FileFromMemBuffer(path,data)
    try:
        ds = gdal.OpenEx(path,gdal.OF_VECTOR,allowed_drivers=["MVT"],
                         open_options=[f"X={x}",f"Y={y}",f"Z={z}","CLIP=NO"])
        layer = ds.GetLayerByName("main")
        if layer is None:
            return []
        result = []
        for f in layer:
            fields = f.items()
            for part in line_parts(f.GetGeometryRef()):
                if part.GetPointCount():
                    for i in (0,part.GetPointCount()-1):
                        result.append((part.GetPoint(i)[:2],fields))
        return result
    finally:
        ds = None
        gdal.Unlink(path)


def inspect(run, report, zooms=(9,12)):
    gdal.UseExceptions()
    ogr.UseExceptions()
    http = run/"http"
    release = read(http/"current.json")["release"]
    pairs,extra = evidence(http,report)
    source = ogr.Open(str(run/"index"/(release+".gpkg")))
    layer = source.GetLayerByName("main")
    display = defaultdict(list)
    for x in (-180,180):
        layer.SetSpatialFilterRect(x-.000001,-90,x+.000001,90)
        for side,y,f in endpoints(layer,x):
            display[str(f["basin_id"]),str(f["osm_id"]),side,x,y].append(f.items())
    server = Tiles(http,run/"index")
    cache = {}
    for pair in pairs:
        for items in pair.values():
            for r in items:
                fields = display[r["basin"],r["way"],r["side"],r["x"],r["lat"]]
                if len(fields)!=1:
                    r["index_matches"] = len(fields)
                    continue
                f = fields[0]
                r.update(index=f["river_index"], isolated=bool(f.get("isolated")),
                         mode=f.get("progressive_status"))
                for z in zooms:
                    n = 2**z
                    mx = math.copysign(HALF,r["x"])
                    my = math.asinh(math.tan(math.radians(r["lat"])))*6378137
                    key = (z,0 if mx<0 else n-1,math.floor((1-my/HALF)*n/2))
                    if key not in cache:
                        cache[key] = tile_rows(server,release,*key)
                    tol = 2*HALF/n/4096*1.1
                    matches = {(v.get("river_index"),bool(v.get("isolated")))
                               for (a,b),v in cache[key]
                               if str(v.get("osm_id"))==r["way"] and str(v.get("basin_id"))==r["basin"]
                               and abs(a-mx)<=tol and abs(b-my)<=tol}
                    if len(matches)==1:
                        r[f"z{z}"],r[f"isolated_z{z}"] = matches.pop()
    return summarize(release,pairs,extra,zooms)


def summarize(release,pairs,extra,zooms):
    totals = defaultdict(int)
    for pair in pairs:
        a,b = pair["upstream"],pair["downstream"]
        issues = []
        for field in ["gpkg","index",*(f"z{z}" for z in zooms)]:
            if any(r.get(field) is None for r in a+b):
                issues.append("missing_"+field)
            elif max(r[field] for r in a)>min(r[field] for r in b):
                issues.append("drop_"+field)
        if any(r.get("isolated") for r in a+b):
            issues.append("isolated")
        for z in zooms:
            if any(f"z{z}" in r and (r[f"z{z}"]!=r["index"] or
                   r[f"isolated_z{z}"]!=r["isolated"]) for r in a+b):
                issues.append(f"mismatch_z{z}")
        pair["issues"] = issues
        for issue in issues:
            totals[issue] += 1
    return dict(release=release,checked=len(pairs),issues=dict(totals),
                unmatched=len(extra),other_ends=extra,pairs=pairs)


def constraints(pairs):
    result = {}
    for pair in pairs:
        floor = max(r["gpkg"] for r in pair["upstream"])
        for side in ("downstream","upstream"):
            for r in pair[side]:
                if side=="downstream" and floor>r["gpkg"]:
                    raise ValueError("Падение уже в GPKG, исправление отображения запрещено")
                key = (r["basin"],r["way"],side,r["x"],r["lat"])
                result[key] = floor if side=="downstream" else 0
    return result


def limits(row, geometry, rules):
    if not rules or row["waterway"]!="river":
        return None
    left,right,_,_ = geometry.GetEnvelope()
    if left > -180 and right < 180:
        return None
    values = []
    for part in line_parts(geometry):
        for side,i in (("upstream",part.GetPointCount()-1),("downstream",0)):
            if i < 0 or not part.GetPointCount():
                continue
            x,y = part.GetPoint(i)[:2]
            key = (str(row["basin_id"]),str(row["osm_id"]),side,x,y)
            if key in rules:
                values.append(rules[key])
    return max(values,default=None)
