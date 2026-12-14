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

    def test_fragment_order(self):
        points = [[(i,0) for i in range(6)]]
        p = dict(parent_x=3,parent_y=0,child_x=2,child_y=0)
        self.assertEqual(gaps.direction(points,p,(4,0),(1,0)), "pair_reversed")
        self.assertEqual(gaps.direction(points,p,(2,0),(1,0)), "fragment_reversed")

    def test_preview_other_stream(self):
        ds = ogr.GetDriverByName("Memory").CreateDataSource("stream")
        layer = ds.CreateLayer("waterways",geom_type=ogr.wkbLineString)
        layer.CreateField(ogr.FieldDefn("osm_id",ogr.OFTString))
        p = dict(cause="outside",direction="forward",path_m=50,gate=False,join=False,
                 rank_drop=True,loss=True,way="1",from_way="1")
        points = [(40,60),(40.00045,60.0001),(40.0009,60)]
        mask = ogr.CreateGeometryFromWkt("POLYGON ((39 59,41 59,41 60,39 60,39 59))")
        self.assertIsNotNone(gaps.proposal(points,p,layer,mask))
        other = ogr.Feature(layer.GetLayerDefn())
        other["osm_id"] = "2"
        other.SetGeometry(ogr.CreateGeometryFromWkt("LINESTRING (40.00045 60,40.00045 60.001)"))
        layer.CreateFeature(other)
        self.assertIsNone(gaps.proposal(points,p,layer,mask))
        self.assertEqual(p["mask_review"],"other_waterway")
