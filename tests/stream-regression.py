#!/usr/bin/env python3
"""Prove stream independence and tag persistence using the actual CLI."""
from pathlib import Path
from tempfile import TemporaryDirectory
import contextlib
import sqlite3
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from water_print_pipeline import extract_code

def main():
    with TemporaryDirectory() as work:
        work = Path(work)
        sys.path.insert(0, str(extract_code(work)))
        from gpkg_io import Writer
        baselines = []
        for include_streams in (False, True):
            raw = work / f"{include_streams}.gpkg"
            w = Writer(raw)
            w.layer("waterways",[("osm_id","TEXT"),("name","TEXT"),("waterway","TEXT"),
                                 ("intermittent","TEXT"),("other_tags","TEXT")])
            w.put("waterways", [(57.99,54),(57.995,54),(58,54)], ["11","Река","river",None,'"intermittent"=>"yes"'])
            w.put("waterways", [(58,54),(58.01,54)], ["12","Река","river","no",None])
            if include_streams:
                # The long tributary touches an interior river vertex and cannot split it or alter its rank.
                w.put("waterways", [(57.995,54.2),(57.995,54)], ["21","Ручей","stream","yes",None])
                w.put("waterways", [(58,53.999),(58,54)], ["22","Ручей","stream",None,None])
            w.close()
            out = work / f"result-{include_streams}"
            subprocess.run([sys.executable,str(ROOT/"water_print_pipeline.py"),str(raw),"--offline",
                            "--runtime-dir",str(work/"runtime"),"--output",str(out)],check=True)
            with contextlib.closing(sqlite3.connect(out/"01-ranked/01-ranked.gpkg")) as db:
                baselines.append(db.execute("SELECT osm_id,geom,river_index,upstream_unique_km,intermittent "
                                            "FROM osm_segments WHERE waterway='river' ORDER BY fid").fetchall())
                if include_streams:
                    assert db.execute("SELECT osm_id,river_index,upstream_unique_km,intermittent FROM "
                                      "osm_segments WHERE waterway='stream' ORDER BY osm_id").fetchall() == [
                                          ("21",1,None,"yes"),("22",1,None,None)]
            with contextlib.closing(sqlite3.connect(out/"04-final.gpkg")) as db:
                assert db.execute("SELECT intermittent FROM water_lines_merged WHERE waterway='river' "
                                  "ORDER BY intermittent").fetchall() == [("no",),("yes",)]
        assert baselines[0] == baselines[1] and [item[-1] for item in baselines[1]] == ["yes","no"]
    print("PASS: streams skipped in the river graph; intermittent preserved in both GeoPackages")

if __name__ == "__main__":
    main()
