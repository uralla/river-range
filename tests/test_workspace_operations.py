from datetime import datetime
from functools import partial
from http.client import HTTPConnection
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from tools import workspace as ws
from web.lazy_tiles import Handler, PreviewServer, Tiles
from deploy.production.edge_stats import summarize
from backend import monitor


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(data if isinstance(data,str) else json.dumps(data))


def fixture(work):
    shared = work/"map-http/qa"
    base = work/ws.BASE
    old = work/ws.OLD
    for folder in (base,old):
        (folder/"http").mkdir(parents=True)
    write(shared/"qa-context.json",dict(release="ctx-abcd1234"))
    write(shared/"relief-tiles.json",dict(release="test"))
    write(shared/"ctx-abcd1234/5/1/1.mvt","context")
    write(shared/"relief-tiles/test/5/1/1.png","relief")
    for p in shared.iterdir():
        (base/"http"/p.name).symlink_to(p)
        (old/"http"/p.name).symlink_to(base/"http"/p.name)
    for release in ("volga-base","volga-channels"):
        meta = dict(release=release,basin_clip=True,maxzoom=12,bounds=[31,45,61,62],layers={"main":5})
        write(old/"http/river-tiles"/release/"manifest.json",meta)
        write(old/"index"/(release+".gpkg"),"test")
    write(old/"http/current.json",meta)
    for name in ws.INPUTS:
        write(work/name,"source")
    write(work/"russia-large.aR1nw6/report.json",dict(ok=True))
    write(work/"russia-waterways.gpkg","different")
    write(work/"planet-west/261207/snapshot","planet")
    return old


class Migration(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name)/"work"
        self.old = fixture(self.work)
        env = self.work.parent/"map.env"
        write(env,f"RR_RUN={self.old}\n")
        for key,value in (("WORK",self.work),("ENV",env)):
            self.enterContext(patch.object(ws,key,value))
        self.enterContext(patch.object(ws.shutil,"disk_usage")).return_value.free = 100*2**30
        self.ctl = self.enterContext(patch.object(ws,"ctl",return_value="inactive"))
        self.probe = self.enterContext(patch.object(ws,"probe",side_effect=ws.check))
        self.enterContext(patch("builtins.print"))
        self.enterContext(patch.object(ws.time,"sleep"))

    def test_move_restore_purge(self):
        ws.prepare()
        self.assertEqual(ws.active(),self.work/"current")
        ws.retire()
        self.assertFalse(self.old.exists())
        ws.check(self.work/"current")
        self.assertTrue((self.work/"reports/legacy/russia-large.aR1nw6/report.json").exists())
        ws.restore()
        self.assertTrue(self.old.exists())
        ws.retire()
        with patch("builtins.input",return_value="нет"):
            ws.purge()
        self.assertTrue(ws.held())
        with patch("builtins.input",return_value="УДАЛИТЬ"):
            ws.purge()
        self.assertFalse((self.work/ws.HOLD).exists())
        self.assertTrue((self.work/"planet-west/261207/snapshot").exists())
        self.assertTrue((self.work/"russia-waterways.gpkg").exists())
        ws.check(self.work/"current")

    def test_failed_switch(self):
        self.probe.side_effect = RuntimeError("unhealthy")
        with self.assertRaises(RuntimeError):
            ws.prepare()
        self.assertEqual(ws.active(),self.old)
        self.assertFalse((self.work/ws.NEW).exists())
        self.assertTrue(self.old.exists())

    def test_live_link_blocks(self):
        ws.prepare()
        (self.work/"another-map").symlink_to(self.old/"http")
        with self.assertRaisesRegex(RuntimeError,"Ссылка"):
            ws.retire()
        self.assertTrue(self.old.exists())

    def test_foreign_manifest(self):
        write(self.work/ws.HOLD/"manifest.json",{"../other":[0,1]})
        with self.assertRaises(RuntimeError):
            ws.held()

    def test_old_service_blocks(self):
        ws.prepare()
        self.ctl.return_value = "active"
        with self.assertRaises(RuntimeError):
            ws.retire()
        self.assertTrue(self.old.exists())


class Telemetry(unittest.TestCase):
    def test_edge_window(self):
        stamp = "2026-12-12T19:00:00+05:00"
        now = datetime.fromisoformat(stamp).timestamp()
        log = stamp+' "GET /river-range/river-tiles/volga-base/7/2/3.mvt" 200 cache=HIT origin=- seconds=0.010 bytes=123'
        rows = [log,log.replace("HIT","MISS"),log.replace("19:00","18:59"),log.replace(".mvt",".json")]
        self.assertEqual(summarize(rows,now),dict(total=2,hits=1,errors=0,saved=123,mean_ms=10))

    @unittest.skipUnless(shutil.which("ogr2ogr"),"GDAL missing")
    def test_tile_http(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        work = Path(temp.name)
        old = fixture(work)
        write(work/"test.geojson",dict(type="LineString", coordinates=[[49.6,53],[49.8,53.1]]))
        db = old/"index/volga-base.gpkg"
        db.unlink()
        subprocess.run(["ogr2ogr","-f","GPKG",db,work/"test.geojson","-nln","main"],check=True)
        server = PreviewServer(("127.0.0.1",0),partial(Handler,directory=str(old/"http")))
        self.addCleanup(server.server_close)
        server.tiles = Tiles(old/"http",old/"index")
        port = server.server_port
        server.server_address = ("127.0.0.1",18776)
        threading.Thread(target=server.serve_forever,daemon=True).start()
        self.addCleanup(server.shutdown)
        for tag in ("MISS","HIT"):
            c = HTTPConnection("127.0.0.1",port,timeout=10)
            c.request("GET","/river-tiles/volga-base/8/163/83.mvt")
            r=c.getresponse()
            self.assertEqual(r.getheader("X-River-Tile"),tag)
            self.assertTrue(r.read())
            c.close()
        values = dict(total=2,hits=1,errors=0,saved=123,mean_ms=10,cache=555)
        for bad,code in [(True,400),(False,204)]:
            c = HTTPConnection("127.0.0.1",port,timeout=3)
            c.request("POST","/_rr_stats",json.dumps({} if bad else values),
                      {"Content-Type":"application/json","Host":"127.0.0.1:18084"})
            self.assertEqual(c.getresponse().status,code)
            c.close()
        info = server.snapshot()
        self.assertEqual(info["minute"]["hits"],1)
        self.assertEqual(info["edge"]["saved"],123)
        info["port"]=18776
        with patch.object(monitor,"records",return_value=[(old,info,True)]):
            self.assertIn("exje · 2/мин", " ".join(monitor.tile_rows(work)))

    def test_menu(self):
        with patch.object(sys,"path",[str(Path(__file__).resolve().parents[1]/"backend"),*sys.path]):
            import operations
            for _,items in operations.PAGES.values():
                for label,action in items.values():
                    if isinstance(action,str):
                        self.assertIn(action,operations.PAGES)
                    elif action[0]=="systemctl":
                        self.assertIn(action[3],operations.monitor.UNITS[:2])
