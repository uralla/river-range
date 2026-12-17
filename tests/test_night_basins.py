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

    def test_antimeridian_multiline_keeps_both_directions(self):
        source = self.base / "lines.geojson"
        point_a, point_b = [179.8, .25], [-179.7, .75]
        feature = dict(type="Feature", properties=dict(waterway="river", osm_id="42", name="Seam", other_tags=""),
                       geometry=dict(type="LineString", coordinates=[point_a,point_b]))
        night.save(source, dict(type="FeatureCollection", features=[feature]))
        waterways = self.base / "waterways.gpkg"
        night.extract(source, waterways)
        mask = self.base / "mask.geojson"
        polygon = ogr.Geometry(ogr.wkbMultiPolygon)
        polygon.AddGeometry(box(179))
        polygon.AddGeometry(box(-180))
        night.planet.mask_geometry(mask, polygon)
        output = self.base / "clipped.gpkg"
        self.assertEqual(night.clip(waterways, mask, output)["river"], 2)
        ds = ogr.Open(str(output))
        stretches = [row.GetGeometryRef().GetPoints() for row in ds.GetLayer()]
        west = next(line for line in stretches if line[0][0] > 0)
        east = next(line for line in stretches if line[0][0] < 0)
        self.assertEqual(west[0], tuple(point_a))
        self.assertEqual(east[-1], tuple(point_b))
        self.assertEqual((west[-1][0], east[0][0]), (180, -180))
        self.assertEqual(west[-1][1], east[0][1])

    def test_rerun_skips_success_and_retries_failures(self):
        with patch.object(night,"guard",return_value=nullcontext()), patch.object(night,"calculate") as calc:
            empty = lambda k: dict(empty=True, id=str(k))
            calc.side_effect = [empty(1), ValueError("one bad basin"), empty(3)]
            with patch.object(night.traceback, "print_exc"), self.assertRaises(RuntimeError):
                night.process(self.base, [1,2,3], None, None)
            self.assertEqual(calc.call_count,3)
            calc.side_effect = [empty(2), empty(3)]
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

    def test_graph_connections_close_without_garbage_collection(self):
        import gc
        import sqlite3
        from contextlib import closing
        path = self.base / "ranked.gpkg"
        with closing(sqlite3.connect(path)) as db:
            db.execute("""CREATE TABLE osm_segments(fid,node_from,node_to,length_m,osm_id,
                raw_index,river_index,upstream_unique_km,braid_id,name,rank_status,headwater_hint,waterway)""")
        enabled = gc.isenabled()
        gc.disable()
        try:
            before, _ = night.descriptor_usage()
            for _ in range(50):
                night.volga_channels.graph(path)
                night.volga_channels.read_extra(path)
            self.assertEqual(night.descriptor_usage()[0],before)
        finally:
            if enabled:
                gc.enable()
            gc.collect()

    def test_terminal_arms_do_not_modify_graph_during_discovery(self):
        from pilot_volga_forks import discover
        rows = {1:(1,2,1000,"10",12,12,100,0,"Река","normal"),
                2:(2,3,200,"10",12,12,100,1,"Река","normal"),
                3:(2,4,50,"11",1,12,1,1,"ерик","normal")}
        gates, ambiguous, _ = discover(rows,{2:[1],3:[2],4:[3]},
                                       {i:"normal" for i in rows},(None,None))
        self.assertEqual((gates,ambiguous),([],1))
        rows[3] = (2,3,*rows[3][2:])
        gates, _, _ = discover(rows,{2:[1],3:[2,3]},{i:"normal" for i in rows},(None,None))
        self.assertEqual([(a,b) for a,b,_ in gates],[(1,3)])

    def test_resource_failure_stops_and_resume_keeps_order(self):
        import errno
        def result(key):
            folder = self.base / 'basins' / str(key) / 'run-1'
            folder.mkdir(parents=True)
            file = folder / 'candidate.gpkg'
            file.write_bytes(b'fixture')
            return dict(id=str(key),empty=False,version='run-1',sha256=night.sha(file))
        ids = [1,2,3]
        with patch.object(night,'guard',return_value=nullcontext()), patch.object(night,'calculate') as calc, \
                patch.object(night.traceback,'print_exc'):
            calc.side_effect = [result(1),OSError(errno.EMFILE,"Too many open files")]
            with self.assertRaises(OSError):
                night.process(self.base,ids,None,None)
            report = night.read(self.base/'progress.json')
            self.assertEqual((report['phase'],report['failed']),('stopped',[2]))
            self.assertFalse((self.base/'basins/3/failed.json').exists())
            calc.side_effect = [result(2),result(3)]
            entries = night.process(self.base,ids,None,None)
            self.assertEqual([e['id'] for e in entries],['1','2','3'])
            self.assertEqual(night.read(self.base/'progress.json')['reused'],1)
            calc.side_effect = [result(4)]
            entries = night.process(self.base,[1,4,2,3],None,None)
            self.assertEqual([e['id'] for e in entries],['1','4','2','3'])

    def test_low_limit_and_worker_exhaustion(self):
        import subprocess
        with patch.object(night,"descriptor_usage",return_value=(60,64)), patch.object(night,"calculate") as calc:
            with self.assertRaises(OSError):
                night.process(self.base,[1,2,3],None,None)
            calc.assert_not_called()
        self.assertEqual(night.read(self.base/'progress.json')['phase'],'stopped')
        self.assertTrue(night.system_failure(subprocess.CalledProcessError(
            1,'worker',stderr='OSError: [Errno 24] Too many open files')))
        self.assertFalse(night.system_failure(ValueError("one malformed geometry")))

    def test_progress_in_live_monitor(self):
        from backend import monitor
        folder = self.base / "national/261207"
        folder.mkdir(parents=True)
        old = dict(total=1787,completed=1338,failed=list(range(449)),empty=155)
        night.save(folder/'progress.json',old)
        self.assertIn('ошибок 449',' '.join(monitor.basin_rows(self.base,{})))
        night.progress(folder,'ranking',total=1787,completed=1338,reused=1338,
                       failed=[],current=3080001840,empty=155)
        unit = {monitor.BASINS:dict(ActiveState='active',MainPID=str(night.os.getpid()))}
        with patch.object(monitor,'unit_snapshot',side_effect=[(unit,''),({},'')]), \
             patch.object(monitor,'unit_journal',return_value=([],'')) as journal, \
             patch.object(monitor,'resources',return_value=[]), patch.object(monitor,'sources',return_value=[]):
            text = ' '.join(monitor.view(self.base,monitor.UNITS[0],mode='processes'))
            self.assertEqual(journal.call_args.args[0],monitor.BASINS)
            for s in ('1338/1787','ID 3080001840','осталось 449','FD ','пустых 155'):
                self.assertIn(s,text)
