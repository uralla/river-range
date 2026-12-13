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
