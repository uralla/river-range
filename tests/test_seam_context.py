import sys
import unittest
from pathlib import Path
from osgeo import ogr

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "web"))
from seam_context import groups, stitch
from publish_qa_context import color_neighbors, projection, shared_edges


class SeamTest(unittest.TestCase):
    def test_ambiguous(self):
        with self.assertRaises(ValueError):
            groups([("a",180,50,51),("b",180,51,52),("c",-180,50,52)], [51])

    def test_keep_unverified_border(self):
        db = ogr.GetDriverByName("Memory").CreateDataSource("")
        layer = db.CreateLayer("sub", projection(), ogr.wkbPolygon)
        layer.CreateField(ogr.FieldDefn("id",ogr.OFTString))
        layer.CreateField(ogr.FieldDefn("tone",ogr.OFTInteger))
        for k,x,a,b in [("a",180,50,52),("b",-180,50,51),("c",-180,51,52)]:
            y = 179 if x>0 else -179
            f = ogr.Feature(layer.GetLayerDefn())
            f["id"] = k
            f.SetGeometry(ogr.CreateGeometryFromWkt(
                f"POLYGON (({x} {a},{x} {b},{y} {b},{y} {a},{x} {a}))"))
            layer.CreateFeature(f)
        stitch(db,layer,"sub",[{"lat":50.5}],shared_edges(layer),color_neighbors)
        tones = {f["id"]: f["tone"] for f in layer}
        self.assertEqual(tones["a"],tones["b"])
        self.assertNotEqual(tones["a"],tones["c"])
        borders = [f.GetGeometryRef().Clone() for f in db.GetLayerByName("sub_border")]
        self.assertEqual(len(borders),2)
        for x in (-180,180):
            self.assertFalse(any(g.Intersects(ogr.CreateGeometryFromWkt(f"POINT ({x} 50.5)")) for g in borders))
        self.assertTrue(any(g.Intersects(ogr.CreateGeometryFromWkt("POINT (180 51.5)")) for g in borders))
