import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from publish_waterbodies import collect, confirmed_features


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data))


def record(basin, qid):
    return {"rule": {"basin": int(basin), "wikidata": qid, "name": qid, "outlet": "River"},
            "geometry": {"type": "Polygon", "coordinates": [[[0,0],[1,0],[1,1],[0,0]]]}}


def entry(basin, status, qid):
    return {"id": basin, "sha256": "digest", "version": "run-1",
            "lakes": [{"wikidata": qid, "status": status}]}


class Waterbodies(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.base = self.root / "assembled-test"
        self.live = self.root / "previous/http"

    def test_only_confirmed_waterbodies(self):
        write(self.base / "lake-1.json", [record("1", "Q1"), record("1", "Q2")])
        item = entry("1", "applied", "Q1")
        item["lakes"].append({"wikidata": "Q2", "status": "review"})
        got = confirmed_features(self.base, item)
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0]["geometry"], record("1", "Q1")["geometry"])
        self.assertEqual(got[0]["properties"]["status"], "applied")

    def test_retains_unaffected_and_replaces_changed_outline(self):
        for key in ("1", "2"):
            write(self.base / f"lake-{key}.json", record(key, "Q"+key))
        old = sum((confirmed_features(self.base, entry(key, "connected", "Q"+key))
                   for key in ("1", "2")), [])
        write(self.live / "current.json", {"release": "ru-prior", "waterbody_count": 2})
        write(self.live / "river-tiles/ru-prior/waterbodies.geojson", {"features": old})
        write(self.base / "lake-1.json", record("1", "Q3"))
        got = collect(self.base, [entry("1", "connected", "Q3"), entry("2", "connected", "Q2")],
                      None, {"2": True}, self.live, {})
        self.assertEqual([(x["properties"]["basin"],x["properties"]["wikidata"]) for x in got],
                         [("2", "Q2"), ("1", "Q3")])

    def test_bootstrap_exact_saved_result_only(self):
        old = self.root / ("1" * 20)
        item = entry("1", "connected", "Q1")
        write(old / "basins/1/done.json", item)
        write(old / "lake-1.json", record("1", "Q1"))
        args = (None, {"1": True}, self.live, {"1": {"run": old.name, "version": "run-1"}})
        published = {k:v for k,v in item.items() if k not in ("version", "lakes")}
        self.assertEqual(len(collect(self.base, [published], *args)), 1)
        self.assertEqual(collect(self.base, [dict(item, sha256="other")], *args), [])
