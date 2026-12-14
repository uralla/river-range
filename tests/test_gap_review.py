import sys
import unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"tools"))
import gap_review as gaps
from osgeo import ogr


class GapTest(unittest.TestCase):
    def test_bend(self):
        mask = ogr.CreateGeometryFromWkt("POLYGON ((0 0,4 0,4 4,0 4,0 0),(1 1,3 1,3 3,1 3,1 1))")
        lines = [[(0,0),(2,2),(4,0)]]
        a,b = (.5,.5),(3.5,.5)
        _, path = gaps.source_path(lines,a,b)
        self.assertEqual(gaps.classify(path,mask)["cause"],"partial")
        self.assertEqual(gaps.classify([a,b],mask)["cause"],"inside")
        self.assertEqual(gaps.classify([(1,1),(3,1)],mask)["cause"],"boundary")
        self.assertEqual(gaps.source_path(lines,b,a)[0],"reversed")
        self.assertEqual(gaps.source_path(lines*2,a,b)[0],"ambiguous")
        self.assertEqual(gaps.source_path([[a,(1,1)],[(3,1),b]],a,b)[0],"source_split")

    def test_index_to_qgis(self):
        import tempfile
        from gpkg_io import Writer
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root/"masks").mkdir()
            w = Writer(root/"waterways.gpkg")
            w.layer("waterways",[("osm_id","TEXT")])
            w.put("waterways",[(0,0),(2,2),(4,0)],["123"])
            w.close()
            gaps.night.planet.mask_geometry(root/"masks/1.geojson",
                ogr.CreateGeometryFromWkt("POLYGON ((0 0,4 0,4 1,0 1,0 0))"))
            item = dict(properties=dict(kind="way_gap", basin="1", way="123",
                                        from_lon=.5,from_lat=.5),geometry=dict(coordinates=[3.5,.5]))
            self.assertEqual(gaps.review(root,root,[item]),{"partial":1})
            layer = gaps.night.read(root/"gap-paths.geojson")
            self.assertEqual(layer["features"][0]["geometry"]["coordinates"][1],[2,2])
