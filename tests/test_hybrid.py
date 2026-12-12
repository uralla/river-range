from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from datetime import datetime
import io
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from deploy.production.edge_stats import LogWindow
from tools import workspace as ws
from web.lazy_tiles import Tiles, envelope
from web.tile_stats import Day
from web.warm import INCIDENT, RELEASES, plan, run

BOUNDS=[31.97083333333335,45.5916666666667,60.46666666666668,61.96203816731773]


def write(p,value):
    p.parent.mkdir(parents=True,exist_ok=True)
    p.write_text(value if isinstance(value,str) else json.dumps(value))


class Hybrid(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.run_dir=self.root/ws.NEW
        for name in RELEASES:
            meta=dict(release=name,basin_clip=True,maxzoom=12,bounds=BOUNDS,layers={"main":5})
            write(self.run_dir/"http/river-tiles"/name/"manifest.json",meta)
            write(self.run_dir/"index"/(name+".gpkg"),"test")
        write(self.run_dir/"http/current.json",meta)
        self.tiles=Tiles(self.run_dir/"http",self.run_dir/"index")

    def test_plan_and_resume(self):
        jobs=plan(self.tiles)
        self.assertEqual(len(set(jobs)),1238)
        self.assertEqual(jobs[:8],[("volga-base",*p) for p in INCIDENT])
        self.assertEqual({j[1] for j in jobs},{6,7,8})
        with patch("web.warm.plan",return_value=jobs[:8]),patch.object(Tiles,"build",return_value=b"") as render:
            run(self.run_dir,offline=True)
            run(self.run_dir,offline=True)
            self.assertEqual(render.call_count,8)
            self.assertEqual(json.loads((self.tiles.store/"warm.json").read_text())["existing"],8)

    @unittest.skipUnless(shutil.which("ogr2ogr"),"requires GDAL")
    def test_incident_render(self):
        features=[]
        for tile in INCIDENT:
            w,s,e,n=envelope(*tile)
            features.append(dict(type="Feature",properties={"river_index":8},geometry=dict(
                type="LineString",coordinates=[[(w+e)/2,(s+n)/2],[(w+e)/2+.2,(s+n)/2+.2]])))
        data=self.root/"data.geojson"
        write(data,dict(type="FeatureCollection",features=features))
        db=self.tiles.store/"volga-base.gpkg"
        db.unlink()
        subprocess.run(["ogr2ogr","-f","GPKG",db,data,"-nln","main"],check=True)
        with ThreadPoolExecutor(8) as pool:
            results=list(pool.map(lambda p:self.tiles.get("volga-base",*p,background=True), INCIDENT))
        self.assertTrue(all(data and tag=="MISS" for data,tag in results))
        self.assertTrue(all(self.tiles.get("volga-base",*p)[1]=="HIT" for p in INCIDENT))

    def test_singleflight_and_bound(self):
        release=threading.Event()
        gate=threading.Barrier(13)
        def blocked(*args,**kw):
            release.wait(5)
            return b"mvt"
        def query(i):
            gate.wait(timeout=5)
            return self.tiles.get("volga-base",*INCIDENT[i%4])
        with patch.object(self.tiles,"build",side_effect=blocked) as render, ThreadPoolExecutor(12) as pool:
            tasks=[pool.submit(query,i) for i in range(12)]
            gate.wait(timeout=5)
            try:
                for _ in range(100):
                    stats=self.tiles.status()
                    if stats["joined"]==8 and stats["waiting"]==2:
                        break
                    time.sleep(.01)
                self.assertEqual((stats["joined"],stats["waiting"],stats["active"]),(8,2,2))
            finally:
                release.set()
            results=[t.result() for t in tasks]
            self.assertEqual(render.call_count,4)
            self.assertEqual(results.count((b"mvt","SHARED")),8)
            self.assertFalse(self.tiles.pending)

    def test_retry_error_and_recovery(self):
        with patch.object(self.tiles.capacity,"wait_for",side_effect=[False,False]):
            with self.assertRaises(TimeoutError):
                self.tiles.get("volga-base",*INCIDENT[0])
        stats=self.tiles.status()
        self.assertEqual((stats["retries"],stats["waiting"],stats["active"]),(1,0,0))
        self.assertIn("17",stats["last_errors"][0]["reason"])
        with patch.object(self.tiles,"build",return_value=b"data"):
            self.assertEqual(self.tiles.get("volga-base",*INCIDENT[0])[1],"MISS")

    def test_cleanup_roundtrip(self):
        qa=self.root/ws.QA
        http=self.run_dir/"http"
        (self.root/"current").symlink_to(self.run_dir)
        write(qa/"qa-context.json",dict(release="ctx-5qr6d70p"))
        write(qa/"ctx-5qr6d70p/5/1/2.mvt","live")
        write(qa/"relief-tiles.json",dict(release="active"))
        write(qa/"relief-tiles/active/z.png","live")
        for f in qa.iterdir():
            (http/f.name).symlink_to(f)
        old=qa/"river-tiles/old/5/1/2.mvt"
        write(old,"old")
        with patch.multiple(ws,WORK=self.root,CANDIDATES=ws.OLD_TILES,HOLD=".retired-map-20261212"), \
                patch.object(ws,"verify"), redirect_stdout(io.StringIO()):
            write(old.parent/"unexpected.gpkg","unknown")
            with self.assertRaises(RuntimeError):
                ws.retire()
            (old.parent/"unexpected.gpkg").unlink()
            ws.retire()
            ws.restore()
            self.assertTrue(old.exists())
            ws.retire()
            with patch("builtins.input",return_value="УДАЛИТЬ"):
                ws.purge()
            self.assertFalse(old.exists())
            self.assertTrue((http/"ctx-5qr6d70p/5/1/2.mvt").exists())
            self.assertTrue((http/"relief-tiles/active/z.png").exists())

    def test_day_and_rotation(self):
        path=self.root/"day.json"
        day=Day(path)
        day.add(60,True,False,360)
        day.persist(65)
        self.assertEqual(Day(path).snapshot(86400)["hits"],1)
        self.assertEqual(day.snapshot(86460)["hits"],0)
        log=self.root/"test.log"
        stamp="2026-12-12T19:00:00+05:00"
        now=datetime.fromisoformat(stamp).timestamp()
        line=stamp+' "GET /river-range/river-tiles/volga-base/7/2/3.mvt" 200 cache=HIT origin=- seconds=0.010 bytes=123\n'
        write(log,line)
        window=LogWindow(log)
        self.assertEqual(window.sample(now)["hits"],1)
        self.assertEqual(window.sample(now+20)["day"]["hits"],1)
        log.rename(self.root/"test.log.1")
        write(log,line.replace("HIT","MISS"))
        stats=window.sample(now+61)
        self.assertEqual((stats["total"],stats["day"]["total"],stats["day"]["saved"]),(0,2,123))
        window.fd.close()

    def test_live_request(self):
        from functools import partial
        from urllib.request import Request, urlopen
        from web.lazy_tiles import PreviewServer, Handler
        from web import warm
        server=PreviewServer(("127.0.0.1",0),partial(Handler,directory=str(self.run_dir/"http")))
        self.addCleanup(server.server_close)
        server.tiles=self.tiles
        threading.Thread(target=server.serve_forever,daemon=True).start()
        self.addCleanup(server.shutdown)
        address=f"http://127.0.0.1:{server.server_port}"
        def local(req,timeout):
            return urlopen(Request(address+req.selector,headers=dict(req.header_items(),Host="127.0.0.1:18776")),timeout=timeout)
        with patch.object(warm.HTTP,"open",side_effect=local),patch.object(self.tiles,"build",return_value=b"tile") as build:
            warm.request_tile("volga-base/7/85/40.mvt")
            self.assertTrue(build.call_args.kwargs["background"])
            self.assertEqual(self.tiles.get("volga-base",7,85,40),(b"tile","HIT"))
            self.assertEqual(server.snapshot()["minute"]["total"],0)
