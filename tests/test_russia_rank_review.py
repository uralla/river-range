import importlib.util
from pathlib import Path
import tempfile
import unittest

from osgeo import ogr

spec = importlib.util.spec_from_file_location(
    "russia_rank_review", Path(__file__).resolve().parents[1] / "tools/russia_rank_review.py")
review = importlib.util.module_from_spec(spec)
spec.loader.exec_module(review)


class RankReviewTest(unittest.TestCase):
    def test_exact_directional_pair_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "ranked.gpkg"
            db = ogr.GetDriverByName("GPKG").CreateDataSource(str(path))
            layer = db.CreateLayer("osm_segments", geom_type=ogr.wkbLineString)
            for field, kind in (("osm_id", ogr.OFTInteger64), ("name", ogr.OFTString),
                                ("basin_id", ogr.OFTString), ("river_index", ogr.OFTInteger),
                                ("waterway", ogr.OFTString)):
                layer.CreateField(ogr.FieldDefn(field, kind))

            def add(way, name, basin, rank, first, last, kind="river"):
                f = ogr.Feature(layer.GetLayerDefn())
                for key, value in zip(("osm_id", "name", "basin_id", "river_index", "waterway"),
                                      (way, name, basin, rank, kind)):
                    f.SetField(key, value)
                geom = ogr.Geometry(ogr.wkbLineString)
                for x in (first, last):
                    geom.AddPoint_2D(x, 54)
                f.SetGeometry(geom)
                self.assertEqual(layer.CreateFeature(f), 0)

            add(10, "Инзер", "a", 12, 55, 56)
            add(10, "Инзер", "b", 1, 56, 57)
            add(10, "Инзер", "b", 11, 57, 58)
            add(10, "Инзер", "c", 2, 58, 59)
            add(20, "Дёма", "a", 12, 55, 56)
            add(20, "Дёма", "a", 1, 56, 57)  # same basin
            add(30, "Сим", "a", 12, 55, 56)
            add(30, "Сим", "b", 1, 56, 57)
            add(30, "Сим", "b", 2, 56, 58)  # ambiguous
            add(40, "Урал", "a", 12, 55, 56)
            add(40, "Урал", "b", 1, 56.00001, 57)  # near, not exact
            add(50, "Кама", "a", 12, 55, 56)
            add(51, "Кама", "b", 1, 56, 57)  # other OSM way
            layer = db = None

            result = review.audit(path)
            self.assertEqual(result["stats"]["candidate_drops"], 2)
            self.assertEqual(result["stats"]["ambiguous_same_way"], 1)
            self.assertEqual(len(result["features"]), 1)
            full = review.audit(path, 1, 1, full=True)
            self.assertEqual(len(full["features"]), 2)
            self.assertIsNone(full["criteria"]["limit"])
            point = result["features"][0]
            self.assertEqual(point["geometry"]["coordinates"], (56., 54.))
            self.assertEqual(point["properties"]["drop"], 11)


if __name__ == "__main__":
    unittest.main()
