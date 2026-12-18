from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"tools"))
import final_rank as fr
from export_all import combine


class PrintRank(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        metric = patch.object(fr,"metric",return_value=lambda a,b:abs(b[0]-a[0]))
        metric.start()
        self.addCleanup(metric.stop)

    def source(self,key,way,rank,length,km,x,seed=1):
        p = self.root/f"{key}.gpkg"
        db = sqlite3.connect(p)
        try:
            db.executescript("""
                CREATE TABLE gpkg_contents(table_name,min_x,max_x,min_y,max_y);
                CREATE TABLE osm_segments(fid INTEGER PRIMARY KEY AUTOINCREMENT,geom BLOB,
                  basin_id TEXT,osm_id TEXT,river_index INTEGER,raw_index INTEGER,waterway TEXT,
                  length_m REAL,upstream_unique_km REAL,node_from INTEGER,node_to INTEGER,
                  rank_status TEXT,braid_id INTEGER,headwater_hint INTEGER);
            """)
            db.execute("""INSERT INTO osm_segments VALUES(1,?,?,?,?,?,'river',?,?,1,2,'normal',NULL,?)""",
                       (fr.encode([(x,65.),(x+1.,65.)]),key,way,rank,rank,length,km,seed))
            db.commit()
        finally:
            db.close()
        return p

    def rows(self,p):
        db = sqlite3.connect(p)
        try:
            return db.execute("""SELECT river_index,node_from,node_to,length_m,baseline_rank,geom
                    FROM osm_segments ORDER BY upstream_unique_km""").fetchall()
        finally:
            db.close()

    def test_split_preserves_geometry_nodes_and_length(self):
        p = self.source("1","42",4,9000,9,10)
        self.assertEqual(fr.export(p,{})[0],4)
        rows = self.rows(p)
        self.assertEqual([r[0] for r in rows],[1,2,3,4])
        self.assertEqual([r[3] for r in rows],[2000,2000,4000,1000])
        self.assertTrue(all(r[4]==4 for r in rows))
        for a,b in zip(rows,rows[1:]):
            self.assertEqual(a[2],b[1])
            self.assertEqual(fr.parts(a[5])[0][-1],fr.parts(b[5])[0][0])
        with self.assertRaises(ValueError):
            fr.export(p,{})

    def test_two_to_two_and_combined(self):
        way = "1327190902"
        left = self.source("1",way,2,1691.357,1.691357,10,2)
        right = self.source("2",way,2,1612.499,3.303856,11)
        links = [dict(way=way,basins=[1,2],xy=[11.,65.],after=[2,2])]
        fr.export(left,{})
        fr.export(right,fr.floors(links,[])["2"])
        self.assertEqual([r[0] for r in self.rows(right)],[2])
        combined = self.root/"all.gpkg"
        combine([left,right],combined)
        fr.check_links(combined,links)
        self.assertEqual(fr.digest([left,right]),fr.digest([combined]))

    def test_protected_arms(self):
        p = self.source("1","42",4,9000,9,10)
        db = sqlite3.connect(p)
        db.execute("UPDATE osm_segments SET braid_id=3")
        db.commit()
        db.close()
        self.assertEqual(fr.export(p,{})[0],1)
        self.assertEqual(self.rows(p)[0][0],4)

    def test_stale_transfer_aborts(self):
        p = self.source("1","42",4,9000,9,10)
        with self.assertRaises(ValueError):
            fr.export(p,{("42",10.01,65.):2})
