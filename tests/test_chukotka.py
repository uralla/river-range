import sys
import unittest
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"web"))
from chukotka import candidates, distance, trace


class TestChukotka(unittest.TestCase):
    def edges(self):
        return [dict(start=(179.95,68.51),end=(180,68.51),rank=10,
                     basin="1",way="9",length=2000,isolated=False),
                dict(start=(-180,68.51),end=(-179.9,68.5),rank=2,
                     basin="2",way="9",length=4000,isolated=True)]

    def test_exact(self):
        rows = self.edges()
        hit = next(h for h in candidates(rows) if h["up"]==0)
        self.assertEqual(hit["flags"],["180","boundary","drop","color"])
        self.assertLess(distance((179.999,68.5),(-179.999,68.5)),100)

    def test_gap(self):
        rows = self.edges()
        rows[1]["start"]=(-179.999,68.51)
        hit = next(h for h in candidates(rows) if h["up"]==0)
        self.assertIn("gap",hit["flags"])
        self.assertGreater(hit["gap_m"],0)

    def test_cycle_and_cutoff(self):
        rows = self.edges()
        adj = {(-180,68.51):[1],rows[1]["end"]:[0]}
        self.assertEqual(len(trace(rows,adj,0,"end")),2)
        rows[0]["length"]=51000
        self.assertEqual(trace(rows,adj,0,"end"),[(0,0)])
