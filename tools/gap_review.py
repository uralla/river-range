"""Read-only comparison against the indexed, pre-clip waterway snapshot."""
import json
import math
from collections import Counter
from osgeo import ogr
import night_basins as night
from water_geometry import distance


def positions(points, p):
    hits = {}
    for i, (a, b) in enumerate(zip(points, points[1:])):
        x, y = b[0]-a[0], b[1]-a[1]
        if not (x or y):
            continue
        t = max(0, min(1, ((p[0]-a[0])*x + (p[1]-a[1])*y)/(x*x+y*y)))
        q = (a[0]+t*x, a[1]+t*y)
        if math.dist(p, q) <= 1e-8:
            hits[round(i+t, 9)] = q
    return hits


def source_path(lines, a, b):
    matches = []
    left = right = False
    for points in lines:
        start, end = positions(points, a), positions(points, b)
        left |= bool(start)
        right |= bool(end)
        if not start or not end:
            continue
        if matches or len(start) != 1 or len(end) != 1:
            return "ambiguous", None
        i, j = next(iter(start)), next(iter(end))
        if i >= j:
            matches.append(("reversed" if i > j else "coincident", None))
        else:
            matches.append((None, [start[i], *points[int(i)+1:math.ceil(j)], end[j]]))
    if matches:
        return matches[0]
    return ("source_split" if left and right else "unmatched" if lines else "no_local_way"), None


def length(shape):
    if shape is None:
        raise ValueError("Ошибка пересечения")
    total = 0.
    for part in night.lines(shape):
        pts = part.GetPoints(2)
        total += sum(distance(a,b) for a,b in zip(pts, pts[1:]))
    return total


def classify(points, mask):
    line = ogr.Geometry(ogr.wkbLineString)
    for xy in points:
        line.AddPoint_2D(*xy)
    outside = length(line.Difference(mask))
    border = length(line.Intersection(mask.Boundary()))
    total = length(line)
    cause = ("outside" if outside > .01 and total-outside <= .01 else
             "partial" if outside > .01 else "boundary" if border > .01 else "inside")
    return dict(cause=cause, path_m=total, outside_m=outside, boundary_m=border)


def review(base, out, items):
    counts, paths = Counter(), []
    db = layer = key = None
    for feature in items:
        p = feature["properties"]
        if p["kind"] != "way_gap":
            continue
        try:
            if layer is None:
                db = ogr.Open(str(base/"waterways.gpkg"), 0)
                layer = db.GetLayerByName("waterways") if db else None
                if layer is None:
                    raise ValueError("Нет исходных водотоков")
            a = (p["from_lon"], p["from_lat"])
            b = feature["geometry"]["coordinates"]
            layer.SetSpatialFilterRect(*(min(x,y)-1e-6 for x,y in zip(a,b)),
                                       *(max(x,y)+1e-6 for x,y in zip(a,b)))
            lines = [r.GetGeometryRef().GetPoints(2) for r in layer
                     if str(r["osm_id"]) == str(p["way"])]
            cause, points = source_path(lines, a, b)
            if points:
                if key != p["basin"]:
                    data = night.read(base/"masks"/(p["basin"]+".geojson"))
                    shape = ogr.CreateGeometryFromJson(json.dumps(data["features"][0]["geometry"]))
                    if not shape or shape.IsEmpty() or not shape.IsValid():
                        raise ValueError("Некорректная маска")
                    key, mask = p["basin"], shape
                p.update(classify(points, mask))
                paths.append(dict(type="Feature", properties=p,
                                  geometry=dict(type="LineString", coordinates=points)))
            else:
                p["cause"] = cause
        except (ValueError, RuntimeError, OSError, KeyError, IndexError) as exc:
            p.update(cause="check_error", detail=str(exc))
        counts[p["cause"]] += 1
    night.save(out/"gap-paths.geojson", dict(type="FeatureCollection", features=paths))
    return counts
