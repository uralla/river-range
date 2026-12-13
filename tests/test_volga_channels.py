import hashlib
import json
import sqlite3
import sys
import tempfile
import unittest
from collections import defaultdict
from pathlib import Path

from osgeo import ogr, osr

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import volga_channels as trial


def graph(edges):
    metric, raw, final, ids, _, flags, _ = trial.calculate(
        [(i, *e[:3]) for i, e in enumerate(edges, 1)]
    )
    rows = {}
    incoming = defaultdict(list)
    for i, (u, v, length, way, name) in enumerate(edges, 1):
        rows[i] = (
            u,
            v,
            length,
            way,
            raw[i],
            final[i],
            metric[i] / 1000,
            ids.get(i),
            name,
            flags[i],
        )
        incoming[v].append(i)
    return rows, incoming


def fixture():
    # A branch with a separate tributary, then two paths back to the main stem.
    return graph(
        [
            (0, 1, 140000000, trial.MAIN, "Волга"),
            (1, 2, 20000, trial.MAIN, "Волга"),
            (1, 3, 2000, trial.BRANCH, "Старая Волга"),
            (3, 2, 4000, "34", "Чапаевка"),
            (3, 4, 3000, "35", "Ерик"),
            (4, 2, 2000, "35", "Ерик"),
            (5, 3, 12000, "36", "Приток"),
            (2, 6, 4000, "37", "Волга"),
            (7, 8, 4000, "38", "Белая"),
            (8, 9, 500, "39", "Кама"),
            (10, 7, 500, "40", "Инзер"),
        ]
    )


def overlapping_forks(first=140000000):
    # The first side channel joins the protected main stem of the second fork.
    return graph([
        (0, 1, first, "1", "А"),
        (1, 2, 20000, "1", "А"),
        (1, 3, 2000, "2", "ерик Б"),
        (3, 2, 4000, "3", "В"),
        (4, 5, 140000000, "3", "В"),
        (5, 3, 4000, "3", "В"),
        (5, 2, 2000, "4", "ерик Г"),
    ])


def make_gpkg(src, factory=fixture):
    rows, _ = factory()
    srs = osr.SpatialReference()
    srs.ImportFromEPSG(4326)
    db = ogr.GetDriverByName("GPKG").CreateDataSource(str(src))
    layer = db.CreateLayer("osm_segments", srs, ogr.wkbLineString)
    cols = "node_from node_to length_m osm_id raw_index river_index upstream_unique_km braid_id name rank_status".split()
    for name in cols + ["headwater_hint", "index_raised", "waterway", "intermittent"]:
        kind = (
            ogr.OFTString
            if name in ("osm_id", "name", "rank_status", "waterway", "intermittent")
            else ogr.OFTReal
            if name in ("length_m", "upstream_unique_km")
            else ogr.OFTInteger
        )
        layer.CreateField(ogr.FieldDefn(name, kind))
    for f, row in rows.items():
        feature = ogr.Feature(layer.GetLayerDefn())
        for col, val in zip(cols, row):
            if val is not None:
                feature[col] = val
        feature["waterway"] = "river"
        feature["index_raised"] = row[5] - row[4]
        geom = ogr.Geometry(ogr.wkbLineString)
        for k in row[:2]:
            geom.AddPoint_2D(trial.ANCHOR[0] + (k - 1) * 0.01, trial.ANCHOR[1])
        feature.SetGeometry(geom)
        layer.CreateFeature(feature)
    layer = db = None


