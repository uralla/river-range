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
        from prepare_input import read_tags
        raw_tags = '"ref:local"=>"A\nB\tC ' + r'\"D\" E\\F' + '","intermittent"=>"yes"'
        assert read_tags(raw_tags) == {"ref:local": 'A\nB\tC "D" E\\F', "intermittent": "yes"}
        assert read_tags('{"intermittent":"yes"}') == {"intermittent": "yes"}
        baselines = []
        for include_streams in (False, True):
            raw = work / f"{include_streams}.gpkg"
            w = Writer(raw)
            w.layer("waterways",[("osm_id","TEXT"),("name","TEXT"),("waterway","TEXT"),
                                 ("intermittent","TEXT"),("other_tags","TEXT")])
            w.put("waterways", [(57.99,54),(57.995,54),(58,54)], ["11","Река","river",None,raw_tags])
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

def test_headwaters():
    with TemporaryDirectory() as work:
        work = Path(work)
        sys.path.insert(0, str(extract_code(work)))
        from gpkg_io import Writer
        raw = work / "headwaters.gpkg"
        w = Writer(raw)
        w.layer("waterways",[("osm_id","TEXT"),("name","TEXT"),("waterway","TEXT"),("intermittent","TEXT")])
        def put(oid,kind,coords,intermittent=None):
            w.put("waterways",coords,[oid,oid,kind,intermittent])
        # Five cases: exact stream->river; nearby miss; reversed stream;
        # ordinary river start (even long first segment); downstream river continuity.
        put("1","stream",[(57.9,54),(58,54)],"yes")
        put("2","river",[(58,54),(58.0001,54)])
        put("3","river",[(58.0001,54),(58.0002,54)])
        put("4","stream",[(57.9,54.1),(57.99999,54.1)])
        put("5","river",[(58,54.1),(58.01,54.1)])
        put("6","stream",[(58,54.2),(57.99,54.2)])
        put("7","river",[(58,54.2),(58.01,54.2)])
        put("8","river",[(58,54.3),(58.1,54.3)])
        w.close()
        out = work/"out"
        subprocess.run([sys.executable,str(ROOT/"water_print_pipeline.py"),str(raw),"--offline","--rank-only",
                         "--runtime-dir",str(work/"runtime"),"--output",str(out)],check=True)
        with contextlib.closing(sqlite3.connect(out/"01-ranked/01-ranked.gpkg")) as db:
            rows = db.execute("SELECT osm_id,river_index,upstream_unique_km FROM osm_segments ORDER BY osm_id").fetchall()
            assert [(oid,rank) for oid,rank,_ in rows] == [(str(i),r) for i,r in enumerate([1,2,2,1,1,1,1,1],1)], rows
            assert rows[0][2] is None and 0 < rows[1][2] < rows[2][2] < 0.1, rows
    print("PASS: directed stream-to-river starts at 2; independent heads at 1; downstream unchanged by stream length")

if __name__ == "__main__":
    main()
    test_headwaters()
