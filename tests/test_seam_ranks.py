import sys
import unittest
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"web"))
from osgeo import ogr
from seam_ranks import constraints, limits, summarize


class TestSeamRanks(unittest.TestCase):
    def pair(self):
        def row(x,side,rank):
            return dict(x=x,lat=65,way="9",basin=str(x),side=side,gpkg=rank,
                        index=rank,isolated=False,z12=rank,isolated_z12=False)
        return {"upstream":[row(180,"upstream",10)],"downstream":[row(-180,"downstream",11)]}

    def test_only_confirmed(self):
        rules = constraints([self.pair()])
        row = dict(waterway="river",basin_id="-180",osm_id="9")
        geom = ogr.CreateGeometryFromWkt("LINESTRING (-180 65,-179 65)")
        self.assertEqual(limits(row,geom,rules),10)
        row["osm_id"]="10"
        self.assertIsNone(limits(row,geom,rules))

    def test_source_drop(self):
        p = self.pair()
        p["downstream"][0]["gpkg"]=3
        with self.assertRaises(ValueError):
            constraints([p])

    def test_independent_levels(self):
        p = self.pair()
        p["downstream"][0].update(index=1,z12=2,isolated=True)
        issues = summarize("test",[p],[],[12])["issues"]
        self.assertEqual(set(issues),{"drop_index","drop_z12","isolated","mismatch_z12"})

    def test_missing_is_unknown(self):
        p = self.pair()
        del p["upstream"][0]["z12"]
        self.assertEqual(summarize("test",[p],[],[12])["issues"],{"missing_z12":1})
