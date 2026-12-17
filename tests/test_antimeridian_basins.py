from dataclasses import replace
from pathlib import Path
import json
import hashlib
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from antimeridian import Edge, joins, plan, rank, stage
from gpkg_io import Writer


def edges():
    west = Edge(31, 1, 1, 2, 6000, 1, 0, 0, 0, (179.8, 65.479963), (180, 65.479963))
    east = Edge(80, 1, 1, 2, 320, 1, 0, 0, 0, (-180, 65.479963), (-179.99, 65.479963))
    tail = Edge(80, 2, 2, 3, 900, None, 0, 0, 0, (-179.99, 65.479963), (-179.9, 65.479963))
    nearby = replace(east, basin=81, first=(-180,65.479964))
    rows = [west,east,tail,nearby]
    m,raw,final,*_ = rank(rows,{})
    return [replace(r,rank=final[i],raw=raw[i],upstream=m[i]/1000) for i,r in enumerate(rows)]


class SeamBetweenBasins(unittest.TestCase):
    def test_exact_direction_without_snapping(self):
        rows = edges()
        link, updates, review = plan(rows)
        self.assertEqual(link, [(65.479963,(31,2),(80,1))])
        self.assertFalse(review)
        self.assertNotIn(81, updates)
        self.assertAlmostEqual(updates[80][0][2], 6.32)
        self.assertAlmostEqual(updates[80][1][2], 7.22)
        self.assertGreater(updates[80][0][0], rows[1].rank)
        self.assertFalse(joins([rows[0],rows[3]]))
        duplicate = replace(rows[1],basin=88)
        self.assertFalse(joins([*rows,duplicate]))
        reversed_east = replace(rows[1],first=rows[1].last,last=rows[1].first)
        self.assertFalse(joins([rows[0],reversed_east]))

    def test_existing_special_rank_is_not_overwritten(self):
        rows = edges()
        rows[1] = replace(rows[1],rank=9)
        links, changes, review = plan(rows)
        self.assertFalse(links)
        self.assertFalse(changes)
        self.assertEqual(len(review),1)

    def test_stage_preserves_geometry_and_original(self):
        def read(p): return json.loads(p.read_text())
        def save(p,data): p.write_text(json.dumps(data))
        def sha(p): return hashlib.sha256(p.read_bytes()).hexdigest()
        fields = [('node_from','INTEGER'),('node_to','INTEGER'),('length_m','REAL'),
                  ('headwater_hint','INTEGER'),('river_index','INTEGER'),('raw_index','INTEGER'),
                  ('upstream_unique_km','REAL'),('braid_id','INTEGER'),
                  ('index_raised','INTEGER'),('rank_status','TEXT'),('waterway','TEXT'),('osm_id','TEXT')]
        rows = edges()
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp)/"original"
            save_paths = {}
            for k in (31,80,81):
                folder = run/"basins"/str(k)/"run-1"
                folder.mkdir(parents=True)
                path = folder/"candidate.gpkg"
                w = Writer(path)
                w.layer("osm_segments", fields)
                for r in rows:
                    if r.basin==k:
                        w.put("osm_segments",[r.first,r.last],[r.start,r.end,r.length,r.hint,
                              r.rank,r.raw,r.upstream,None,r.rank-r.raw,"normal","river",str(k*100+r.fid)])
                w.close()
                save_paths[k] = (path,sha(path))
                save(folder.parent/"done.json",dict(version="run-1",empty=False,sha256=sha(path)))
            save(run/"inputs.json",{"test":True})
            out, keys, count, skipped = stage(run,[31,80,81],read,save,sha)
            self.assertEqual((keys,count,skipped),([31,80],1,0))
            old = save_paths[80][0]
            new = out/"basins/80/run-1/candidate.gpkg"
            for key, (path, digest) in save_paths.items():
                self.assertEqual(sha(path),digest,key)
            self.assertFalse((out/"basins/81").exists())
            with sqlite3.connect(old) as a, sqlite3.connect(new) as b:
                self.assertEqual(a.execute("SELECT geom FROM osm_segments").fetchall(),
                                 b.execute("SELECT geom FROM osm_segments").fetchall())
                self.assertEqual(b.execute("SELECT count(*) FROM osm_segments").fetchone()[0],2)
                self.assertAlmostEqual(b.execute("SELECT upstream_unique_km FROM osm_segments WHERE fid=1").fetchone()[0],6.32)


if __name__ == "__main__":
    unittest.main()
