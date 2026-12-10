import sys
import unittest
from pathlib import Path
from osgeo import ogr
ogr.UseExceptions()
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "web"))
from isolation import isolated_segments


class IsolationTest(unittest.TestCase):
    def test_isolated_but_not_headwater_or_boundary_cut(self):
        ds = ogr.GetDriverByName("Memory").CreateDataSource("")
        layer = ds.CreateLayer("network", None, ogr.wkbLineString)
        fields = {"node_from","node_to","braid_id"}
        for name in sorted(fields):
            layer.CreateField(ogr.FieldDefn(name, ogr.OFTInteger))
        for fid, (a,b,braid,wkt) in enumerate((
            (1,2,0,"LINESTRING (0 0,1 0)"),   # truly isolated
            (3,4,0,"LINESTRING (0 1,1 1)"),   # source joins at node 4
            (4,5,0,"LINESTRING (1 1,2 1)"),
            (6,7,0,"LINESTRING (0 2,1 2)"),   # coincides with another vertex, but not graph ID
            (8,9,0,"LINESTRING (1 1.5,1 2,2 3)"),
            (0,10,0,"LINESTRING (0 5,1 5)"),  # no topology known at the start
            (11,12,1,"LINESTRING (0 6,1 6)"), # mapped as a braid
        )):
            f = ogr.Feature(layer.GetLayerDefn())
            f.SetFID(fid)
            for name,val in zip(("node_from","node_to","braid_id"), (a,b,braid)):
                f.SetField(name,val)
            f.SetGeometry(ogr.CreateGeometryFromWkt(wkt))
            self.assertEqual(layer.CreateFeature(f), 0)
        self.assertEqual(isolated_segments(layer,fields), {0})
        self.assertIsNone(isolated_segments(layer,{"rank"}))


if __name__ == "__main__":
    unittest.main()
