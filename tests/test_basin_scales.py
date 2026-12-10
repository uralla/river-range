"""Small regression checks; run with /usr/bin/python3 -m unittest discover -s tests."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from coarse_basin import collect_upstream
from compare_basin_scales import Segment, relation


def segment(fid, start, end, rank, length, status="normal", braid=None):
    return Segment(fid, start, end, None, rank, length, status, braid)


class BasinScaleTest(unittest.TestCase):
    def test_only_tributaries_of_selected_outlet(self):
        tree = {1: 2, 2: 3, 3: 0, 4: 3, 5: 1, 6: 0}
        self.assertEqual(collect_upstream(tree, 2), {1, 2, 5})

    def test_same_segment_continuous(self):
        a = segment(1, 10, 11, 12, 1000)
        self.assertEqual(relation(a, a), "continuous_in_coarse")

    def test_separate_nodes_stay_separate(self):
        a = segment(1, 10, 11, 8, 250)
        b = segment(2, 12, 13, 9, 400)
        self.assertEqual(relation(a, b), "review_coarse_not_joined")

    def test_rank_loss_or_suspect_braid_does_not_pass(self):
        a = segment(1, 10, 11, 8, 250)
        b = segment(2, 11, 13, 1, 1)
        self.assertEqual(relation(a, b), "review_coarse_rank_or_length_drop")
        c = segment(3, 11, 14, 8, 250, braid=1)
        self.assertEqual(relation(a, c), "review_cycle_or_braid")
