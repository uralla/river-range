import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

PROD = Path(__file__).resolve().parents[1] / "deploy/production"


def load(name):
    spec = importlib.util.spec_from_file_location(name, PROD / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


switch = load("switch-map")
edge = load("tasks-exje")


class SwitchTest(unittest.TestCase):
    def test_existing_monitor_migration(self):
        cache = (PROD/"nginx-cache.conf").read_text()
        loc = (PROD/"river-range.location.conf").read_text()
        old_cache = "".join(s for s in cache.splitlines(True) if "rr_basin" not in s)
        old_loc = loc[:loc.index("    location = /river-range/current")] + loc[loc.index("    # Stable"):]
        self.assertEqual(edge.routes(old_cache, old_loc), (cache, loc))
        self.assertEqual(edge.routes(cache, loc), (cache, loc))

    def test_switch_and_restore(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            old, new, link = root/"old", root/"new", root/"current"
            for run in (old,new):
                (run/"http").mkdir(parents=True)
                (run/"http/current.json").write_text(json.dumps({"release":run.name}))
            link.symlink_to(old)
            with patch.object(switch.subprocess,"run"), patch.object(switch,"probe",side_effect=[RuntimeError(),None]) as probe:
                with self.assertRaises(RuntimeError):
                    switch.activate(link,new,"new")
                self.assertEqual(link.resolve(),old)
                probe.assert_called_with("old")
            with patch.object(switch.subprocess,"run"), patch.object(switch,"probe"):
                switch.activate(link,new,"new")
                self.assertEqual(link.resolve(),new)
                switch.activate(link,old,"old")
                self.assertEqual(link.resolve(),old)

    def test_missing_download_stops_before_publishing(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            release = "ru-20261213-152244"
            run = base/release
            folder = run/"http/river-tiles"/release
            folder.mkdir(parents=True)
            meta = dict(release=release,basins=[dict(id="2080068680")])
            (run/"http/current.json").write_text(json.dumps(meta))
            (folder/"manifest.json").write_text(json.dumps(meta))
            (base/"progress.json").write_text(json.dumps(dict(phase="ready",failed=[],completed=1,total=1,empty=0)))
            (base/"candidate.json").write_text(json.dumps(dict(release=release,basins=1,path=str(run))))
            with self.assertRaisesRegex(RuntimeError, "2080068680.gpkg"):
                switch.prepare(base,release)
