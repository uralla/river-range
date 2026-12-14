from contextlib import closing
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"tools"))
import continuity as c
import recheck_water
from gpkg_io import Writer


class Continuity(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.out = self.base/"out"
        self.out.mkdir()
        self.run = self.base/"basins"/str(c.YEN)/"run-1"
        self.run.mkdir(parents=True)
        self.path = self.run/"candidate.gpkg"
        x,y = c.POINT
        self.a, self.b = (x,y),(x-1.42e-14,y+1.42e-14)
        first,last = (x+.001,y-.001),(x-.002,y+.002)
        w = Writer(self.path)
        fields = "node_from node_to length_m osm_id raw_index river_index upstream_unique_km braid_id name rank_status waterway headwater_hint index_raised basin_id"
        w.layer("osm_segments", [(k, "TEXT" if k in ("osm_id","name","rank_status","waterway","basin_id") else "INTEGER")
                                 for k in fields.split()])
        for u,v,km,rank,coords in [(1,2,1000,10,[first,self.a]),(3,4,1,1,[self.b,last])]:
            w.put("osm_segments",coords,[u,v,km*1000,c.WAY,rank,rank,km,None,"Енисей","normal","river",1,0,str(c.YEN)])
        w.close()
        (self.base/"masks").mkdir()
        c.night.save(self.base/"masks/plan.json",dict(ids=[c.YEN]))
        c.night.planet.mask_geometry(self.base/"masks"/f"{c.YEN}.geojson",c.ogr.CreateGeometryFromWkt(
            "POLYGON ((87 62,89 62,89 64,87 64,87 62))"))
        c.night.save(self.run/"comparison.json",dict(gates=[]))
        c.night.save(self.run.parent/"done.json",dict(id=str(c.YEN),empty=False,
                   sha256=c.night.sha(self.path),version="run-1"))

    def test_repair_on_copy(self):
        before = self.path.read_bytes()
        summary = c.audit(self.base,self.out)
        self.assertFalse(summary["errors"],summary)
        self.assertEqual(summary["yenisei"]["corrected"],10)
        self.assertEqual(self.path.read_bytes(),before)
        fixed = self.out/"yenisei.gpkg"
        with closing(sqlite3.connect(fixed)) as db:
            self.assertEqual(db.execute("SELECT upstream_unique_km FROM osm_segments WHERE fid=2").fetchone(),(1001,))
        self.assertFalse(c.scan(fixed,c.YEN,dict(gates=[]))[0])

    def test_metre_gap_kept_for_review(self):
        import struct
        with closing(sqlite3.connect(self.path)) as db, db:
            geom = db.execute("SELECT geom FROM osm_segments WHERE fid=2").fetchone()[0]
            replacement = (self.b[0]-.00001,self.b[1]+.00001)
            db.execute("UPDATE osm_segments SET geom=? WHERE fid=2",
                       (geom.replace(struct.pack("<dd",*self.b),struct.pack("<dd",*replacement)),))
        result = c.check_new_run(self.base,self.run)
        self.assertEqual(result["status"],"review")
        self.assertGreater(result["gap_m"],1)

    def test_gate_and_ambiguity(self):
        for sql, gates in [
            ("UPDATE osm_segments SET node_to=1 WHERE fid=2",[]),
            ("UPDATE osm_segments SET osm_id='22' WHERE fid=2",[]),
            ("SELECT 1",[dict(side=2,parent=1,reason="test")]),
            ("""INSERT INTO osm_segments(geom,node_from,node_to,length_m,osm_id,river_index,
                raw_index,upstream_unique_km,rank_status,waterway,basin_id)
                SELECT geom,5,6,1000,osm_id,1,1,1,'normal','river',basin_id FROM osm_segments WHERE fid=2""",[])]:
            with self.subTest(sql=sql):
                import shutil
                path = self.out/"copy.gpkg"
                shutil.copyfile(self.path,path)
                with closing(sqlite3.connect(path)) as db, db:
                    db.execute(sql)
                before = path.read_bytes()
                _,_,fixed,_ = c.normalize(path,c.YEN,dict(gates=gates),path)
                self.assertEqual(fixed["joined"],0)
                self.assertEqual(path.read_bytes(),before)

    def test_join_and_wrong_basin(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE osm_segments SET node_from=2,osm_id='9' WHERE fid=2")
            db.execute("""INSERT INTO osm_segments(geom,node_from,node_to,length_m,osm_id,river_index,
                raw_index,upstream_unique_km,rank_status,waterway,basin_id)
                SELECT geom,5,2,1000,'8',1,1,1,'normal','river',basin_id FROM osm_segments WHERE fid=1""")
        found,_ = c.scan(self.path,c.YEN,dict(gates=[]))
        self.assertEqual(found[0]["properties"]["kind"],"after_join")
        with self.assertRaises(ValueError):
            c.scan(self.path,123,dict(gates=[]))

    def test_wrong_pbf(self):
        r = dict(basin=c.YEN,wikidata="Q1",name="test")
        c.night.save(self.base/"inputs.json",dict(sources=dict(russia=dict(md5="abc"))))
        c.night.save(self.base/f"lake-{c.YEN}.json",[dict(rule=r,error="invalid")])
        result = recheck_water.lake_shapes(self.base,[r],self.base/"absent",self.out)
        self.assertIn("MD5",result["Q1"]["error"])

    def test_future_run(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("ALTER TABLE osm_segments DROP COLUMN basin_id")
        self.assertEqual(c.check_new_run(self.base,self.run)["status"],"applied")
        self.assertEqual(c.check_new_run(self.base,self.run)["status"],"connected")

    def test_recheck_on_copy(self):
        rules = [dict(basin=c.YEN,wikidata="Q"+str(i),control="Водла",outlet="Свирь",
                      name="Озеро"+str(i)) for i in range(3)]
        c.night.save(self.base/"inputs.json",dict(lake_rules=rules,osm=dict(date="2026-12-12")))
        before = self.path.read_bytes()
        c.night.save(self.base/"lake-results.json",dict(lakes=[
            dict(status="review",basin=c.YEN,version="run-1",sha256=c.night.sha(self.path)) for _ in rules]))
        geom = dict(type="Polygon",coordinates=[[[87,62],[89,62],[89,64],[87,64],[87,62]]])
        c.night.save(self.base/f"lake-{c.YEN}.json",[dict(rule=r,geometry=geom) for r in rules])
        result = recheck_water.recheck(self.base,None,self.out)
        self.assertEqual(len(result["lakes"]),3)
        self.assertEqual(result["status"],"review")
        self.assertTrue((self.out/"shore.geojson").is_file())
        self.assertEqual(before,self.path.read_bytes())

    def test_exact_yenisei_case(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE osm_segments SET length_m=103768245.32792172,upstream_unique_km=103768.24532792172,river_index=17,raw_index=17 WHERE fid=1")
            db.execute("UPDATE osm_segments SET length_m=12482.94068684376,upstream_unique_km=12.48294068684376 WHERE fid=2")
        c.night.save(self.run.parent/"done.json",dict(id=str(c.YEN),empty=False,
                     sha256=c.night.sha(self.path),version="run-1"))
        report = c.audit(self.base,self.out)
        self.assertEqual((report["resolved"],report["joined"],report["new_issues"]),(1,1,0))
        self.assertEqual(report["yenisei"]["corrected"],17)
        self.assertAlmostEqual(report["yenisei"]["corrected_km"],103780.72826860857)

    def test_reuse_verified_outlines(self):
        r = dict(basin=c.YEN,wikidata="Q1",name="test")
        c.night.save(self.base/"inputs.json",dict(osm={"date":"snapshot"}))
        c.night.save(self.base/f"lake-{c.YEN}.json",[dict(rule=r,error="invalid")])
        c.night.save(self.out/"lake-results.json",dict(source=self.base.name,osm={"date":"snapshot"},
            lakes=[dict(lake="test",wikidata="Q1",repair_pct=0)]))
        geom = dict(type="Polygon",coordinates=[[[87,62],[89,62],[89,64],[87,64],[87,62]]])
        c.night.save(self.out/"outlines.geojson",dict(features=[dict(properties=dict(name="test"),geometry=geom)]))
        result = recheck_water.lake_shapes(self.base,[r],None,self.out,self.out)
        self.assertEqual(result["Q1"]["geometry"],geom)
        c.night.save(self.base/"inputs.json",dict(osm={"date":"other"}))
        with self.assertRaises(ValueError):
            recheck_water.lake_shapes(self.base,[r],None,self.out,self.out)
