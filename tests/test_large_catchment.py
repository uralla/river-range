import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from coarse_basin import collect_upstream
from russia_coarse_review import outlet_for


class LargeCatchmentTest(unittest.TestCase):
    def test_selects_all_upstream_subbasins(self):
        downstream = {10: 12, 11: 12, 12: 15, 15: 0, 16: 15, 20: 0}
        outlet = outlet_for(downstream, {10, 11, 12})
        self.assertEqual(outlet, 15)
        self.assertEqual(collect_upstream(downstream, outlet), {10, 11, 12, 15, 16})

    def test_unrelated_or_incomplete_roots_fail(self):
        for network in ({10: 12, 11: 0}, {10: 11, 11: 10}, {10: 0, 11: 0}):
            with self.subTest(network=network), self.assertRaises(ValueError):
                outlet_for(network, {10, 11})
