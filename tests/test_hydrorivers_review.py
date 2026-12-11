"""Directed HydroRIVERS/OSM reference check with offline GeoPackage fixtures."""
import json
from pathlib import Path
import tempfile
import unittest
import sys
from osgeo import ogr

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"tools"))
from hydrorivers_review import crs, graph_path, run


def layer_file(path,name,fields,rows):
    ds=ogr.GetDriverByName("GPKG").CreateDataSource(str(path))
    layer=ds.CreateLayer(name,crs(4326),ogr.wkbLineString)
    for k,t in fields.items():
        layer.CreateField(ogr.FieldDefn(k,t))
    for coords,attrs in rows:
        f=ogr.Feature(layer.GetLayerDefn())
        for k,v in attrs.items(): f[k]=v
        geom=ogr.Geometry(ogr.wkbLineString)
        for a,b in coords: geom.AddPoint_2D(a,b)
        f.SetGeometry(geom);layer.CreateFeature(f)


class AuditTest(unittest.TestCase):
    def test_graph(self):
        self.assertEqual(graph_path({1:2,2:3,3:0},1,3),"connected")
        self.assertEqual(graph_path({1:2,2:1},1,3),"cycle")
        self.assertEqual(graph_path({1:2},1,3),"source_boundary")

    def test_real_io_and_direction_disagreement(self):
        i,s,r=ogr.OFTInteger,ogr.OFTString,ogr.OFTReal
        with tempfile.TemporaryDirectory() as d:
            h,o,c=[Path(d)/x for x in ("ref.gpkg","osm.gpkg","controls.json")]
            a=(43.0,56.0); j=(43.04,56.0); b=(43.10,56.0)
            layer_file(h,"ref",{"HYRIV_ID":i,"NEXT_DOWN":i,"UPLAND_SKM":r,"ORD_STRA":i},[
                ([a,j],{"HYRIV_ID":10,"NEXT_DOWN":11,"UPLAND_SKM":500,"ORD_STRA":4}),
                ([j,b],{"HYRIV_ID":11,"NEXT_DOWN":0,"UPLAND_SKM":600,"ORD_STRA":4})])
            shared={"name":"Test","waterway":"river","basin_id":"1","rank_status":"normal","river_index":4,"upstream_unique_km":14}
            layer_file(o,"osm_segments",{"node_from":i,"node_to":i,"osm_id":s,"name":s,"waterway":s,"basin_id":s,
                "rank_status":s,"river_index":i,"upstream_unique_km":r},[
                ([j,a],dict(shared,osm_id="1",node_from=2,node_to=1)),
                ([b,j],dict(shared,osm_id="2",node_from=3,node_to=2))])
            c.write_text(json.dumps([{"name":"Reverse","up":[43.02,56],"down":[43.08,56],"up_way":"1","down_way":"2"},
                                     {"name":"Missing","up":[43.02,56],"down":[44,56]}]))
            rows=[f["properties"] for f in run(h,c,o)["features"]]
            self.assertEqual((rows[0]["reference_path"],rows[0]["osm_path"],rows[0]["review"]),("connected","reverse",True))
            self.assertEqual((rows[1]["reference_path"],rows[1]["review"]),("unresolved",False))


if __name__=="__main__":
    ogr.UseExceptions()
    unittest.main()
