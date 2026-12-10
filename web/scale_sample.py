"""Small, deterministic set of browser review points from a basin-scale report."""
import math

CONTINUOUS = "continuous_in_coarse"
CONTROL_WAY = "34561443"


def sample(features):
    if not features or any(
        not isinstance(f["properties"].get("basin_scale_check"), str) or
        not isinstance(f["properties"].get("outgoing"), dict) or
        not isinstance(f["properties"].get("incoming"), list) or
        len(f["properties"]["incoming"]) != 1
        for f in features
    ):
        raise ValueError("Для --scale-audit нужен непустой отчёт compare_basin_scales.py")

    def selection_key(f):
        p = f["properties"]
        return (-(p.get("rank_drop") or 0), *f["geometry"]["coordinates"])

    def river(f):
        out = f["properties"]["outgoing"]
        return (out.get("name") or "").strip().casefold() or str(out["osm_way_id"])

    def close(a, b):
        lon, lat = a["geometry"]["coordinates"]
        x, y = b["geometry"]["coordinates"]
        return math.hypot((lon - x) * math.cos(math.radians(lat)), lat - y) < 0.008

    ordered = sorted(features, key=selection_key)
    selected = [f for f in ordered if str(f["properties"]["outgoing"]["osm_way_id"]) == CONTROL_WAY][:3]
    seen = {river(f) for f in selected}

    # Keep both classes visible and surface diverse rivers first.
    def take(pool, n):
        target = min(10, len(selected) + n)
        for relaxed in (False, True):
            for f in pool:
                if len(selected) >= target:
                    return
                name = river(f)
                if f in selected or any(close(f, old) for old in selected):
                    continue
                if not relaxed and name in seen:
                    continue
                selected.append(f)
                seen.add(name)

    review = [f for f in ordered if f["properties"]["basin_scale_check"] != CONTINUOUS]
    clear = [f for f in ordered if f["properties"]["basin_scale_check"] == CONTINUOUS]
    take(review, 3)
    take(clear, 10 - len(selected))
    take(review, 10 - len(selected))
    return selected