class Channels(unittest.TestCase):
    def test_conflict_keeps_independent_gate(self):
        rows, incoming = overlapping_forks()
        report = trial.experiment(rows, incoming, {}, None)
        self.assertEqual([g["side"] for g in report["gates"]], [7])
        rejected, = report["rejected_gates"]
        self.assertEqual(rejected["side"], 3)
        conflict, = rejected["conflicts"]
        self.assertEqual(conflict["fid"], 4)
        self.assertGreater(conflict["old_raw"], conflict["trial_raw"])
        changes = {e["fid"]: e for e in report["changes"]}
        self.assertNotIn(4, changes)
        self.assertEqual(changes[7]["new_km"], 2)

    def test_required_fork_is_never_silently_removed(self):
        rows, incoming = overlapping_forks()
        with self.assertRaisesRegex(ValueError, "Контрольная развилка"):
            trial.experiment(rows, incoming, {}, (1, 3))

    def test_length_alone_blocks_cut(self):
        rows, _ = overlapping_forks(1000)
        accepted, rejected, metric, raw = trial.checked_gates(
            rows, {}, [(1, 3, "auto")], {4}, None
        )
        self.assertEqual(accepted, [])
        self.assertEqual(metric[4], rows[4][6] * 1000)
        self.assertEqual(raw[4], rows[4][4])
        self.assertEqual(len(rejected), 1)
        self.assertEqual(rejected[0]["conflicts"][0]["trial_raw"], raw[4])

    def test_conflict_gpkg(self):
        with tempfile.TemporaryDirectory() as tmp:
            src, dest = Path(tmp) / "src.gpkg", Path(tmp) / "out"
            make_gpkg(src, overlapping_forks)
            trial.run(src, dest, volga=False)
            report = json.loads((dest / "comparison.json").read_text())
            gate, = report["rejected_gates"]
            self.assertEqual(gate["coordinates"], list(trial.ANCHOR))
            self.assertTrue(gate["conflicts"][0]["coordinates"])
            markers = json.loads((dest / "review.geojson").read_text())["features"]
            marker, = [f for f in markers if f["properties"]["kind"] == "rejected_gate"]
            self.assertEqual(marker["properties"]["way"], "2")
            with sqlite3.connect(dest / "candidate.gpkg") as db:
                self.assertEqual(db.execute(
                    "SELECT raw_index, river_index, upstream_unique_km FROM osm_segments WHERE fid=4"
                ).fetchone(), overlapping_forks()[0][4][4:7])

    def test_gate_and_return(self):
        rows, incoming = fixture()
        r = trial.experiment(rows, incoming, {}, (1, 3))
        changed = {e["fid"]: e for e in r["changes"]}
        self.assertEqual(changed[3]["new_km"], 2)
        self.assertEqual(changed[4]["new_km"], 18)
        self.assertLess(changed[3]["new_rank"], changed[3]["without_group_equality"])
        self.assertTrue(set(changed).isdisjoint({1, 2, 7, 8, 9, 10, 11}))

    def test_local_island(self):
        rows, incoming = graph(
            [
                (0, 1, 100, "1", "Инзер"),
                (0, 2, 5000, "2", "Инзер"),
                (1, 3, 200, "3", "Инзер"),
                (2, 3, 200, "4", "Инзер"),
            ]
        )
        groups, details = trial.classify(rows)
        self.assertEqual(details[1]["kind"], "local")
        ranks = trial.ranks(
            rows, incoming, groups, {1}, {f: r[4] for f, r in rows.items()}, [], set()
        )
        self.assertEqual(len(set(ranks.values())), 1)

    def test_independent_inputs(self):
        rows, incoming = graph(
            [
                (1, 3, 150000, "1", "Волга"),
                (1, 4, 8000, "2", "Б"),
                (2, 3, 4000, "3", "В"),
                (2, 4, 5000, "4", "Г"),
            ]
        )
        groups, _ = trial.classify(rows)
        reduced = trial.ranks(
            rows,
            incoming,
            groups,
            set(groups),
            {f: r[4] for f, r in rows.items()},
            [],
            {1},
        )
        self.assertEqual(reduced[1], rows[1][5])
        self.assertLess(reduced[3], rows[3][5])

    def test_multiple_outlets(self):
        rows, _ = graph(
            [
                (1, 3, 15000, "1", "А"),
                (1, 4, 8000, "2", "Б"),
                (2, 3, 4000, "3", "В"),
                (2, 4, 5000, "4", "Г"),
            ]
        )
        self.assertEqual(trial.classify(rows)[1][1]["kind"], "multi_outlet")

    def test_opposite_ways(self):
        rows, _ = graph(
            [
                (1, 2, 66.3, "98972552", "Мулянка"),
                (2, 3, 67.8, "1548743507", "Мулянка"),
                (3, 1, 60.8, "1548743507", "Мулянка"),
                (1, 4, 100, "123", "Кама"),
            ]
        )
        self.assertEqual(
            trial.cycle_diagnostics(rows)[0]["opposite_candidates"], ["1548743507"]
        )
        self.assertEqual(trial.classify(rows)[1][1]["kind"], "cycle")
        self.assertEqual(rows[4][9], "downstream_of_cycle")

    def test_bad_baseline(self):
        rows, incoming = fixture()
        rows[1] = (*rows[1][:6], 1, *rows[1][7:])
        with self.assertRaises(ValueError):
            trial.experiment(rows, incoming, {}, (1, 3))

    def test_gpkg(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "source.gpkg"
            dest = Path(tmp) / "data"
            make_gpkg(src)
            before = hashlib.sha256(src.read_bytes()).digest()
            trial.run(src, dest)
            self.assertEqual(hashlib.sha256(src.read_bytes()).digest(), before)
            with self.assertRaises(FileExistsError):
                trial.run(src, dest)
            report = json.loads((dest / "comparison.json").read_text())
            self.assertTrue(report["changes"])
            markers = json.loads((dest / "review.geojson").read_text())["features"]
            self.assertTrue(any(f["properties"]["gate"] for f in markers))
            with sqlite3.connect(dest / "candidate.gpkg") as db:
                self.assertEqual(
                    db.execute(
                        "SELECT channel_class FROM osm_segments WHERE fid=3"
                    ).fetchone()[0],
                    "Боковая протока",
                )
