"""Threshold checks for the progressive-rank pilot."""
import sys
import unittest
from pathlib import Path
from pyproj import Geod

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "web"))
from progressive_rank import spans, split_line


class RankIntervals(unittest.TestCase):
    def test_two_rank_one_inputs_and_long_outlet(self):
        # Both below 2 km, no shared upstream edges, 72 km outlet.
        intervals = list(spans(1800 + 1700, 72000))
        self.assertEqual(intervals[0], (0, 500, 2))
        self.assertEqual([x[-1] for x in intervals], [2,3,4,5,6,7])
        self.assertEqual(intervals[-1], (60500, 72000, 7))

    def test_real_dzhalinka_fixture_lengths(self):
        main = 56273.58588420602
        small = 10325.712514047282
        self.assertEqual([x[-1] for x in spans(0, main)], [1,2,3,4,5,6])
        self.assertEqual([x[-1] for x in spans(0, small)], [1,2,3,4])
        self.assertEqual([x[-1] for x in spans(main+small, 16196.175095326153)], [7])

    def test_yuryuzan_headwater_and_next_way(self):
        first = list(spans(0, 16191.80375, seed=2))
        other = list(spans(16191.80375, 13864.05474))
        self.assertEqual([x[-1] for x in first], [2,3,4,5])
        self.assertEqual([x[-1] for x in other], [5])
        self.assertEqual([x[1] for x in first[:-1]], [4000, 8000, 16000])

    def test_exact_threshold_not_zero_length(self):
        self.assertEqual(list(spans(3500, 500)), [(0,500,2)])
        self.assertEqual(list(spans(4000, 1)), [(0,1,3)])

    def test_geometry_keeps_nodes_and_shared_cut_boundaries(self):
        g = Geod(ellps="WGS84")
        points = [(132.0, 51.0),(132.0,51.05),(132.0,51.14), (132.05,51.21)]
        data = split_line(points, list(spans(0, 25000)), lambda a,b:g.inv(*a,*b)[2])
        self.assertEqual(data[0][0], points[0])
        self.assertEqual(data[-1][-1], points[-1])
        self.assertTrue(all(a[-1] == b[0] for a,b in zip(data,data[1:])))
        self.assertTrue(all(any(p in part for part in data) for p in points))
        self.assertTrue(all(g.line_length(*zip(*part))>0 for part in data))

    def test_cut_existing_vertex(self):
        g = Geod(ellps="WGS84")
        points = [(132.0, 51.0), (132.0, 51.05), (132.0, 51.1)]
        a = g.inv(*points[0], *points[1])[2]
        length = a + g.inv(*points[1], *points[2])[2]
        self.assertEqual(split_line(points, [(0, a, 1),(a, length, 2)], lambda a,b:g.inv(*a,*b)[2]),
                         [points[:2], points[1:]])


if __name__ == "__main__":
    unittest.main()
