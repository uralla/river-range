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


def direction(lines, p, a, b):
    if "parent_x" not in p:
        return "unknown"
    ends = [(p["parent_x"],p["parent_y"]), a, b, (p["child_x"],p["child_y"])]
    found = []
    for line in lines:
        offsets = [positions(line, q) for q in ends]
        if all(offsets):
            if any(len(o) != 1 for o in offsets):
                return "ambiguous"
            found.append([next(iter(o)) for o in offsets])
    if len(found) != 1:
        return "ambiguous"
    start, left, right, end = found[0]
    if start >= left or right >= end:
        return "fragment_reversed"
    if left < right:
        return "forward"
    return "pair_reversed" if end <= start else "overlap"


def proposal(points, p, layer, mask):
    # Preview only. A narrow corridor cannot reassign ownership across divides.
    if (p["cause"] != "outside" or p["direction"] != "forward" or
            p["path_m"] > 100 or p["gate"] or p["join"] or not p["rank_drop"]
            or not p["loss"] or p["way"] != p["from_way"]):
        return None
    line = ogr.Geometry(ogr.wkbLineString)
    for xy in points:
        line.AddPoint_2D(*xy)
    if not line.IsSimple():
        return None
    # Buffer in local azimuthal equidistant coordinates, never in degrees.
    from osgeo import osr
    src, dst = osr.SpatialReference(), osr.SpatialReference()
    src.ImportFromEPSG(4326)
    src.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    dst.ImportFromProj4(f"+proj=aeqd +lat_0={points[0][1]} +lon_0={points[0][0]} +datum=WGS84 +units=m")
    line.Transform(osr.CoordinateTransformation(src,dst))
    strip = line.Buffer(2)
    strip.Transform(osr.CoordinateTransformation(dst,src))
    if strip.GetEnvelope()[1]-strip.GetEnvelope()[0] > 1:
        return None
    layer.SetSpatialFilter(strip)
    if any(str(row["osm_id"]) != str(p["way"]) for row in layer):
        p["mask_review"] = "other_waterway"
        return None
    patch = strip.Difference(mask)
    if patch and not patch.IsEmpty() and patch.IsValid() and patch.GetGeometryName() == "POLYGON":
        p["mask_review"] = "preview"
        return dict(type="Feature", properties=p, geometry=json.loads(patch.ExportToJson()))
    return None


def review(base, out, items):
    counts, paths, proposals = Counter(), [], []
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
            p["direction"] = direction(lines, p, a, b)
            cause, points = source_path(lines, a, b)
            if points:
                if key != p["basin"]:
                    data = night.read(base/"masks"/(p["basin"]+".geojson"))
                    shape = ogr.CreateGeometryFromJson(json.dumps(data["features"][0]["geometry"]))
                    repaired = bool(shape and not shape.IsValid())
                    if repaired:
                        shape = night.planet.union([shape.MakeValid()])
                    if not shape or shape.IsEmpty() or not shape.IsValid():
                        raise ValueError("Некорректная маска")
                    key, mask = p["basin"], shape
                p.update(classify(points, mask))
                if repaired:
                    p["mask_review"] = "invalid_original"
                elif p["direction"] == "forward":
                    patch = proposal(points,p,layer,mask)
                    if patch:
                        proposals.append(patch)
                paths.append(dict(type="Feature", properties=p,
                                  geometry=dict(type="LineString", coordinates=points)))
            else:
                p["cause"] = cause
        except (ValueError, RuntimeError, OSError, KeyError, IndexError) as exc:
            p.update(cause="check_error", detail=str(exc))
        counts[p["cause"]] += 1
    night.save(out/"mask-preview.geojson", dict(type="FeatureCollection", features=proposals))
    night.save(out/"gap-paths.geojson", dict(type="FeatureCollection", features=paths))
    return counts
