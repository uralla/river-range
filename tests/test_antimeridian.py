"""Regression for a river crossing the antimeridian in a sliced GeoPackage."""
from pathlib import Path
import json
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src/pipeline"))
import merge_water_lines
import run_ural
from gpkg_io import Writer
from water_geometry import parts, topology_xy, wrap_line


class AntimeridianTest(unittest.TestCase):
    def test_split_both_directions(self):
        points = [(179.75, 65), (-179.75, 65.25)]
        expected = [[points[0], (180, 65.125)], [(-180, 65.125), points[1]]]
        self.assertEqual(list(wrap_line(points)), expected)
        self.assertEqual(list(wrap_line(points[::-1])), [x[::-1] for x in expected[::-1]])
        self.assertEqual(list(wrap_line([(180, 65), (-179.9, 65)])),
                         [[(-180, 65), (-179.9, 65)]])
        self.assertEqual(list(wrap_line([(179.9, 65), (-180, 65)])),
                         [[(179.9, 65), (180, 65)]])
        self.assertEqual(list(wrap_line([(180, 65), (-180, 65.1)])),
                         [[(180, 65), (180, 65.1)]])
        self.assertNotEqual(topology_xy((-179.999999, 65)), topology_xy((180, 65)))

    def test_rank_and_print_seam(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "source.gpkg"
            w = Writer(source)
            layer = "lines__water_lines"
            w.layer(layer, [(k, "TEXT") for k in ("osm_id", "name", "waterway", "basin_id")])
            # Cross in the same catchment; never join another catchment or a nearby river.
            for oid, basin, coords in [
                ("a", "1", [(179.94, 65), (180, 65)]),
                ("b", "1", [(-180, 65), (-179.999, 65)]),
                ("c", "2", [(-180, 65), (-179.999, 65)]),
                ("d", "1", [(-180, 65.000001), (-179.999, 65.000001)]),
            ]:
                w.put(layer, coords, [oid, "Река", "river", basin])
            w.db.execute(f"ALTER TABLE {layer} RENAME COLUMN fid TO _extract_fid")
            w.db.execute(f"ALTER TABLE {layer} RENAME COLUMN geom TO _extract_geom")
            w.db.execute("UPDATE gpkg_geometry_columns SET column_name='_extract_geom'")
            w.close()
            run_ural.count_vertices(source, root)
            run_ural.split(source, root)
            run_ural.rank(root)
            stats = json.loads((root / "split-summary.json").read_text())
            self.assertEqual(stats["antimeridian_shared_nodes"], 1)
            self.assertEqual(stats["antimeridian_river_junctions"], 1)
            ranked = root / "01-ranked.gpkg"
            with sqlite3.connect(ranked) as db:
                rows = {r[0]:r[1:] for r in db.execute(
                    "SELECT osm_id,node_from,node_to,river_index,upstream_unique_km,length_m FROM osm_segments")}
            w, e, foreign, nearby = (rows[k] for k in "abcd")
            self.assertEqual(w[1], e[0])
            self.assertNotEqual(w[1], foreign[0])
            self.assertNotEqual(w[1], nearby[0])
            self.assertGreater(e[2], foreign[2])
            self.assertGreaterEqual(e[2], w[2])
            self.assertAlmostEqual(e[3], (w[4] + e[4]) / 1000)
            # Force identical print classifications so the seam barrier, not a rank change, stops merging.
            with sqlite3.connect(ranked) as db:
                db.execute("UPDATE osm_segments SET river_index=? WHERE osm_id=\x27a\x27", (e[2],))
            merged = root / "merged"
            merge_water_lines.merge(ranked, merged)
            with sqlite3.connect(merged / "02-merged.gpkg") as db:
                lines = [parts(blob)[0] for (blob,) in db.execute("SELECT geom FROM water_lines_merged")]
            self.assertEqual(len(lines), 4)
            self.assertTrue(all(max(x for x, _ in line)-min(x for x, _ in line)<1 for line in lines))


if __name__ == "__main__":
    unittest.main()
