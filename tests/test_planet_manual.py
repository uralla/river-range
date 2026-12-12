import fcntl
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"tools"))
import clean_planet_bench as cleanup
import prepare_planet as planet


class PlanetManual(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work=Path(tmp.name).resolve()
        self.root=self.work/"planet-west/261207"
        self.root.mkdir(parents=True)
        self.lock=self.root.parent/"prepare.lock"
        self.lock.touch()
        self.relative="261207-ovlqnpkr/scratch-esey48uv"
        self.scratch=self.work/"planet-diffs"/self.relative
        self.scratch.mkdir(parents=True)
        self.report=self.scratch.parent/"report.json"
        self.report.write_text('{"status":"running"}')
        self.pbf=self.scratch/"candidate.osm.pbf"
        self.pbf.write_bytes(b"test")

    def test_latest(self):
        listing='href="planet-261214.osm.pbf" href="planet-261207.osm.pbf.md5" href="planet-261207.osm.pbf"'
        with patch.object(subprocess,"check_output",return_value=listing):
            self.assertEqual(planet.latest_snapshot(),"261207")
        with patch.object(subprocess,"check_output",return_value=""):
            with self.assertRaises(ValueError):
                planet.latest_snapshot()

    def test_cleanup(self):
        cleanup.clean(self.work,self.relative)
        self.assertTrue(self.pbf.exists())
        with self.lock.open() as lock:
            fcntl.flock(lock,fcntl.LOCK_EX)
            with self.assertRaises(BlockingIOError):
                cleanup.clean(self.work,self.relative,True)
        cleanup.clean(self.work,self.relative,True)
        self.assertFalse(self.scratch.exists())
        self.assertTrue(self.report.exists())

    def test_cleanup_refuses_unknown(self):
        (self.scratch/"other").touch()
        with self.assertRaises(ValueError):
            cleanup.clean(self.work,self.relative,True)
        self.assertTrue(self.pbf.exists())
        with self.assertRaises(ValueError):
            cleanup.clean(self.work,"../other",True)

    @unittest.skipUnless(shutil.which("osmium"),"requires osmium")
    def test_world_only(self):
        path=self.root/"planet-261207.osm.pbf"
        subprocess.run(["osmium","cat","-F","osm","-","-o",path],check=True,
            input=b'<osm version="0.6"><node id="1" lat="50" lon="37"/><node id="2" lat="51" lon="38"/><way id="5"><nd ref="1"/><nd ref="2"/><tag k="waterway" v="river"/></way></osm>')
        digest=hashlib.md5(path.read_bytes()).hexdigest()
        path.with_suffix(".pbf.md5").write_text(digest)
        world=self.root/"world-waterways.osm.pbf"
        with patch.object(sys,"argv",["prepare","--work",str(self.work),"--world-only"]):
            planet.main()
            self.assertEqual(json.loads((self.root/"world-source.json").read_text())["md5"],digest)
            with patch.object(planet,"run",side_effect=AssertionError):
                planet.main()
            world.unlink()
            planet.main()
            self.assertTrue(world.stat().st_size)
            self.assertFalse((self.root/"waterways.gpkg").exists())
