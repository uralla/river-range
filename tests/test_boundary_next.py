from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"tools"))
import boundary_next as b


class BoundaryNext(unittest.TestCase):
    def test_components(self):
        edges = [b.am.Edge(i,1,1,2,900,None,1,1,.9,(1,1),(2,2),"9") for i in range(1,4)]
        root,merge = b.components(edges)
        self.assertNotEqual(root(edges[0].u),root(edges[1].u))
        for a,c in zip(edges,edges[1:]):
            merge(a.v,c.u)
        self.assertEqual(root(edges[0].u),root(edges[-1].v))

    def test_simulation_and_exclusions(self):
        first = b.am.Edge(1,1,1,2,300000,None,9,9,300,(1,1),(2,2),"9")
        second = b.am.Edge(2,1,1,2,900,None,1,1,.9,(2,2),(3,3),"9")
        row = dict(way="9",basins=["1","2"],xy=(2,2),category="same_way",
                   branches=False,delta_review=False)
        cases = [row,dict(row,delta_review=True),dict(row,category="cycle")]
        with tempfile.TemporaryDirectory() as tmp, patch.object(b.am,"load",side_effect=[[first],[second]]), \
                patch.object(b,"confirm",return_value="confirmed"):
            b.national_trial(cases,Path(tmp),{"release":"test"},Path(tmp))
            result = b.read(Path(tmp)/"national-trial.json")
            self.assertEqual(result["summary"],{"simulated":1,"cycle":1})
            self.assertEqual(result["candidates"][0]["after"],[9,9])
            self.assertEqual(len(result["changes"]),1)
