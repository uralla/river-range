"""Regression for coloring shared basin edges before MVT tiling."""
import sys
import tempfile
import unittest
from pathlib import Path

from osgeo import ogr

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "web"))
from publish_qa_context import color_neighbors, color_subbasins, projection, shared_edges


class BasinColors(unittest.TestCase):
    def test_neighbor_edges_and_stable_colors(self):
        with tempfile.TemporaryDirectory() as work:
            db = ogr.GetDriverByName("GPKG").CreateDataSource(str(Path(work) / "basins.gpkg"))
            layer = db.CreateLayer("sub", projection(), ogr.wkbMultiPolygon)
            layer.CreateField(ogr.FieldDefn("id", ogr.OFTString))
            layer.CreateField(ogr.FieldDefn("tone", ogr.OFTInteger))
            def add(name, x, y):
                shape = ogr.CreateGeometryFromWkt(
                    f"MULTIPOLYGON ((({x} {y},{x+1} {y},{x+1} {y+1},{x} {y+1},{x} {y})))"
                )
                f = ogr.Feature(layer.GetLayerDefn())
                f["id"] = name
                f.SetGeometry(shape)
                layer.CreateFeature(f)
            add("a", 0, 0)
            add("b", 1, 0)
            add("c", 1, 1)
            add("d", 3, 0)
            expected = {"a":{"b"}, "b":{"a","c"}, "c":{"b"}, "d":set()}
            self.assertEqual(shared_edges(layer), expected)
            colors = color_neighbors(expected)
            self.assertEqual(colors, color_neighbors(dict(reversed(list(expected.items())))))
            self.assertNotEqual(colors["a"], colors["b"])
            self.assertNotEqual(colors["b"], colors["c"])
            color_subbasins(layer)
            self.assertEqual({f["id"]: f["tone"] for f in layer}, colors)
            layer = db = None


if __name__ == "__main__":
    unittest.main()
