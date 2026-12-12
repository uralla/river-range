import gzip
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import planet_diff_bench as b


class DailyBench(unittest.TestCase):
    def setUp(self):
        self.start = b.timestamp("2026-12-07T00:00:00Z")

    def fetch(self, n=None):
        n = 5204 if n is None else n
        return n, self.start + b.timedelta(days=n - 5199)

    def test_exact_and_partial(self):
        self.assertEqual(b.key(5200), "000/005/200")
        self.assertEqual(
            b.state("sequenceNumber=5199\ntimestamp=2026-12-07T00\\:00\\:00Z"),
            (5199, self.start),
        )
        for t in (self.start, self.start + b.timedelta(hours=1)):
            self.assertEqual([x[0] for x in b.plan(t, 2, self.fetch)], [5200, 5201])
        self.assertEqual(len(b.plan(self.start, None, self.fetch)), 5)

    def test_not_enough_or_gap(self):
        with self.assertRaises(ValueError):
            b.plan(self.start, 7, self.fetch)
        with self.assertRaises(ValueError):
            b.plan(self.start, 4, lambda n=None: self.fetch(5203 if n == 5202 else n))

    def test_corrupt_download(self):
        with tempfile.TemporaryDirectory() as tmp:

            def bad(cmd, **kwargs):
                Path(cmd[-1]).write_bytes(gzip.compress(b"<osmChange/>")[:-2])

            with patch.object(b.subprocess, "run", bad), self.assertRaises(EOFError):
                b.changes(Path(tmp), 5200)
            self.assertEqual(list(Path(tmp).iterdir()), [])

    @unittest.skipUnless(shutil.which("osmium"), "requires osmium-tool")
    def test_osmium(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            folder = work / "planet-west/261207"
            folder.mkdir(parents=True)
            src = folder / "planet-261207.osm.pbf"
            base = work / "base.osm"
            base.write_text(
                '<osm version="0.6"><node id="1" version="1" lat="50" lon="37"/><node id="2" version="1" lat="51" lon="38"/><way id="5" version="1"><nd ref="1"/><nd ref="2"/><tag k="waterway" v="river"/></way></osm>'
            )
            subprocess.run(
                [
                    "osmium",
                    "cat",
                    base,
                    "--output-header=osmosis_replication_timestamp=2026-12-07T00:00:00Z",
                    "-o",
                    src,
                ],
                check=True,
            )
            before = b.checksum(src)
            md5 = b.hashlib.md5(src.read_bytes()).hexdigest()
            src.with_suffix(".pbf.md5").write_text(md5)
            src.with_suffix(".verified.json").write_text(
                json.dumps(
                    {
                        "size": src.stat().st_size,
                        "mtime_ns": src.stat().st_mtime_ns,
                        "md5": md5,
                    }
                )
            )

            def download(url):
                return [
                    sys.executable,
                    "-c",
                    """import gzip,sys
data=b'<osmChange version="0.6"><modify><node id="1" version="2" lat="50" lon="39"/></modify></osmChange>'
open(sys.argv[-1],"wb").write(gzip.compress(data))""",
                ]

            with (
                patch.object(b, "remote", self.fetch),
                patch.object(b, "curl", download),
                patch.object(b, "space"),
            ):
                with patch.object(sys, "argv", ["bench", "--work", tmp, "--waterways"]):
                    b.main()
                report = next((work / "planet-diffs").glob("*/report.json"))
                self.assertEqual(json.loads(report.read_text())["status"], "tested")
                self.assertIn("waterways", json.loads(report.read_text())["metrics"])
                info = json.loads((report.parent / "fileinfo.json").read_text())
                self.assertEqual(info["data"]["bbox"][2], 39)
                self.assertTrue(b.changes(work / "planet-diffs/daily", 5200)[1])
                self.assertEqual(b.checksum(src), before)
                self.assertFalse(list((work / "planet-diffs").rglob("*.pbf")))
