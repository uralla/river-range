import csv
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"tools"))
from print_rank_review import explain, classify, basin, write_table
from final_rank import encode


class Review(unittest.TestCase):
    def test_hint(self):
        r = dict(length_m=5000,upstream_unique_km=5,headwater_hint=1,raw_index=1,river_index=1)
        why,plan = explain(r,[])
        self.assertEqual(why,"headwater_override")
        self.assertEqual([v for _,_,v in plan],[1,2,3])
        self.assertEqual(explain(r,[1])[0],"metric_rank_conflict")
        self.assertEqual(explain(dict(r,length_m=2000,upstream_unique_km=2),[])[0],"other")

    def test_branch(self):
        r = dict(rank_status="normal",braid_id=None,osm_id="4")
        self.assertEqual(classify(r,[r],1),"same_way_drop")
        self.assertEqual(classify(r,[r],2),"junction_review")
        self.assertEqual(classify(r,[dict(r,braid_id=4)],1),"channel_review")
        self.assertEqual(classify(r,[dict(r,rank_status="cycle_component")],1),"cycle_review")

    def test_read_print(self):
        with tempfile.TemporaryDirectory() as d:
            folder = Path(d)
            path = folder/"river.gpkg"
            con = sqlite3.connect(path)
            con.execute("""CREATE TABLE osm_segments(fid,osm_id,name,waterway,geom,node_from,
                        node_to,river_index,raw_index,rank_status,braid_id,length_m,
                        upstream_unique_km,headwater_hint,print_source_fid,progressive_status)""")
            for i,rank in enumerate([1,3,2],1):
                con.execute("INSERT INTO osm_segments VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                            (i,"9","Тест","river",encode([(i,56),(i+1,56)]),i,i+1,rank,rank,
                             "normal",None,5000,5,1,i,"unavailable" if i==1 else "progressive"))
            con.commit()
            con.close()
            before = path.read_bytes()
            missing,lower = [],[]
            basin(path,path,"5",missing,lower)
            self.assertEqual(path.read_bytes(),before)
            self.assertEqual(missing[0]["risk"],"continuous")
            self.assertEqual(lower[0]["printed_drop"],1)
            write_table(folder,"drops",lower)
            with (folder/"drops.csv").open(encoding="utf-8-sig") as stream:
                self.assertIn("#13/56.",next(csv.DictReader(stream,delimiter=";"))["map"])
