import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from tools import network_audit as a


def edge(fid, u, v, rank=1, name="А", hint=None, length=10):
    return a.Edge(fid, u, v, str(fid), name, length, rank, 1, hint, fid, None, "normal")


class Network(unittest.TestCase):
    def test_graph(self):
        edges = [edge(1,1,2,2,hint=2), edge(2,2,3), edge(3,3,4,5),
                 edge(4,4,5), edge(5,4,6), edge(6,7,8,11,hint=1),
                 edge(7,9,10,3), edge(8,11,12), edge(9,12,11), edge(10,13,13)]
        events = []
        result = a.inspect(edges, {(3,4)}, lambda kind,e,p,c: events.append((kind,e.fid)))
        self.assertEqual(result["cycle_components"], 2)
        self.assertCountEqual(events, [("main_drop",2),("side_gate",4),("fork_drop",5),
            ("high_start",6),("raise_10",6),("open_start",7),("cycle",8),("cycle",9),("cycle",10)])

    def test_catalog(self):
        edges = [edge(1,1,2),edge(2,1,3),edge(3,2,4),edge(4,3,4),
                 edge(5,7,8),edge(6,8,7),edge(7,4,9,name="Б"),edge(8,5,6,name="")]
        self.assertEqual([(s.fid,len(m),longest) for s,m,longest in a.catalog(edges)],
                         [(1,4,20),(5,2,None),(7,1,10)])

    def test_outlet(self):
        edges = [edge(1,1,2,name="Б",length=80),edge(2,2,3),edge(3,4,5,name="В"),
                 edge(4,3,6)]
        r = a.inspect(edges, set(), lambda *args: None)
        self.assertEqual((r["outlets"],r["outlet"],r["candidate"]), (2,"А","Б"))
        self.assertIsNone(a.inspect([],set(),None)["candidate"])

    def test_real_geopackage(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root/"masks").mkdir()
            (root/"masks/plan.json").write_text('{"ids":[1,2,3]}')
            for k in ("1","2","3"):
                folder = root/"basins"/k
                run = folder/"run-1"
                run.mkdir(parents=True)
                entry = dict(id=k, name="А", version="run-1", rows=2, empty=k=="3")
                (folder/"done.json").write_text(json.dumps(entry))
                if k == "3":
                    continue
                (run/"comparison.json").write_text('{"gates":[]}')
                gpkg = run/"candidate.gpkg"
                w = a.Writer(gpkg)
                w.layer("osm_segments", [(n,"TEXT") for n in ("basin_id","name","waterway","osm_id","rank_status")]
                        + [(n,"INTEGER") for n in ("node_from","node_to","length_m","river_index",
                            "raw_index","headwater_hint","upstream_unique_km","braid_id")])
                for i in [1,2]:
                    w.put("osm_segments",[(i,1),(3-i,1)],[k,"А","river",str(i),"cycle_component",i,3-i,10,1,1,None,1,1])
                w.close()
                if k == "2":
                    with a.closing(sqlite3.connect(gpkg)) as db:
                        db.execute("UPDATE osm_segments SET geom=NULL WHERE fid=2")
                        db.commit()
                else:
                    before = gpkg.read_bytes()
            summary = a.audit(root,root)
            self.assertEqual(list(summary["errors"]), ["2"])
            self.assertEqual(summary["empty"], 1)
            self.assertEqual((root/"basins/1/run-1/candidate.gpkg").read_bytes(), before)
            with a.closing(sqlite3.connect(root/"audit.gpkg")) as db:
                self.assertEqual(db.execute("SELECT kind,osm_id FROM issues ORDER BY fid").fetchall(),
                                 [("cycle","1"),("cycle","2")])
                self.assertEqual(db.execute("SELECT network_m,longest_path_m FROM rivers").fetchall(),[(20,None)])
                self.assertEqual(db.execute("SELECT count(*) FROM members").fetchone(),(2,))
            try:
                from osgeo import ogr
            except ImportError:
                return
            ds = ogr.Open(str(root/"audit.gpkg"))
            self.assertEqual(ds.GetLayerByName("issues").GetFeatureCount(),2)
            self.assertEqual(ds.GetLayerByName("rivers").GetFeatureCount(),1)
