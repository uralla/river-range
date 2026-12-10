"""Public version metadata derived from the exact input snapshot, not build time."""
from datetime import datetime
import json
from pathlib import Path
import re
import subprocess


HEADER_KEY = "osmosis_replication_timestamp"


def snapshot(timestamp):
    if (not isinstance(timestamp, str) or
            not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", timestamp)):
        raise ValueError("Ожидается метка времени OSM в формате YYYY-MM-DDTHH:MM:SSZ.")
    return {"timestamp": timestamp,
            "date": datetime.strptime(timestamp, "%Y-%m-%dT%H:%M:%SZ").date().isoformat()}


def read_pbf_snapshot(path):
    # No --extended: reads the header, not the multi-gigabyte object stream.
    info = subprocess.run(["osmium", "fileinfo", "-j", str(path)],
                          check=True, capture_output=True, text=True, timeout=30)
    value = (json.loads(info.stdout)["header"].get("option") or {}).get(HEADER_KEY)
    return snapshot(value) if value else None


def for_build(gpkg, timestamp=None):
    """Use a managed candidate's date only for the exact artifact it identifies."""
    gpkg = gpkg.resolve()
    explicit = snapshot(timestamp) if timestamp is not None else None
    if len(gpkg.parents) < 3 or gpkg.name != "01-ranked.gpkg" or gpkg.parent.name != "01-ranked":
        return explicit
    candidate = gpkg.parents[2] / "river-candidate.json"
    if not candidate.is_file():
        return explicit
    result = json.loads(candidate.read_text(encoding="utf-8"))
    if result.get("status") != "prepared" or result.get("job") != "rivers":
        return explicit
    if not any(isinstance(p, str) and Path(p).resolve() == gpkg
               for p in (result.get("fine"), result.get("coarse"))):
        return explicit
    source = result.get("osm_snapshot")
    known = snapshot(source["timestamp"]) if source is not None else None
    if known is not None and explicit is not None and explicit != known:
        raise ValueError("Указанная дата OSM не совпадает с исходным дампом кандидата.")
    return known or explicit
