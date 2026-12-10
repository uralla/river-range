import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from backend.osm_snapshot import for_build, read_pbf_snapshot, snapshot


class OSMSnapshotTests(unittest.TestCase):
    def test_reads_header_only_and_preserves_utc_date(self):
        pbf = Path("/data/russia-latest.osm.pbf")
        with patch("backend.osm_snapshot.subprocess.run") as run:
            run.return_value.stdout = '{"header":{"options":{"osmosis_replication_timestamp":"2026-11-03T23:59:59Z"}}}'
            self.assertEqual(read_pbf_snapshot(pbf), {
                "timestamp": "2026-11-03T23:59:59Z", "date": "2026-11-03"
            })
            self.assertEqual(run.call_args.args[0], ["osmium", "fileinfo", "-j", str(pbf)])
            run.return_value.stdout = '{"header":{"options":{"generator":"osmium"}}}'
            self.assertIsNone(read_pbf_snapshot(pbf))

    def test_invalid_calendar_date_rejected(self):
        with self.assertRaises(ValueError):
            snapshot("2026-02-29T13:00:00Z")

    def test_version_belongs_to_ranked_artifact_not_current_pbf(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)
            two = [path / f"{n}/01-ranked/01-ranked.gpkg" for n in ("fine", "coarse")]
            known = "2026-11-03T23:59:59Z"
            (path / "river-candidate.json").write_text(json.dumps({
                "job": "rivers", "status": "prepared", "fine": str(two[0]), "coarse": str(two[1]),
                "osm_snapshot": {"timestamp": known, "date": "ignored", "private_path": "/not/public"},
            }))
            for gpkg in two:
                self.assertEqual(for_build(gpkg), snapshot(known))
                with self.assertRaises(ValueError):
                    for_build(gpkg, "2026-12-10T00:00:00Z")
            unrelated = path / "legacy/01-ranked/01-ranked.gpkg"
            self.assertIsNone(for_build(unrelated))
            self.assertEqual(for_build(unrelated, known), snapshot(known))


if __name__ == "__main__":
    unittest.main()
