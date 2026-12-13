import json
from pathlib import Path
import tempfile
import sys
import unittest
from osgeo import ogr
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"tools"))
import basin_catalog as catalog
import geofabrik as gf


def feature(wkt, **props):
    shape = ogr.CreateGeometryFromWkt(wkt)
    return dict(type="Feature", properties=props, geometry=json.loads(shape.ExportToJson()))


def collection(*features):
    return dict(type="FeatureCollection", features=list(features))


class Reference(unittest.TestCase):
    def setUp(self):
        ogr.UseExceptions()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.folder = self.root / "data/basins/one"
        masks = self.folder / "masks"
        masks.mkdir(parents=True)
        self.base = self.root / "national/old"
        (self.base / "basins/22").mkdir(parents=True)
        catalog.save(self.base/"basins/22/done.json",dict(name="Большая",empty=False))
        self.hydro = self.root / "a.geojson"
        self.left = feature("POLYGON ((0 0,1 0,1 1,0 1,0 0))",HYBAS_ID=11,NEXT_DOWN=22)
        right = feature("POLYGON ((1 0,2 0,2 1,1 1,1 0))",HYBAS_ID=22,NEXT_DOWN=0)
        catalog.save(self.hydro,collection(self.left,right))
        catalog.save(masks/"plan.json",dict(ids=[22],subbasins={"11":22,"22":22}))
        catalog.save(masks/"22.geojson",collection(feature("POLYGON ((0 0,2 0,2 1,0 1,0 0))")))
        self.inputs = {"a.gpkg":"hash","boundaries":"ne","osm":{"date":"old"},"filter":gf.night.planet.WATERWAY}
        catalog.save(self.base/"inputs.json", self.inputs)
        catalog.save(self.folder/"source.json",dict(reference=self.inputs["osm"]))
        catalog.save(self.folder.parent/"current.json", dict(version="one",static=catalog.static_inputs(self.inputs)))
        self.rivers = self.base / "waterways.gpkg"
        db = ogr.GetDriverByName("GPKG").CreateDataSource(str(self.rivers))
        layer = db.CreateLayer("waterways",catalog.projection(),ogr.wkbLineString)
        for k in ("osm_id","waterway","name"):
            layer.CreateField(ogr.FieldDefn(k,ogr.OFTString))
        for way,name,points in [("1","Малая","0.2 0.3,1.3 0.3"),("2","Обратная","1.5 0.5,0.2 0.5")]:
            f = ogr.Feature(layer.GetLayerDefn())
            f["osm_id"], f["name"], f["waterway"] = way,name,"river"
            f.SetGeometry(ogr.CreateGeometryFromWkt(f"LINESTRING ({points})"))
            layer.CreateFeature(f)
        layer = db = None

    def test_build_and_reuse(self):
        catalog.populate(self.folder,[self.hydro],self.base,{"22":{"name":"Главная","source":"test"}})
        rows=catalog.read(self.folder/"catalog.json")["subbasins"]
        self.assertEqual(rows["11"]["river"],"Малая")
        self.assertEqual(rows["11"]["basin_river"],"Главная")
        self.assertEqual(rows["11"]["candidates"],[{"name":"Малая","way":"1"}])
        self.assertEqual(catalog.read(self.folder/"neighbours.json")["subbasins"]["22"],["11"])
        self.assertGreater(rows["11"]["area_km2"],10000)
        db=ogr.Open(str(self.folder/"subbasins.gpkg"))
        self.assertEqual(next(iter(db.GetLayer()))["river"],"Малая")
        catalog.use_masks(self.root,dict(self.inputs,osm="new"),self.base/"masks")
        meta={}
        catalog.publish(self.root,self.base,self.base/"manifest.json",meta)
        self.assertEqual(catalog.read(self.base/"subbasins.json")["11"][2],"22")
        self.assertIsNone(catalog.current(self.root,dict(self.inputs,boundaries="different")))

    def test_ambiguity(self):
        db=ogr.Open(str(self.rivers),1)
        layer=db.GetLayer()
        row=layer.GetFeature(2)
        row.SetGeometry(ogr.CreateGeometryFromWkt("LINESTRING(0.2 0.5,1.5 0.5)"))
        layer.SetFeature(row)
        layer=db=None
        catalog.populate(self.folder,[self.hydro],self.base,{})
        row=catalog.read(self.folder/"catalog.json")["subbasins"]["11"]
        self.assertIsNone(row["river"])
        self.assertEqual(row["status"],"ambiguous")

    def test_gap_and_dependency_cache(self):
        masks = self.folder/"masks"
        cache = self.folder/"geofabrik.json"
        index = collection(dict(self.left,properties=dict(id="russia",urls={"pbf":"url"})))
        def check():
            return gf.analyze(masks,[22],index,100,lambda _:10,cache)
        report,gaps=check()
        gf.check_gaps(report,gaps,self.base)
        self.assertEqual(report["basins"]["22"]["gap_review"]["lines"],2)
        self.assertEqual(check()[0]["summary"]["reused_masks"],1)
        index["features"][0]["geometry"]=feature("POLYGON((0 0,1.8 0,1.8 1,0 1,0 0))")["geometry"]
        report,gaps=check()
        self.assertEqual(report["summary"]["reused_masks"],0)
        gf.check_gaps(report,gaps,self.base)
        self.assertEqual(report["basins"]["22"]["gap_review"]["lines"],0)
