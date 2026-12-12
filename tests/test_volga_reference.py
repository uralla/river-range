from contextlib import closing
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))


class Reference(unittest.TestCase):
    def test_bundle(self):
        subprocess.run([sys.executable, ROOT/"tools/build_pipeline.py", "--check"], check=True)

    def test_inventory(self):
        from volga_audit import inventory
        with tempfile.TemporaryDirectory() as tmp:
            src, dst = Path(tmp)/"source", Path(tmp)/"inventory"
            with closing(sqlite3.connect(src)) as db:
                db.executescript("""
                    CREATE TABLE waterways(fid,osm_id,name,waterway);
                    INSERT INTO waterways VALUES(1,123,'Свияга','river'),(2,124,NULL,'stream');
                """)
            self.assertEqual(inventory(src,dst)["lines"], {"river":1,"stream":1})
            with closing(sqlite3.connect(dst)) as db:
                self.assertEqual(db.execute("SELECT count(*) FROM candidates").fetchone()[0], 2)

    def test_native(self):
        try:
            from volga_osm import snapshot
        except ModuleNotFoundError as e:
            if e.name == "osmium":
                self.skipTest("Optional pyosmium")
            raise
        with tempfile.TemporaryDirectory() as tmp:
            src, inv, dst = (Path(tmp)/n for n in ("sample.osm","inv","native"))
            src.write_text("""<osm version="0.6">
            <way id="1" version="3"><nd ref="77"/><nd ref="88"/></way>
            <relation id="123" version="2"><member type="way" ref="1" role="main_stream"/>
            <member type="way" ref="3" role="side_stream"/><tag k="type" v="waterway"/>
            </relation></osm>""")
            with closing(sqlite3.connect(inv)) as db:
                db.executescript("CREATE TABLE ways(way_id); INSERT INTO ways VALUES('1'),('2');")
            snapshot(inv,src,dst)
            with closing(sqlite3.connect(dst)) as db:
                self.assertEqual(json.loads(db.execute("SELECT nodes FROM ways").fetchone()[0]), [77,88])
                self.assertEqual(db.execute("SELECT way_id FROM missing").fetchall(), [(2,)])
                self.assertEqual(db.execute("SELECT role,local FROM members ORDER BY position").fetchall(),
                                 [("main_stream",1),("side_stream",0)])
            with self.assertRaises(FileExistsError):
                snapshot(inv,src,dst)

    def test_volga_pair(self):
        from osgeo import ogr, osr
        from volga_audit import run
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root/"basin").mkdir()
            with closing(sqlite3.connect(root/"basin/raw-waterways.gpkg")) as db:
                db.executescript("""CREATE TABLE waterways(fid,osm_id,name,waterway);
                    INSERT INTO waterways VALUES(1,'27308495','Волга','river');""")
            srs = osr.SpatialReference()
            srs.ImportFromEPSG(4326)
            for mode in ("fine","coarse"):
                target = root/mode/"01-ranked"
                target.mkdir(parents=True)
                db = ogr.GetDriverByName("GPKG").CreateDataSource(str(target/"01-ranked.gpkg"))
                layer = db.CreateLayer("osm_segments", srs, ogr.wkbLineString)
                for name in "osm_id name waterway basin_id rank_status".split():
                    layer.CreateField(ogr.FieldDefn(name,ogr.OFTString))
                for name in "river_index node_from node_to braid_id upstream_unique_km index_raised".split():
                    layer.CreateField(ogr.FieldDefn(name,ogr.OFTInteger))
                for i in range(13):
                    f = ogr.Feature(layer.GetLayerDefn())
                    for key, value in dict(osm_id="27308495",name="Волга",waterway="river",
                                           basin_id=str(i+1),rank_status="normal",node_from=i,node_to=i+1,
                                           upstream_unique_km=100+i,river_index=13-i if mode=="fine" else 7).items():
                        f.SetField(key,value)
                    g = ogr.Geometry(ogr.wkbLineString)
                    for x in (i,i+1):
                        g.AddPoint_2D(44+x/1000,56.324)
                    f.SetGeometry(g)
                    self.assertEqual(layer.CreateFeature(f),0)
                f = layer = db = None
            run(root,root/"result")
            report = json.loads((root/"result/summary.json").read_text())
            self.assertEqual(report["comparison"], {"continuous_in_coarse":12})
            with self.assertRaises(FileExistsError):
                run(root,root/"result")
