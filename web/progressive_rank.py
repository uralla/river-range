"""Experimental, along-reach rank intervals for ordinary river segments.

This operates on a read-only ranked result. It neither joins reaches nor
tries to correct cycles or questionable braid groups.
"""
from math import floor, isfinite, log2

EPS = 1e-6  # metres, for threshold/vertex comparisons; never changes topology


def rank_at(metres):
    return 1 + floor(log2(max(metres / 1000, 1)))


def spans(upstream_m, length_m, seed=1):
    """Distance intervals in flow order; only the start may use an origin seed."""
    if not (isfinite(upstream_m) and isfinite(length_m) and upstream_m >= 0 and length_m > EPS):
        raise ValueError("Invalid reach metrics")
    if seed not in (1, 2):
        raise ValueError("Invalid headwater seed")
    rank = max(seed, rank_at(upstream_m))
    start = 0.0
    while True:
        transition = 1000.0 * 2**rank - upstream_m
        if transition >= length_m - EPS:
            yield start, length_m, rank
            return
        if transition > start + EPS:
            yield start, transition, rank
            start = transition
        rank += 1


def split_line(points, intervals, edge_distance):
    """Interpolate threshold points without moving existing vertices.

    Use WGS84 ellipsoidal lengths as weights; insert each point on the
    original line chord so the source shape is unchanged.
    """
    if len(points) < 2:
        raise ValueError("Invalid line")
    if len(intervals) == 1:
        return [points]
    lengths = [edge_distance(a,b) for a, b in zip(points, points[1:])]
    total = sum(lengths)
    if not isfinite(total) or total <= EPS:
        raise ValueError("Invalid line length")
    cuts = [(end / intervals[-1][1]) * total for _, end, _ in intervals[:-1]]
    parts = []
    current = [points[0]]
    walked = 0.0
    i = 0
    for a, b, d in zip(points, points[1:], lengths):
        end = walked + d
        while d > EPS and i < len(cuts) and cuts[i] <= end + EPS:
            offset = cuts[i] - walked
            if offset <= EPS:
                pt = a
            elif cuts[i] >= end - EPS:
                pt = b
            else:
                frac = offset / d
                pt = tuple(u + (v-u)*frac for u,v in zip(a,b))
            if pt != current[-1]:
                current.append(pt)
            if len(current) < 2:
                raise ValueError("Rank threshold produced a zero-length reach")
            parts.append(current)
            current = [pt]
            i += 1
        if current[-1] != b:
            current.append(b)
        walked = end
    if len(current) < 2 or i != len(cuts):
        raise ValueError("Could not preserve all rank thresholds")
    parts.append(current)
    return parts
