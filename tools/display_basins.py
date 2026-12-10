#!/usr/bin/env python3
"""Build a pilot color lookup from HydroBASINS Europe level 08 (system GDAL)."""
import argparse
import json
from pathlib import Path
import sqlite3

from osgeo import ogr

ANCHORS = {"belaya": 2080296380, "kama": 2080309610, "ural": 2080067740}
SOURCE = "https://www.hydrosheds.org/products/hydrobasins"


def group(next_down, start):
    names = {key: name for name, key in ANCHORS.items()}
    seen = set()
    while start in next_down and start not in seen:
        if start in names:
            return names[start]
        seen.add(start)
        start = next_down[start]
    return None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("hydrobasins", type=Path)
    parser.add_argument("pilot", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    ogr.UseExceptions()
    ds = ogr.Open(str(args.hydrobasins), 0)
    layer = ds.GetLayer(0)
    nxt = {f["HYBAS_ID"]: f["NEXT_DOWN"] for f in layer}
    if not set(ANCHORS.values()) <= nxt.keys():
        parser.error("Нужен HydroBASINS Europe v1c, уровень 08")
    with sqlite3.connect(args.pilot.resolve().as_uri() + '?mode=ro', uri=True) as db:
        ids = [row[0] for row in db.execute(
            "select distinct basin_id from ranked_baseline where basin_id <> '' order by basin_id")]
    assignments = {}
    for value in ids:
        key = group(nxt, int(value))
        if key:
            assignments[str(value)] = key
    with args.output.open("x", encoding="utf-8") as file:
        json.dump({"source": SOURCE, "dataset": "HydroBASINS Europe v1c level 08",
                   "anchors": ANCHORS, "assignments": assignments}, file, indent=2)
        file.write("\n")


if __name__ == "__main__":
    main()
