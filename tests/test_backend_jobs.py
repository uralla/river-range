import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from backend import jobs


def mock_raw(path):
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE waterways (osm_id, waterway, other_tags)")
        db.execute("INSERT INTO waterways VALUES ('123','river','')")
        db.execute("CREATE TABLE gpkg_geometry_columns (table_name, srs_id, geometry_type_name)")
        db.execute("INSERT INTO gpkg_geometry_columns VALUES ('waterways',4326,'MULTILINESTRING')")


def mock_relief(output, release, *, published=False):
    entry = output / "relief-tiles" / release if published else output / release
    entry.mkdir(parents=True)
    (entry / "credit.txt").write_text("Local terrain")
    for zoom in range(8, 11):
        column = entry / str(zoom) / "1"
        column.mkdir(parents=True)
        (column / "2.png").write_bytes(jobs.PNG)
    (output / "relief-tiles.json").write_text(json.dumps({
        "release": release, "format": "png", "minzoom": 8, "maxzoom": 10,
        "tiles": {str(z): 1 for z in range(8, 11)},
    }))


class JobTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        home = Path(temp.name)
        self.root = home / "application root"
        self.root.mkdir()
        self.repo = home / "git checkout"
        self.repo.mkdir()
        (self.repo / "extract_waterways.py").write_text("# test extractor\n")
        self.pbf = home / "source PBF.osm.pbf"
        self.pbf.write_bytes(b"fixture")
        self.dem = home / "sample DEM"
        self.dem.mkdir()
        self.config = {"root": self.root, "pbf": self.pbf, "dem": self.dem, "python": sys.executable}
        self.work = self.root / "work"
        self.runs = self.work / "backend" / "runs"
        self.runs.mkdir(parents=True)
        self.hydro = self.work / "data" / "static"
        self.hydro.mkdir(parents=True)
        for region in jobs.REGIONS:
            (self.hydro / f"hydrobasins-{region}-lev08-valid.gpkg").write_bytes(b"fixture L08")
        self.calls = []
        self.feature_count = 1

    def folder(self, name):
        out = self.runs / name
        out.mkdir()
        return out

    def command(self, python, script, *args, cwd):
        self.assertEqual(python, Path(sys.executable))
        self.assertEqual(cwd, self.root)
        self.calls.append((script.name, args))
        name = script.name
        if name == "extract_waterways.py":
            self.assertEqual(Path(args[0]), self.pbf)
            mock_raw(args[1])
        elif name == "water_print_pipeline.py":
            self.assertIn("--offline", args)
            self.assertIn("--rank-only", args)
            self.assertTrue(jobs._valid_raw(args[0]))
            target = args[args.index("--output") + 1] / jobs.RANKED
            target.parent.mkdir(parents=True)
            target.write_bytes(b"ranked")
            (target.parents[1] / "rank-pass-summary.json").write_text(json.dumps({
                "status": "RANKED_REQUIRES_MAP_REVIEW",
                "ranking": {"natural_segments": 2, "fixed_rank_streams": 3},
            }))
        elif name == "large_basins.py":
            self.assertEqual(len(args), 5)
            args[0].write_bytes(b"catchments")
        elif name == "russia_rank_review.py":
            self.assertEqual(args[0].parent.parent.name, "fine")
            args[1].write_text(json.dumps({"type": "FeatureCollection", "features": [{}] * self.feature_count,
                                           "stats": {"checked_upstream_endpoints": 1}}))
        elif name == "russia_coarse_review.py":
            self.assertEqual(args[1].parent, args[3].parents[2])
            self.assertEqual(args[3].parents[1].name, "fine")
            self.assertEqual(args[4].parents[1].name, "coarse")
            args[-1].write_text(json.dumps({"type": "FeatureCollection", "features": [{}] * self.feature_count,
                                           "summary": {"fixture": 1}}))
        elif name == "build_relief_tiles.py":
            self.assertEqual(args[0], "build")
            self.assertEqual(args[args.index("--dem-dir") + 1], self.dem)
            self.assertTrue(jobs._valid_raw(args[args.index("--waterways") + 1]))
            mock_relief(args[args.index("--output") + 1], args[args.index("--release") + 1])
        else:
            self.fail(f"unexpected script: {script}")

    def execute(self, name, **kwargs):
        job = name.split("-", 1)[0]
        with (patch.object(jobs, "_command", side_effect=self.command),
              patch.object(jobs, "_need_extraction_space"),
              patch.object(jobs, "read_pbf_snapshot",
                           return_value={"timestamp": "2026-11-03T23:59:59Z", "date": "2026-11-03"})):
            return jobs.run(self.repo, self.config, job, self.folder(name), **kwargs)

    def test_prepare_only_and_fresh_fids(self):
        result = self.execute("rivers-001")
        self.assertFalse(result["published"])
        self.assertEqual(result["osm_snapshot"]["date"], "2026-11-03")
        self.assertEqual(result["status"], "prepared")
        self.assertEqual(result["qa"], "compared")
        self.assertEqual(result["qa_count"], 1)
        self.assertEqual(result["counts"]["coarse"], {"river_segments": 2, "rank_one_streams": 3})
        self.assertEqual(result["audit_stats"]["checked_upstream_endpoints"], 1)
        self.assertEqual([x[0] for x in self.calls], [
            "extract_waterways.py", "water_print_pipeline.py", "large_basins.py",
            "water_print_pipeline.py", "russia_rank_review.py", "russia_coarse_review.py",
        ])
        self.assertEqual(self.calls[1][1].count("--basins"), 4)
        self.assertEqual(self.calls[3][1].count("--basins"), 1)
        self.assertEqual(self.calls[4][1][1], self.calls[5][1][1])
        self.assertEqual(self.calls[4][1][0], self.calls[5][1][3])
        self.assertTrue(Path(result["coarse"]).is_file())
        self.assertFalse((self.work / "map-http").exists())

    def test_raw_cache_reuse_requires_same_pbf_and_extractor(self):
        first = self.execute("rivers-001")
        second = self.execute("rivers-002")
        self.assertTrue(second["raw_reused"])
        self.assertEqual(first["raw"], second["raw"])
        self.pbf.write_bytes(b"replacement with distinct stat")
        third = self.execute("rivers-003")
        self.assertFalse(third["raw_reused"])
        self.assertNotEqual(second["raw"], third["raw"])
        (self.repo / "extract_waterways.py").write_text("# fixture extractor changed\n")
        fourth = self.execute("rivers-004")
        self.assertFalse(fourth["raw_reused"])

    def test_no_candidates_is_valid_and_compare_does_not_run(self):
        self.feature_count = 0
        result = self.execute("rivers-001")
        self.assertEqual(result["qa"], "no_candidates")
        self.assertEqual(result["qa_count"], 0)
        self.assertEqual(jobs._json(Path(result["comparison"]))["features"], [])
        self.assertNotIn("russia_coarse_review.py", [x[0] for x in self.calls])

    def test_missing_l08_raises_before_heavy_commands(self):
        (self.hydro / "hydrobasins-ar-lev08-valid.gpkg").unlink()
        with self.assertRaisesRegex(ValueError, "hydrobasins-ar-lev08-valid.gpkg"):
            self.execute("rivers-001")
        self.assertEqual(self.calls, [])

    def test_insufficient_disk_aborts_before_extraction(self):
        class Usage:
            free = 1024
        with (patch.object(jobs.shutil, "disk_usage", return_value=Usage()),
              patch.object(jobs, "read_pbf_snapshot", return_value=None),
              patch.object(jobs, "_command", side_effect=self.command)):
            with self.assertRaisesRegex(ValueError, "Недостаточно места"):
                jobs.run(self.repo, self.config, "rivers", self.folder("rivers-disk"))
        self.assertEqual(self.calls, [])

    def test_ready_legacy_relief_is_reused_and_force_builds_locally(self):
        old = self.work / "relief-russia.legacy" / "result"
        mock_relief(old, "russia-relief-original")
        outcome = self.execute("relief-001")
        self.assertEqual(outcome["relief_staged"], str(old))
        self.assertTrue(outcome["reused"])
        self.assertEqual(self.calls, [])
        self.execute("rivers-002")
        self.calls.clear()
        outcome = self.execute("relief-00_3", force=True)
        self.assertEqual(outcome["status"], "prepared")
        self.assertFalse(outcome["published"])
        self.assertEqual([x[0] for x in self.calls], ["build_relief_tiles.py"])
        self.assertTrue((old / "relief-tiles.json").is_file())
        self.assertFalse((self.work / "map-http").exists())

    def test_published_relief_is_detected_without_rebuilding(self):
        mock_relief(self.work / "map-http", "published-terrain", published=True)
        outcome = self.execute("relief-001")
        self.assertEqual(outcome["status"], "already_published")
        self.assertIsNone(outcome["relief_staged"])
        self.assertTrue(outcome["published"])
        self.assertEqual(self.calls, [])

    def test_relief_uses_prior_completed_raw_when_pbf_disappears(self):
        rivers = self.execute("rivers-001")
        self.pbf.unlink()
        outcome = self.execute("relief-002")
        self.assertEqual(outcome["raw"], rivers["raw"])

    def test_relief_refuses_unverified_historical_raw_by_default(self):
        old = self.work / "russia-extract.legacy"
        old.mkdir()
        raw = old / "waterways.gpkg"
        mock_raw(raw)
        with self.assertRaisesRegex(ValueError, "готовый исходный waterways"):
            self.execute("relief-001")
        self.assertEqual(self.calls, [])
        self.config["relief_waterways"] = raw
        self.assertEqual(self.execute("relief-002")["raw"], str(raw))


if __name__ == "__main__":
    unittest.main()
