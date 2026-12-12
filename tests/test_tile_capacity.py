"""Regression for the 24-request burst on Volga, December 12."""
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from http.client import HTTPConnection
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from backend.monitor import warm_rows, breakdown
from deploy.production.edge_stats import LogWindow
from web.lazy_tiles import Handler, PreviewServer, Tiles, RENDER_CLIENTS
from web.tile_stats import Day
from web.warm import progress


class Quiet(Handler):
    def log_message(self,*args):
        pass


class Capacity(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root=Path(tmp.name)
        store=root/"index"
        store.mkdir()
        (store/"volga-channels.gpkg").touch()
        self.river="/river-tiles/volga-channels"
        release=root/self.river[1:]
        release.mkdir(parents=True)
        (release/"manifest.json").write_text(json.dumps(
            dict(release="volga-channels",basin_clip=True,maxzoom=12,bounds=[31,45,61,62],layers={"main":5})))
        self.paths=["/ctx-5qr6d70p/8/167/74.mvt","/relief-tiles/russia-relief-20261210-134400/10/671/301.png",
                    self.river+"/5/20/10.mvt","/current.json"]
        for name in self.paths:
            file=root/name[1:]
            file.parent.mkdir(parents=True,exist_ok=True)
            file.write_bytes(b"ready")
        self.tiles=Tiles(root,store)
        ready=self.tiles.cache/"volga-channels/8/169/74.mvt"
        ready.parent.mkdir(parents=True)
        ready.write_bytes(b"ready")
        self.paths.append(self.river+"/8/169/74.mvt")
        server=PreviewServer(("127.0.0.1",0),partial(Quiet,directory=str(root)))
        self.server=server
        server.tiles=self.tiles
        thread=threading.Thread(target=server.serve_forever,args=(.015,),daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join,3)
        self.addCleanup(server.shutdown)

    def get(self,path):
        conn=HTTPConnection("127.0.0.1",self.server.server_port,timeout=6)
        try:
            conn.request("GET",path)
            r=conn.getresponse()
            return r.status,r.read()
        finally:
            conn.close()

    def test_cold_burst_and_ready_layers(self):
        gate=threading.Event()
        def render(*args,**kwargs):
            gate.wait(5)
            return b"new"
        with patch.object(self.tiles,"build",side_effect=render), ThreadPoolExecutor(32) as pool:
            jobs=[pool.submit(self.get,self.river+f"/10/{x}/300.mvt") for x in range(660,684)]
            try:
                for _ in range(250):
                    if self.tiles.status()["waiting"]==22:
                        break
                    time.sleep(.01)
                stats=self.tiles.status()
                self.assertEqual((stats["active"],stats["waiting"]),(2,22))
                extra=self.get(self.river+"/10/671/299.mvt")
                self.assertEqual(extra[0],503)
                responses=list(pool.map(self.get,self.paths))
                self.assertEqual(responses,[(200,b"ready")]*5)
                current=self.server.snapshot()
                self.assertEqual((current["refused"],current["http_refused"],current["failed"]),(1,0,0))
                self.assertEqual(current["minute"]["codes"],{"503":1})
                self.assertFalse(any(j.done() for j in jobs))
            finally:
                gate.set()
            self.assertTrue(all(j.result()==(200,b"new") for j in jobs))
            self.assertEqual(self.tiles.status()["waiting"],0)
            self.assertEqual(len(jobs),RENDER_CLIENTS)

    def test_http_refusal_count(self):
        with patch.object(self.server.slots,"acquire",return_value=False):
            self.assertEqual(self.get("/current.json")[0],503)
        self.assertEqual(self.server.snapshot()["http_refused"],1)

    def test_stats_transport(self):
        log=self.tiles.store/"log"
        now=time.time()
        stamp=time.strftime("%Y-%m-%dT%H:%M:%S%z",time.localtime(now))
        log.write_text("".join(f'{stamp} "GET /river-range/ctx-x/8/4/2.mvt" {n} cache=MISS origin=- seconds=0.1 bytes=5\n'
                               for n in (401,404,499,503,502,403,200)))
        window=LogWindow(log)
        data=dict(window.sample(now),cache=0)
        window.fd.close()
        self.assertEqual(data["day"]["codes"],{"401":1,"404":1,"499":1,"503":1,"4xx":1,"5xx":1})
        self.assertEqual(data["day"]["codes"],data["codes"])
        self.assertIn("499",breakdown(data))
        self.server.server_address=("127.0.0.1",18776)
        for expected in [204,400]:
            conn=HTTPConnection("127.0.0.1",self.server.server_port,timeout=3)
            conn.request("POST","/_rr_stats",json.dumps(data),{"Host":"127.0.0.1:18084","Content-Type":"application/json"})
            response=conn.getresponse()
            response.read()
            self.assertEqual(response.status,expected)
            conn.close()
            data["codes"]["503"]+=1
        self.assertEqual(self.server.snapshot()["edge"]["codes"]["503"],1)


class Progress(unittest.TestCase):
    def test_resume_rate(self):
        info=dict(done=460,total=1238,existing=457,state="running",timestamp=100)
        progress(info,60)
        self.assertEqual(info["per_min"],3)
        self.assertEqual(info["eta"],778*20)
        text=" ".join(warm_rows(info,100))
        self.assertIn("37.2%",text)
        self.assertIn("4:19:20",text)
        self.assertNotIn("осталось", " ".join(warm_rows(info,300)))
        info["state"]="complete"
        self.assertNotIn("осталось"," ".join(warm_rows(info,101)))

    def test_previous_day_format(self):
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/"tile-day.json"
            path.write_text('{"1":[10,3,2,123]}')
            day=Day(path)
            day.add(65,False,True,code=503)
            self.assertEqual(day.snapshot(65)["codes"],{"unknown":2,"503":1})
            day.persist(65,force=True)
            self.assertEqual(Day(path).snapshot(65)["errors"],3)
