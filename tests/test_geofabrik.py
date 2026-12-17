import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import geofabrik as gf
from backend import jobs


def feature(name, west, east):
    return dict(type="Feature", properties=dict(id=name, parent="asia", urls=dict(pbf=name)),
                geometry=dict(type="Polygon", coordinates=[[[west,0],[east,0],[east,1],[west,1],[west,0]]]))


class Coverage(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.index = dict(features=[feature("russia",0,2),feature("china",1,3)])
        for k, east in enumerate([2,3,4], 1):
            (self.root / f"{k}.geojson").write_text(json.dumps(dict(features=[feature("test",0,east)])))
        (self.root / "enabled").touch()

    def test_antimeridian_uses_mask_when_published_geometry_stops_short(self):
        manifest = {"basins": [
            {"id":"1","bounds":[177,64,179.91,69]},
            {"id":"2","bounds":[179,64,180,69]},
            {"id":"3","bounds":[-180,64,-179,69]},
            {"id":"4","bounds":[-179.99,64,179.99,69]},
            {"id":"5","bounds":[179,64,180,69]},
        ]}
        limits = {1:[(-179.99999,-179),(179,179.99999)],
                  2:[(179,180)], 3:[(-180,-179)], 4:[(179,180)]}
        for key, ranges in limits.items():
            shape = dict(type="MultiPolygon", coordinates=[
                feature("test", west, east)["geometry"]["coordinates"] for west,east in ranges])
            (self.root / f"{key}.geojson").write_text(json.dumps(
                {"features": [{"geometry":shape}]}))
        self.assertEqual(gf.antimeridian_keys(manifest, [1,2,3,4], self.root), [1,2,3,4])
        self.assertEqual(gf.antimeridian_keys(manifest, [2,3], self.root), [2,3])
        with self.assertRaises(ValueError):
            gf.antimeridian_keys(manifest, [2,4], self.root)

    def test_antimeridian_publishes_only_stitched_basins(self):
        ranked = self.root / "ranked"
        stitched = self.root / "stitched"
        with patch.object(gf, "trial", return_value=ranked), \
             patch.object(gf.antimeridian, "stage", return_value=(stitched,[2,3],4,0)), \
             patch.object(gf, "compose") as compose:
            gf.run_antimeridian(self.root, self.root, {}, [1,2,3])
            compose.assert_called_once_with(self.root,self.root,[2,3],
                                            update_current=True,ranked_run=stitched)
            compose.reset_mock()
            gf.run_antimeridian(self.root, self.root, {}, [1,2,3], rank_only=True)
            compose.assert_not_called()

    def test_union_no_double_count(self):
        report, gaps = gf.analyze(self.root,[1,2],self.index,100,lambda _:10)
        self.assertEqual(report["basins"]["1"]["regions"],["russia"])
        self.assertEqual(report["basins"]["2"]["regions"],["russia","china"])
        self.assertEqual(report["summary"]["saving_bytes"],80)
        self.assertFalse(gaps["features"])

    def test_gap_blocks_before_download(self):
        report, gaps = gf.analyze(self.root,[3],self.index,100,lambda _:10)
        self.assertEqual(len(gaps["features"]),1)
        self.assertIsNone(report["summary"]["saving_bytes"])
        with patch.object(gf, "CACHE", self.root), patch.object(gf.subprocess,"check_output") as run:
            with self.assertRaises(ValueError):
                gf.acquire(report,[3],self.root,self.root)
            run.assert_not_called()

    def test_mixed_snapshot(self):
        report,_ = gf.analyze(self.root,[2],self.index,100,lambda _:None)
        self.assertIsNone(report["summary"]["saving_bytes"])
        with patch.object(gf,"CACHE",self.root), patch.object(gf.subprocess,"check_output",
                side_effect=[json.dumps(dict(timestamp=k,md5="digest")) for k in ("a","b")]):
            with self.assertRaisesRegex(ValueError,"Разные метки"):
                gf.acquire(report,[2],self.root,self.root)

    def test_pin_only_standard_source(self):
        with patch.object(jobs,"SHARED",self.root), patch.object(jobs.subprocess,"check_output",
                return_value='{"timestamp":"date","action":"reused"}') as run:
            self.assertEqual(jobs.shared_russia(self.root,self.root),self.root)
            result=jobs.shared_russia(jobs.GARMIN_RUSSIA,self.root)
            self.assertEqual(result.parent,self.root/"sources")
            self.assertEqual(run.call_count,1)
