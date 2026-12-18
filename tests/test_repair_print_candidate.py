import sys
import tempfile
import unittest
from pathlib import Path
from osgeo import ogr

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"tools"))
from repair_print_candidate import repair_index, reason


class TestRepair(unittest.TestCase):
    def test_exact_match(self):
        ogr.UseExceptions()
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)/"test.gpkg"
            ds = ogr.GetDriverByName("GPKG").CreateDataSource(str(p))
            layer = ds.CreateLayer("main",geom_type=ogr.wkbLineString)
            for name in ("basin_id","osm_id","waterway","isolated","river_index"):
                layer.CreateField(ogr.FieldDefn(name,ogr.OFTInteger if name in
                                  ("isolated","river_index") else ogr.OFTString))
            for i,wkt in enumerate(("179 68,180 68","-180 68,-179 68","179 69,180 69")):
                f = ogr.Feature(layer.GetLayerDefn())
                f.SetGeometry(ogr.CreateGeometryFromWkt("LINESTRING ("+wkt+")"))
                f["basin_id"] = str(1+i%2)
                f["osm_id"] = str(10+i%2)
                f["waterway"] = "river"
                f["river_index"] = 9
                f["isolated"] = 1
                layer.CreateFeature(f)
            f = layer = ds = None
            pair = dict(upstream=[dict(basin="1",way="10",x=180,lat=68,gpkg=9)],
                        downstream=[dict(basin="2",way="11",x=-180,lat=68,gpkg=9)])
            with self.assertRaises(ValueError):
                repair_index(p,[dict(pair,downstream=[dict(pair["downstream"][0],gpkg=1)])])
            self.assertEqual(len(repair_index(p,[pair])),2)
            self.assertEqual(repair_index(p,[pair]),[])
            ds = ogr.Open(str(p))
            self.assertEqual([(r["isolated"],r["river_index"]) for r in ds.GetLayer(0)],
                             [(None,9),(None,9),(1,9)])
            ds = None

    def test_metrics(self):
        self.assertEqual(reason(dict(length_m=100,upstream_unique_km=.01),0),
                         "total_shorter_than_segment")
        self.assertEqual(reason(dict(length_m=None,upstream_unique_km=1),0),"missing_metric")
