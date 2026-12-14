from contextlib import closing
import json
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"tools"))
import night_basins as night
import lake_transfer as lake
from gpkg_io import Writer

RULE = json.loads(lake.REFERENCE.read_text())[0]
SHAPE = dict(type="Polygon", coordinates=[[[1,0],[2,0],[2,1],[1,1],[1,0]]])


class LakeTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def db(self, extra=()):
        path = self.root / "test.gpkg"
        w = Writer(path)
        fields = "node_from node_to length_m osm_id raw_index river_index upstream_unique_km braid_id name rank_status waterway headwater_hint index_raised"
        w.layer("osm_segments", [(k, "TEXT" if k in ("osm_id","name","rank_status","waterway") else "INTEGER")
                                 for k in fields.split()])
        coords = {1:(0,.5),2:(.5,.5),3:(1,.2),4:(1,.8),5:(2,.5),6:(3,.5),7:(4,.5),8:(2,.6)}
        for u,v,km,total,name in [(1,2,20,20,"Селенга"),(2,3,2,22,"а"),(2,4,3,23,"б"),
                                 (5,6,1,1,"Ангара"),(6,7,1,2,"Ангара"), *extra]:
            w.put("osm_segments",[coords[u],coords[v]],[u,v,km*1000,str(v),1,1,total,None,name,"normal","river",1,0])
        w.close()
        return path

    def test_delta(self):
        path = self.db()
        with closing(sqlite3.connect(path)) as db:
            before = list(db.execute("SELECT fid,geom FROM osm_segments"))
        result = lake.apply(path,dict(rule=RULE,geometry=SHAPE),dict(gates=[]))
        self.assertEqual((result["before"],result["after"],result["after_km"]),(1,5,26))
        with closing(sqlite3.connect(path)) as db:
            self.assertEqual(before,list(db.execute("SELECT fid,geom FROM osm_segments")))
            self.assertEqual(db.execute("SELECT upstream_unique_km FROM osm_segments WHERE fid=5").fetchone(),(27,))
            self.assertIsNone(db.execute("SELECT headwater_hint FROM osm_segments WHERE fid=4").fetchone()[0])

    def test_ambiguous(self):
        path = self.db([(8,7,1,1,"Ангара")])
        before = path.read_bytes()
        result = lake.apply(path,dict(rule=RULE,geometry=SHAPE),dict(gates=[]))
        self.assertEqual(result["status"],"review")
        self.assertEqual(before,path.read_bytes())

    def test_wrong_control(self):
        result = lake.apply(self.db(),dict(rule=dict(RULE,control="Другая"),geometry=SHAPE),dict(gates=[]))
        self.assertEqual(result["status"],"review")

    def test_cycle(self):
        path = self.db([(7,3,1,3,"Ангара")])
        with self.assertRaises(ValueError):
            lake.apply(path,dict(rule=RULE,geometry=SHAPE),dict(gates=[]))

    @unittest.skipUnless(shutil.which("osmium"),"osmium")
    def test_pbf_relation(self):
        osm = self.root / "sample.osm"
        osm.write_text('''<osm version="0.6"><node id="1" lat="51" lon="104"/>
        <node id="2" lat="51" lon="105"/><node id="3" lat="52" lon="105"/>
        <way id="1"><nd ref="1"/><nd ref="2"/><nd ref="3"/><nd ref="1"/></way>
        <relation id="1"><member type="way" ref="1" role="outer"/>
        <tag k="type" v="multipolygon"/><tag k="natural" v="water"/>
        <tag k="wikidata" v="Q5513"/></relation></osm>''')
        pbf = self.root / "russia.osm.pbf"
        night.run("osmium","cat",osm,"-o",pbf)
        result = lake.extract(RULE,pbf,self.root,night.run)
        self.assertIn(result["geometry"]["type"],("Polygon","MultiPolygon"))

    @unittest.skipUnless(shutil.which("osmium"),"osmium")
    def test_geofabrik_basin(self):
        from contextlib import nullcontext
        from unittest.mock import patch, Mock
        import geofabrik
        try:
            from shapely import force_2d
            import pyproj
        except ImportError:
            self.skipTest("pipeline environment")
        mask = self.root / "masks"
        mask.mkdir()
        key = RULE["basin"]
        night.save(self.root/"inputs.json", {"boundaries":"static"})
        night.save(mask/"plan.json", {"ids":[key]})
        night.planet.mask_geometry(mask/f"{key}.geojson",
            lake.ogr.CreateGeometryFromWkt("POLYGON ((100 49,110 49,110 54,100 54,100 49))"))
        osm = self.root/"sample.osm"
        osm.write_text('''<osm version="0.6"><node id="1" lat="51" lon="104"/>
        <node id="2" lat="51" lon="105"/><node id="3" lat="52" lon="105"/>
        <node id="4" lat="51" lon="103"/><node id="5" lat="51" lon="106"/>
        <way id="1"><nd ref="1"/><nd ref="2"/><nd ref="3"/><nd ref="1"/></way>
        <way id="2"><nd ref="4"/><nd ref="1"/><tag k="waterway" v="river"/><tag k="name" v="Селенга"/></way>
        <way id="3"><nd ref="2"/><nd ref="5"/><tag k="waterway" v="river"/><tag k="name" v="Ангара"/></way>
        <relation id="1"><member type="way" ref="1" role="outer"/>
        <tag k="type" v="multipolygon"/><tag k="natural" v="water"/>
        <tag k="wikidata" v="Q5513"/></relation></osm>''')
        def pinned(report,keys,masks,tmp):
            night.run("osmium","cat",osm,"-o",tmp/"0.osm.pbf")
            return dict(russia=dict(timestamp="2026-12-10T00:00:00Z",md5="demo"))
        report = {"basins":{str(key):{"mask_sha256":night.sha(mask/f"{key}.geojson")}}}
        with patch.object(geofabrik,"acquire",pinned), patch.object(night,"guard",return_value=nullcontext()), \
                patch.object(night,"Manager",return_value=Mock(root=night.ROOT.parent)):
            geofabrik.trial(self.root,mask,report,[key])
        result = night.read(next(self.root.glob("*/basins/*/done.json")))
        self.assertEqual(result["lake"]["status"],"applied")
        self.assertGreater(result["lake"]["after"],result["lake"]["before"])

    def test_svir_partial_chain(self):
        path = self.db([(8,5,1,1,"Местная")])
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("UPDATE osm_segments SET name='Водла' WHERE fid=1")
            db.execute("UPDATE osm_segments SET name='Свирь', upstream_unique_km=2 WHERE fid=4")
            db.execute("UPDATE osm_segments SET node_from=10,name='Нева',upstream_unique_km=1 WHERE fid=5")
        rules = {r["wikidata"]:r for r in json.loads(lake.REFERENCE.read_text())}
        shape = dict(type="Polygon", coordinates=[[[3,.1],[3.5,.1],[3.5,.9],[3,.9],[3,.1]]])
        lakes = [dict(rule=rules["Q166162"],geometry=SHAPE), dict(rule=rules["Q15288"],geometry=shape)]
        first, last = lake.batch(path, lakes, dict(gates=[]))
        self.assertEqual((first["existing_fid"],first["added_km"],first["after_km"]), (6,25,27))
        self.assertEqual((last["upstream_fid"],last["after_km"]), (4,28))

    def test_unapproved_partial(self):
        path = self.db([(8,5,1,1,"Местная")])
        before = path.read_bytes()
        self.assertEqual(lake.apply(path,dict(rule=RULE, geometry=SHAPE),dict(gates=[]))["status"],"review")
        self.assertEqual(before,path.read_bytes())

    def test_chain(self):
        path = self.db()
        shape = dict(type="Polygon", coordinates=[[[3,.1],[3.5,.1],[3.5,.9],[3,.9],[3,.1]]])
        second = dict(name="Второе", wikidata="Q2", requires=RULE["wikidata"],
                      control="Ангара", outlet="Сток")
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("UPDATE osm_segments SET node_from=10,name='Сток',upstream_unique_km=1 WHERE fid=5")
        lakes = [dict(rule=RULE, geometry=SHAPE), dict(rule=second, geometry=shape)]
        first, last = lake.batch(path, lakes, dict(gates=[]))
        self.assertEqual(first["after_km"], 26)
        self.assertEqual(last["upstream_fid"], first["fid"])
        self.assertEqual(last["after_km"], 27)
        self.assertEqual(last["after"], 5)
        with closing(sqlite3.connect(path)) as db:
            self.assertEqual(db.execute("SELECT upstream_unique_km FROM osm_segments WHERE fid=4").fetchone(),(26,))

    def test_missing_dependency(self):
        path = self.db()
        lakes = [dict(rule=RULE, error="Нет контура"),
                 dict(rule=dict(RULE, wikidata="Q2", requires="Q5513"), geometry=SHAPE)]
        before = path.read_bytes()
        results = lake.batch(path, lakes, dict(gates=[]))
        self.assertEqual([r["status"] for r in results], ["review", "review"])
        self.assertEqual(path.read_bytes(), before)

    def test_production_and_survey(self):
        import geofabrik
        ids = [2080028310,3080001840,3080004740]
        for k, west in zip(ids,[30,80,100]):
            night.planet.mask_geometry(self.root/f"{k}.geojson", lake.ogr.CreateGeometryFromWkt(
                f"POLYGON (({west} 50,{west+10} 50,{west+10} 63,{west} 63,{west} 50))"))
        rules = geofabrik.production_rules(self.root, ids, ids)
        self.assertEqual([r["outlet"] for r in rules], ["Ангара","Свирь","Нева","Бия"])
        self.assertEqual(geofabrik.production_rules(self.root, ids, ids[:1]), rules[1:3])
        self.assertEqual([r["outlet"] for r in geofabrik.lake_plan(self.root,ids,"survey")],
                         ["Волхов","Волга"])

    def test_plan_and_partial_report(self):
        import geofabrik
        key = 123
        for k, west in [(key, 30), (3080001840, 80)]:
            night.planet.mask_geometry(self.root/f"{k}.geojson", lake.ogr.CreateGeometryFromWkt(
                f"POLYGON (({west} 60,{west+10} 60,{west+10} 63,{west} 63,{west} 60))"))
        rules = geofabrik.lake_plan(self.root, [key,3080001840])
        self.assertEqual([r["basin"] for r in rules], [key,key,3080001840])
        base = self.root/"trial"
        folder = base/"basins"/str(key)
        folder.mkdir(parents=True)
        night.save(folder/"failed.json", dict(error="test"))
        self.assertFalse(geofabrik.lake_summary(base, rules, "2026-12-10T00:00:00Z"))
        report = night.read(self.root/"lake-results.json")
        self.assertEqual(report,night.read(base/"lake-results.json"))
        self.assertEqual(report["lakes"][0]["reason"], "test")

    @unittest.skipUnless(shutil.which("osmium"), "osmium")
    def test_batch_from_pbf(self):
        from contextlib import nullcontext
        from unittest.mock import patch, Mock
        import geofabrik
        try:
            from shapely import force_2d
            import pyproj
        except ImportError:
            self.skipTest("pipeline environment")
        mask = self.root / "masks"
        mask.mkdir()
        keys = [123, 3080001840]
        night.save(self.root/"inputs.json", {"boundaries":"static"})
        night.save(mask/"plan.json", {"ids":keys})
        for key, x in zip(keys, [30, 80]):
            night.planet.mask_geometry(mask/f"{key}.geojson", lake.ogr.CreateGeometryFromWkt(
                f"POLYGON (({x} 59,{x+10} 59,{x+10} 64,{x} 64,{x} 59))"))
        rules = geofabrik.lake_plan(mask, keys)
        nodes, ways, relations = [], [], []
        def node(x, y=61):
            i = len(nodes)+1
            nodes.append(f'<node id="{i}" lat="{y}" lon="{x}"/>')
            return i
        def way(ids, tags=""):
            i = len(ways)+1
            refs = "".join(f'<nd ref="{n}"/>' for n in ids)
            ways.append(f'<way id="{i}">{refs}{tags}</way>')
            return i
        def river(u, v, name):
            way([u,v], f'<tag k="waterway" v="river"/><tag k="name" v="{name}"/>')
        for i, (x, rule) in enumerate(zip([35,32,85],rules), 1):
            a, b, c = node(x), node(x-1), node(x,62)
            w = way([a,b,c,a])
            relations.append(f'<relation id="{i}"><member type="way" ref="{w}" role="outer"/>'
                             '<tag k="type" v="multipolygon"/><tag k="natural" v="water"/>'
                             f'<tag k="wikidata" v="{rule["wikidata"]}"/></relation>')
            river(previous if i == 2 else node(x+2), a, rule["control"])
            if i != 1:
                river(b, node(x-1.1), rule["outlet"])
            previous = b
        osm = self.root/"sample.osm"
        osm.write_text('<osm version="0.6">' + ''.join(nodes+ways+relations) + '</osm>')
        def pinned(report,keys,masks,tmp):
            night.run("osmium","cat",osm,"-o",tmp/"0.osm.pbf")
            return dict(russia=dict(timestamp="2026-12-10T00:00:00Z",md5="demo"))
        report = {"basins":{str(k):{"mask_sha256":night.sha(mask/f"{k}.geojson")} for k in keys}}
        with patch.object(geofabrik,"acquire",pinned), patch.object(night,"guard",return_value=nullcontext()), \
                patch.object(night,"Manager",return_value=Mock(root=night.ROOT.parent)):
            geofabrik.trial(self.root,mask,report,keys,batch=rules)
            first = night.read(self.root/"lake-results.json")
            geofabrik.trial(self.root,mask,report,keys,batch=rules)
        self.assertEqual(first,night.read(self.root/"lake-results.json"))
        self.assertEqual(first["status"], "passed")
        onega, ladoga, teletskoe = first["lakes"]
        self.assertEqual(ladoga["upstream_fid"], onega["fid"])
        self.assertGreater(ladoga["after_km"],onega["after_km"])
        self.assertGreater(teletskoe["after"], teletskoe["before"])
        self.assertFalse((self.root/"candidate.json").exists())

    def test_existing_lake_connection(self):
        path = self.db()
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("UPDATE osm_segments SET node_to=5 WHERE fid=3")
            db.execute("UPDATE osm_segments SET upstream_unique_km=25 WHERE fid IN (4,5)")
        before = path.read_bytes()
        result = lake.apply(path,dict(rule=RULE,geometry=SHAPE),dict(gates=[]))
        self.assertEqual(result["status"],"connected")
        self.assertEqual(path.read_bytes(),before)
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("UPDATE osm_segments SET river_index=9 WHERE fid=3")
        result = lake.apply(path,dict(rule=RULE,geometry=SHAPE),dict(gates=[]))
        self.assertEqual(result["status"],"review")

    def test_repair(self):
        shape = dict(type="Polygon",coordinates=[[[0,0],[1,0],[1,1],[.5,1],[.5,.9],[.5,1],[0,1],[0,0]]])
        fixed = lake.polygon_record(RULE,shape)
        self.assertTrue(lake.ogr.CreateGeometryFromJson(json.dumps(fixed["geometry"])).IsValid())
        self.assertLessEqual(fixed["repair_pct"],.1)
        shape["coordinates"] = [[[0,0],[2,2],[0,2],[1,0],[0,0]]]
        with self.assertRaises(ValueError):
            lake.polygon_record(RULE,shape)
