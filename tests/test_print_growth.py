import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"tools"))
from final_rank import encode,export,parts
from print_growth import plan_growth
from publish_growth import regressions,identity


class Growth(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def layer(self,key,a,b,rank=1,length=5000,km=5,braid=None):
        path = self.root/(key+".gpkg")
        db = sqlite3.connect(path)
        db.execute("""CREATE TABLE osm_segments(fid INTEGER PRIMARY KEY,geom BLOB,waterway,
          node_from,node_to,river_index,raw_index,length_m,upstream_unique_km,
          rank_status,braid_id,headwater_hint,osm_id)""")
        db.execute("""INSERT INTO osm_segments VALUES(1,?,'river',1,2,?,?,?,?,'normal',?,1,'55')""",
                   (encode([(a,60),(b,60)]),rank,rank,length,km,braid))
        db.commit()
        db.close()
        return path

    def test_print(self):
        path = self.layer("1",1,2)
        plans,report = plan_growth([path],{})
        self.assertEqual(report["counts"],{"terminal":1})
        count,stats = export(path,{},plans["1"])
        self.assertEqual((count,stats["headwater_growth"]),(3,1))
        db = sqlite3.connect(path)
        rows = list(db.execute("SELECT river_index,geom FROM osm_segments ORDER BY fid"))
        db.close()
        self.assertEqual([v for v,_ in rows],[1,2,3])
        lines = [parts(g)[0] for _,g in rows]
        self.assertEqual(lines[0][0],(1,60))
        self.assertEqual(lines[-1][-1],(2,60))
        self.assertTrue(all(a[-1]==b[0] for a,b in zip(lines,lines[1:])))

    def test_open_across_seam(self):
        p = self.layer("1",179,180)
        q = self.layer("2",-180,-179)
        plans,report = plan_growth([p,q],{})
        self.assertFalse(plans)
        self.assertEqual(report["counts"],{"incoming":1,"downstream_drop":1})

    def test_downstream(self):
        p = self.layer("1",1,2)
        q = self.layer("2",2,3,rank=3,length=1000,km=6)
        plans,report = plan_growth([p,q],{})
        self.assertEqual(report["counts"],{"connected":1})
        self.assertEqual(plans["1"][1],3)

    def test_braid_and_exact_threshold(self):
        p = self.layer("1",1,2,braid=1)
        q = self.layer("2",3,4,length=2000,km=2)
        self.assertFalse(plan_growth([p,q],{})[0])

    def test_checks(self):
        self.assertEqual(regressions({1:3,2:1},{1:2,2:2,3:1}),{2:2,3:1})
        row = dict(way=4,basins=[1,2],xy=[1,3])
        self.assertEqual(identity(row),identity(dict(row,basins=["1","2"])))
