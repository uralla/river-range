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

    def test_match_directed_and_unique(self):
        from boundary_trial import match
        from unittest.mock import patch
        a = [(1,("9","forward")),(2,("10","forward")),(3,("11","duplicate"))]
        b = [(7,("9","forward")),(2,("10","reverse")),(4,("11","duplicate")),(5,("11","duplicate"))]
        with patch("boundary_trial.fingerprints",side_effect=[a,b]):
            self.assertEqual(match("independent","live"),{1:7})

    def test_classification(self):
        from boundary_trial import classify
        plain = ["1","2","Обь",19,None,None,"normal"]
        self.assertEqual(classify(plain,plain,False),"same_way")
        self.assertEqual(classify(plain,plain,True),"braided")
        for field,value,category in [(5,"Несколько выходов","multi_outlet"),
                                     (2,"ерик Казачий","side_channel"),
                                     (6,"cycle_component","cycle")]:
            other = plain.copy()
            other[field] = value
            self.assertEqual(classify(plain,other,False),category)
