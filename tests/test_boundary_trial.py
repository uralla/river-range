import sys
import unittest
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"tools"))
from boundary_trial import am, directed, pairs


class TestBoundaryTrial(unittest.TestCase):
    def edges(self):
        return [am.Edge(1,1,1,2,300000,None,9,9,300,(179,68),(179.5,68),"288631250"),
                am.Edge(2,2,1,2,900,None,1,1,.9,(179.5,68),(179.6,68),"288631250")]

    def test_transfer(self):
        edges = self.edges()
        (a,b), = list(pairs(edges))
        edits = am.rank_component(edges,[(68,a.v,b.u)])
        self.assertEqual(edits[2][0][0],9)
        self.assertAlmostEqual(edits[2][0][2],300.9)

    def test_direction(self):
        path = [(179,68),(179.6,68)]
        points = [path[0],(179.5,68),path[1]]
        self.assertTrue(directed(path,*points))
        self.assertFalse(directed(path[::-1],*points))
        self.assertFalse(directed(path,path[0],(179.5,68.001),path[1]))

    def test_fork_and_gap(self):
        from dataclasses import replace
        a,b = self.edges()
        self.assertFalse(list(pairs([a,b,b])))
        self.assertFalse(list(pairs([a,replace(b,way="99")])))
        self.assertFalse(list(pairs([a,replace(b,first=(179.500001,68))])))
