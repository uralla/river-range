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

    def test_refuse_same_filesystem(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            self.assertRaisesRegex(ValueError, "другую файловую"),
        ):
            b.check_storage(Path(tmp), Path(tmp), 1, True)

    def test_space_guard(self):
        with patch.object(b.shutil, "disk_usage") as usage:
            usage.return_value.free = b.RESERVE + b.GIB
            with self.assertRaises(ValueError):
                b.limited_writer(Path("/var/tmp"))
            with tempfile.TemporaryDirectory() as tmp, self.assertRaises(ValueError):
                b.measure(
                    [sys.executable, "-c", "import time; time.sleep(20)"],
                    Path(tmp) / "log",
                    {},
                    "test",
                    Path(tmp),
                )

    def test_abort_while_writing(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(b.shutil, "disk_usage") as usage,
        ):
            before = unittest.mock.Mock(free=b.RESERVE + b.MARGIN + b.GIB)
            low = unittest.mock.Mock(free=b.RESERVE + b.GIB)
            usage.side_effect = [before, low]
            with self.assertRaisesRegex(ValueError, "свободно"):
                b.measure(
                    [sys.executable, "-c", "import time; time.sleep(20)"],
                    Path(tmp) / "log",
                    {},
                    "test",
                    Path(tmp),
                )

    def test_skip_wrong_diff(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "prior").mkdir()
            data = {
                "md5": "abc",
                "osmium": "1",
                "status": "tested",
                "metrics": {"apply": {"seconds": 10}},
                "files": [{"sequence": 1, "sha256": "old"}],
            }
            (root / "prior/report.json").write_text(json.dumps(data))
            data["files"][0]["sha256"] = "changed"
            b.compare_baseline(root, data)
            self.assertNotIn("comparison", data)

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

                if (
                    not Path("/dev/shm").is_dir()
                    or Path("/dev/shm").stat().st_dev == work.stat().st_dev
                ):
                    return
                with (
                    tempfile.TemporaryDirectory(dir="/dev/shm") as other,
                    patch.object(b, "RESERVE", 1024),
                    patch.object(b, "MARGIN", 1024),
                    patch.object(
                        sys,
                        "argv",
                        ["bench", "--work", tmp, "--waterways", "--scratch-dir", other],
                    ),
                ):
                    calls = []
                    real = b.measure

                    def trace(cmd, *a, **kw):
                        calls.append(cmd)
                        return real(cmd, *a, **kw)

                    with patch.object(b, "measure", trace):
                        b.main()
                    self.assertTrue(calls[0][-1].is_relative_to(other))
                    self.assertEqual(calls[1][-1], calls[0][-1])
                    self.assertEqual(calls[2][2], calls[0][-1])
                    self.assertTrue(calls[2][-1].is_relative_to(work))
                    self.assertFalse(list(Path(other).iterdir()))
                    self.assertFalse(list((work / "planet-diffs").rglob("*.pbf")))
                    second = next(
                        p
                        for p in (work / "planet-diffs").glob("*/report.json")
                        if p != report
                    )
                    result = json.loads(second.read_text())
                    self.assertEqual(result["comparison"]["baseline"], str(report))
                    self.assertEqual(result["download_bytes"], 0)
                    self.assertEqual(b.checksum(src), before)
