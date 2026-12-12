from contextlib import nullcontext
from pathlib import Path
import tempfile
import sys
import unittest
from unittest.mock import patch

from osgeo import ogr

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import night_basins as night


def box(x):
    return ogr.CreateGeometryFromWkt(f"POLYGON(({x} 0,{x+1} 0,{x+1} 1,{x} 1,{x} 0))")


class National(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)

    def test_international_and_touching(self):
        # The seed covers only a middle subbasin. Both foreign ends must survive.
        rows = [(0, 10, 11), (1, 11, 12), (2, 12, 0), (1, 30, 0)]
        shape = box(1)
        data = []
        for x, key, nxt in rows:
            geom = box(x) if key != 30 else box(2)
            data.append(dict(type="Feature", properties=dict(HYBAS_ID=key, NEXT_DOWN=nxt),
                             geometry=night.json.loads(geom.ExportToJson())))
        path = self.base / "hydro.geojson"
        night.save(path, dict(type="FeatureCollection", features=data))
        self.assertEqual(night.planet.select_members(shape, [path]), ({12},{10:12,11:12,12:12}))
        data[1]["properties"]["NEXT_DOWN"] = 999
        night.save(path, dict(type="FeatureCollection", features=data))
        with self.assertRaises(ValueError):
            night.planet.select_members(shape, [path])

    def test_crossing_cut_and_divide_excluded(self):
        source = self.base / "waterways.geojson"
        features = [dict(type="Feature", properties=dict(waterway="river",osm_id=str(i)),
                         geometry=dict(type="LineString",coordinates=points))
                    for i,points in enumerate([[[.5,.5],[1.5,.5]], [[1,0],[1,1]]])]
        night.save(source,dict(type="FeatureCollection",features=features))
        for x in [0,1]:
            mask = self.base / "mask.geojson"
            night.planet.mask_geometry(mask, box(x))
            output = self.base / f"{x}.gpkg"
            counts = night.clip(source,mask,output)
            self.assertEqual((counts["river"],counts["on_divide"]),(1,1))
            ds = ogr.Open(str(output))
            row = ds.GetLayer().GetNextFeature()
            self.assertEqual(row["osm_id"], "0")
            self.assertEqual(row.GetGeometryRef().GetPoints(), [(.5+x*.5,.5),(1+x*.5,.5)])

    def test_rerun_skips_success_and_retries_failures(self):
        with patch.object(night,"guard",return_value=nullcontext()), patch.object(night,"calculate") as calc:
            empty = dict(empty=True)
            calc.side_effect = [empty, ValueError("one bad basin"), empty]
            with patch.object(night.traceback, "print_exc"), self.assertRaises(RuntimeError):
                night.process(self.base, [1,2,3], None, None)
            self.assertEqual(calc.call_count,3)
            calc.side_effect = [empty, empty]
            night.process(self.base,[1,2,3],None,None)
            self.assertEqual(calc.call_count,4)
            self.assertEqual(calc.call_args.args[0],2)
            night.process(self.base,[1,2,3],None,None,3)
            self.assertEqual(calc.call_count,5)
            self.assertEqual(calc.call_args.args[0],3)

    def test_without_volga(self):
        rows = {1:(1,2,500.0,"123",1,1,.5,None,"Белая","normal")}
        r = night.volga_channels.experiment(rows, {2:[1]}, {1:1}, None)
        self.assertFalse(r["controls"])
        self.assertEqual(r["after"]["histogram"], {1:1})
        r = night.volga_channels.experiment({}, {}, {}, None)
        self.assertFalse(r["changes"])
