"""Publish the actual outlines checked by the lake connectivity pass, not a basemap."""
import json
import re


def read(path):
    return json.loads(path.read_text())


def confirmed_features(run, entry):
    statuses = {x["wikidata"]: x["status"] for x in entry.get("lakes", ())
                if x.get("status") in ("applied", "connected")}
    if not statuses:
        return []
    key = entry["id"]
    path = run / f"lake-{key}.json"
    if not path.is_file():
        return []
    records = read(path)
    features = []
    for record in records if isinstance(records, list) else [records]:
        rule = record["rule"]
        qid = rule["wikidata"]
        geo = record.get("geometry")
        if (qid not in statuses or str(rule["basin"]) != key or not geo
                or geo.get("type") not in ("Polygon", "MultiPolygon")):
            continue
        features.append(dict(type="Feature", geometry=geo, properties=dict(
            basin=key, wikidata=qid, name=rule["name"], outlet=rule["outlet"], status=statuses[qid])))
    return features


def collect(base, entries, origins, inherited, live, sources):
    """Reuse old outlines only for basins whose ranked data is being carried forward."""
    features = {}
    if inherited and (live / "current.json").is_file():
        prior = read(live / "current.json")
        path = live / "river-tiles" / prior["release"] / "waterbodies.geojson"
        if prior.get("waterbody_count"):
            for feature in read(path)["features"]:
                p = feature["properties"]
                if p["basin"] in inherited:
                    features[p["wikidata"]] = feature
    for entry in entries:
        key = entry["id"]
        run = (origins or {}).get(key, base)
        if key in inherited:
            # Bootstrap releases built before the outline layer existed, using only
            # their exact source and verified basin checksum (never today's PBF).
            origin = sources.get(key, {})
            name = origin.get("run", "")
            version = origin.get("version")
            if not re.fullmatch(r"[a-f0-9]{20}", name) or not version:
                continue
            run = base.parent / name
            if not (run / f"lake-{key}.json").is_file():
                continue
            done = run / "basins" / key / "done.json"
            if not done.is_file():
                continue
            old = read(done)
            if (old.get("sha256") != entry["sha256"] or old.get("version") != version
                    or old.get("id") != key):
                continue
            entry = old
        for feature in confirmed_features(run, entry):
            features[feature["properties"]["wikidata"]] = feature
    return [features[qid] for qid in sorted(features)]
