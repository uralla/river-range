"""Recognize isolated single segments without confusing headwaters with breaks."""
from collections import Counter, defaultdict

from osgeo import ogr


def valid_node(value):
    # Negative endpoints are private IDs for display-only streams, not graph nodes.
    return value is not None and value not in (0, "", "0") and not str(value).startswith("-")


def line_parts(geometry):
    if geometry is None or geometry.IsEmpty():
        return ()
    kind = ogr.GT_Flatten(geometry.GetGeometryType())
    if kind == ogr.wkbLineString:
        return (geometry,)
    if kind == ogr.wkbMultiLineString:
        return tuple(geometry.GetGeometryRef(i) for i in range(geometry.GetGeometryCount()))
    return ()


def key(point):
    return round(point[0],7), round(point[1],7)


def isolated_segments(layer, fields):
    """Return original FIDs only when both distinct endpoints are degree one.

    Cross-check against coincident geometry vertices on other rows: a graph
    split at a watershed boundary is not treated as an isolated segment.
    This runs before any display bounds or zoom filtering.
    """
    if not {"node_from", "node_to"} <= fields:
        return None
    degree = Counter()
    candidates = {}
    for row in layer:
        a, b = row["node_from"], row["node_to"]
        for node in (a, b):
            if valid_node(node):
                degree[node] += 1
        if not valid_node(a) or not valid_node(b) or a == b:
            continue
        if "braid_id" in fields and valid_node(row["braid_id"]):
            continue
        parts = line_parts(row.GetGeometryRef())
        if len(parts) != 1 or parts[0].GetPointCount() < 2:
            continue
        start = key(parts[0].GetPoint(0))
        end = key(parts[0].GetPoint(parts[0].GetPointCount()-1))
        if start != end:
            candidates[row.GetFID()] = (a,b,start,end)
    endpoints = defaultdict(set)
    isolated = {fid for fid, (a,b,_,_) in candidates.items() if degree[a] == degree[b] == 1}
    for fid in isolated:
        _, _, start, end = candidates[fid]
        endpoints[start].add(fid)
        endpoints[end].add(fid)
    layer.ResetReading()
    if endpoints:
        for row in layer:
            fid = row.GetFID()
            for part in line_parts(row.GetGeometryRef()):
                for p in part.GetPoints():
                    for hit in endpoints.get(key(p), ()):
                        if hit != fid:
                            isolated.discard(hit)
                            isolated.discard(fid)
        layer.ResetReading()
    return isolated
