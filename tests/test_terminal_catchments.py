import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from large_basins import roots


class TerminalCatchmentsTest(unittest.TestCase):
    def test_terminal_ids_are_not_merged_at_zero(self):
        self.assertEqual(roots({1: 2, 2: 3, 3: 0, 4: 2, 5: 0, 6: 5}),
                         {1: 3, 2: 3, 3: 3, 4: 3, 5: 5, 6: 5})

    def test_missing_and_cyclic_destinations_are_rejected(self):
        for graph in ({1: 2}, {1: 2, 2: 1}, {1: 1}):
            with self.subTest(graph=graph), self.assertRaises(ValueError):
                roots(graph)
