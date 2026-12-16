#!/usr/bin/env python3
"""Indexed river tiles for LAN previews and the loopback production service."""
import argparse
from collections import deque
from concurrent.futures import Future
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
import json
import math
from pathlib import Path
import re
import subprocess
import time
import tempfile
from threading import BoundedSemaphore, Condition, Event, Lock, Thread
from urllib.parse import urlsplit

if __package__:
    from .tile_stats import Day, codes, valid_codes
else:
    from tile_stats import Day, codes, valid_codes

TILE = re.compile(r"/river-tiles/([a-z0-9][a-z0-9-]{0,63})/(\d{1,2})/(\d{1,4})/(\d{1,4})\.mvt")
MAX_BYTES = 2 * 1024 * 1024
MARGIN = 1 / 16


def envelope(z, x, y):
    n = 1 << z
    lon = lambda u: u * 360 / n - 180
    lat = lambda v: math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * v / n))))
    return (lon(x - MARGIN), lat(y + 1 + MARGIN),
            lon(x + 1 + MARGIN), lat(y - MARGIN))


# Waiters sharing a render also consume an HTTP thread. Bound all of them
# together so a cold map cannot occupy the file-serving reserve.
RENDER_CLIENTS = 24
FILE_RESERVE = 24
WORKERS = 2


class RenderBusy(OSError):
    pass


class Tiles:
    def __init__(self, root, store):
        self.store = store
        self.cache = store / "cache"
        self.cache.mkdir(exist_ok=True, mode=0o700)
        self.stats_lock = Lock()
        self.capacity = Condition(self.stats_lock)
        self.order = deque()
        self.stats = dict(active=0, hit=0, miss=0, outside=0, failed=0)
        self.active_tiles = set()
        self.pending = {}
        self.errors = deque(maxlen=6)
        self.stats.update(waiting=0, joined=0, shared=0, retries=0, refused=0)
        self.release = {}
        for db in store.glob("*.gpkg"):
            path = root / "river-tiles" / db.stem / "manifest.json"
            if path.is_file():
                meta = json.loads(path.read_text())
                if meta.get("basin_clip") and meta["release"] == db.stem:
                    self.release[db.stem] = meta
        if not self.release:
            raise ValueError("Нет готового индексированного выпуска")

    def status(self):
        with self.stats_lock:
            return {"enabled": True, **self.stats, "building": sorted(self.active_tiles),
                    "last_errors": list(self.errors)}

    def get(self, release, z, x, y, *, background=False):
        try:
            data, label = self.get_cached(release, z, x, y, background=background)
        except (OSError, subprocess.SubprocessError) as err:
            with self.stats_lock:
                self.stats["refused" if isinstance(err,RenderBusy) else "failed"] += 1
                reason = "Таймаут GDAL" if isinstance(err,subprocess.TimeoutExpired) else str(err)
                if isinstance(err,subprocess.CalledProcessError):
                    reason = f"GDAL {err.returncode}: " + (err.stderr or b"").decode(errors="replace")[-140:]
                self.errors.appendleft(dict(at=time.time(),tile=f"{release}/{z}/{x}/{y}",
                                            reason=reason[:180]))
            raise
        with self.stats_lock:
            self.stats[label.lower()] += 1
        return data, label

    def get_cached(self, release, z, x, y, *, background=False):
        meta = self.release[release]
        coords = envelope(z, x, y)
        w, s, e, n = meta["bounds"]
        if coords[0] > e or coords[2] < w or coords[1] > n or coords[3] < s:
            return b"", "OUTSIDE"
        target = self.cache / release / str(z) / str(x) / (str(y) + ".mvt")
        if target.is_file():
            return target.read_bytes(), "HIT"
        key = f"{release}/{z}/{x}/{y}"
        with self.stats_lock:
            if len(self.pending) + self.stats["joined"] >= RENDER_CLIENTS:
                raise RenderBusy("Заполнена очередь генерации")
            future = self.pending.get(key)
            owner = future is None
            if owner:
                self.pending[key] = future = Future()
            else:
                self.stats["joined"] += 1
        if not owner:
            try:
                return future.result(timeout=32), "SHARED"
            except TimeoutError as err:
                if future.done():
                    raise
                raise TimeoutError("Ожидание общего тайла") from err
            finally:
                with self.stats_lock:
                    self.stats["joined"] -= 1
        try:
            if target.is_file():
                data, label = target.read_bytes(), "HIT"
            else:
                data = self.render(key,target,release,z,x,y,coords,meta["layers"],background)
                label = "MISS"
            future.set_result(data)
            return data, label
        except BaseException as err:
            future.set_exception(err)
            raise
        finally:
            with self.stats_lock:
                self.pending.pop(key)

    def render(self, key, target, release, z, x, y, coords, layers, background):
        # Keep FIFO order across the second wait. No disk work under the lock.
        with self.capacity:
            self.order.append(key)
            self.stats["waiting"] += 1
            def ready():
                return self.order[0] == key and self.stats["active"] < WORKERS
            try:
                if not self.capacity.wait_for(ready, timeout=12):
                    self.stats["retries"] += 1
                    if not self.capacity.wait_for(ready, timeout=5):
                        raise TimeoutError("Очередь построения, 17 с")
                self.stats["active"] += 1
                self.active_tiles.add(key)
            finally:
                self.order.remove(key)
                self.stats["waiting"] -= 1
                self.capacity.notify_all()
        try:
            data = self.build(release,z,x,y,coords,layers,background=background)
            target.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as f:
                temp = Path(f.name)
                try:
                    f.write(data)
                    f.close()
                    temp.replace(target)
                finally:
                    temp.unlink(missing_ok=True)
            return data
        finally:
            with self.stats_lock:
                self.stats["active"] -= 1
                self.active_tiles.discard(key)
                self.capacity.notify_all()

    def build(self, release, z, x, y, coords, layers, *, background=False):
        active = [key for key in ("main", "tributaries", "details")
                  if key in layers and layers[key] <= z]
        if not active:
            return b""
        box = list(map(str, coords))
        with tempfile.TemporaryDirectory(dir=self.store, prefix=".tile-") as directory:
            dest = Path(directory) / "mvt"
            config = json.dumps({key: {"minzoom": z, "maxzoom": z} for key in active})
            subprocess.run(
                [*(["nice","-n","15","ionice","-c","3"] if background else []),
                 "ogr2ogr", "-q", "-f", "MVT", str(dest), str(self.store / (release + ".gpkg")),
                 *active, "-spat", *box, "-clipsrc", *box,
                 "-dsco", "FORMAT=DIRECTORY", "-dsco", "TILE_EXTENSION=mvt",
                 "-dsco", "COMPRESS=NO", "-dsco", f"MINZOOM={z}", "-dsco", f"MAXZOOM={z}",
                 "-dsco", "SIMPLIFICATION=1", "-dsco", "SIMPLIFICATION_MAX_ZOOM=0",
                 "-dsco", f"CONF={config}", "-dsco", f"MAX_SIZE={MAX_BYTES}", "--config", "GDAL_NUM_THREADS", "1"],
                check=True, timeout=15, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
            path = dest / str(z) / str(x) / (str(y) + ".mvt")
            return path.read_bytes() if path.is_file() else b""


class Handler(SimpleHTTPRequestHandler):
    def list_directory(self, path):
        self.send_error(404)
        return None

    def setup(self):
        super().setup()
        self.connection.settimeout(35)

    def do_POST(self):
        # The public Nginx route accepts GET/HEAD only. Only keep numeric counters in memory.
        if (self.path != "/_rr_stats" or self.server.server_address != ("127.0.0.1",18776)
                or self.client_address[0] != "127.0.0.1" or "Origin" in self.headers
                or self.headers.get("Host") != "127.0.0.1:18084"
                or self.headers.get("Content-Type") != "application/json"):
            return self.send_error(404)
        try:
            size = int(self.headers.get("Content-Length","0"))
            if not 1 <= size <= 1024:
                raise ValueError
            values = json.loads(self.rfile.read(size))
            if not isinstance(values,dict):
                raise ValueError
            daily = values.pop("day",None)
            minute_codes = values.pop("codes",None)
            daily_codes = daily.pop("codes",None) if isinstance(daily,dict) else None
            if daily is not None and (not isinstance(daily,dict)
                    or set(daily)!={"total","hits","errors","saved"}
                    or any(type(v) is not int or not -1<=v<=2**60 for v in daily.values())
                    or not 0<=daily["hits"]<=daily["total"]
                    or not 0<=daily["errors"]<=daily["total"]):
                raise ValueError
            if (set(values) != {"hits","total","mean_ms","errors","cache","saved"}
                    or any(type(v) is not int or not -1 <= v <= 2**60 for v in values.values())
                    or not 0 <= values["hits"] <= values["total"]
                    or not 0 <= values["errors"] <= values["total"] or values["mean_ms"] < 0):
                raise ValueError
            for bucket,counts in ((values,minute_codes),(daily,daily_codes)):
                if counts is not None:
                    if not valid_codes(counts,bucket["errors"]):
                        raise ValueError
                    bucket["codes"]=counts
        except ValueError:
            return self.send_error(400)
        with self.server.telemetry_lock:
            self.server.edge = dict(values, received=time.time(), day=daily)
        self.send_response(204)
        self.end_headers()

    def do_GET(self):
        self.respond(False)

    def do_HEAD(self):
        self.respond(True)

    def send_response(self, code, message=None):
        self.tile_code = code
        super().send_response(code, message)

    def send_header(self, keyword, value):
        if keyword == "X-River-Tile":
            self.tile_result = value
        super().send_header(keyword, value)

    def respond(self, head):
        path = urlsplit(self.path).path
        if not TILE.fullmatch(path):
            return self.respond_inner(head)
        self.warm = (self.client_address[0]=="127.0.0.1" and self.headers.get("X-RR-Warm")=="1"
                     and self.headers.get("Host")=="127.0.0.1:18776")
        if self.warm:
            stats = self.server.tiles.status()
            if stats["active"] or stats["waiting"]:
                self.send_response(429)
                self.send_header("Retry-After","1")
                self.end_headers()
                return
        token = self.server.begin_request(path, head)
        self.tile_code = None
        self.tile_result = None
        try:
            return self.respond_inner(head)
        finally:
            self.server.end_request(token, self.tile_code, self.tile_result, self.warm)

    def respond_inner(self, head):
        if urlsplit(self.path).path == "/tasks.json":
            report = getattr(self.server, "task_report", None)
            if report is None:
                return self.send_error(503, "Task status unavailable")
            self.send_response(200)
            self.send_header("Content-Type","application/json; charset=utf-8")
            self.send_header("Cache-Control","no-store")
            self.send_header("Content-Length",str(len(report)))
            self.end_headers()
            if not head:
                self.wfile.write(report)
            return
        match = TILE.fullmatch(urlsplit(self.path).path)
        if not match:
            return super().do_HEAD() if head else super().do_GET()
        release, *parts = match.groups()
        z, x, y = map(int, parts)
        meta = self.server.tiles.release.get(release)
        if meta is None or not meta.get("minzoom", 5) <= z <= min(meta["maxzoom"], 12) or max(x, y) >= 1 << z:
            return self.send_error(404)
        try:
            if z <= meta.get("static_maxzoom", 5):
                static = Path(self.directory) / "river-tiles" / release / str(z) / str(x) / (str(y) + ".mvt")
                data, status = (static.read_bytes() if static.is_file() else b""), "STATIC"
            elif head:
                # A metadata request must not start a tile render.
                cached = self.server.tiles.cache / release / str(z) / str(x) / (str(y) + ".mvt")
                if not cached.is_file():
                    return self.send_error(404)
                data, status = cached.read_bytes(), "HIT"
            else:
                data, status = self.server.tiles.get(release, z, x, y, background=self.warm)
        except (OSError, subprocess.SubprocessError) as err:
            self.log_error("Tile unavailable %s: %s", self.path, err)
            self.send_response(503)
            self.send_header("Retry-After", "2")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/vnd.mapbox-vector-tile")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "private, max-age=2592000, immutable")
        self.send_header("X-River-Tile", status)
        self.end_headers()
        if not head:
            self.wfile.write(data)


class PreviewServer(ThreadingHTTPServer):
    request_queue_size = 96
    def __init__(self, *args, **kwargs):
        self.slots = BoundedSemaphore(RENDER_CLIENTS + FILE_RESERVE)
        self.http_refused = 0
        self.telemetry_lock = Lock()
        self.requests = {}
        self.recent = deque(maxlen=12)
        self.sequence = 0
        self.edge = {}
        self.minute = deque(maxlen=60000)
        self.day = Day()
        super().__init__(*args, **kwargs)

    def begin_request(self, path, head):
        with self.telemetry_lock:
            self.sequence += 1
            self.requests[self.sequence] = (path, head, time.monotonic())
            return self.sequence

    def end_request(self, token, code, outcome, warm=False):
        with self.telemetry_lock:
            path, head, start = self.requests.pop(token)
            if warm:
                return
            self.day.add(time.time(),outcome=="HIT",(code or 500)>=400,code=code or 500)
            self.minute.append((time.monotonic(), time.monotonic()-start, code or 500, outcome))
            self.recent.appendleft({"tile": path, "method": "HEAD" if head else "GET",
                                    "seconds": round(time.monotonic()-start, 3),
                                    "code": code, "result": outcome})

    def snapshot(self):
        with self.telemetry_lock:
            active = [{"tile": path, "method": "HEAD" if head else "GET",
                       "seconds": round(time.monotonic()-start, 3)}
                      for path, head, start in self.requests.values()]
            recent = list(self.recent)
            now = time.monotonic()
            while self.minute and self.minute[0][0] <= now-60:
                self.minute.popleft()
            minute = dict(total=len(self.minute), errors=sum(v[2]>=400 for v in self.minute),
                          hits=sum(v[3]=="HIT" for v in self.minute),
                          mean_ms=round(sum(v[1] for v in self.minute)*1000/max(1,len(self.minute))))
            minute["codes"] = codes(v[2] for v in self.minute)
            busy = self.http_refused
            edge = self.edge
            day = self.day.snapshot(time.time())
        return {"timestamp": time.time(), "port": self.server_port, "http_refused":busy, **self.tiles.status(),
                "requests": active, "recent": recent, "minute": minute, "edge": edge, "day": day}

    def serve_forever(self, poll_interval=.5):
        stop = Event()
        self.day = Day(self.tiles.store/"tile-day.json")

        def report():
            path = self.tiles.store / "monitor.json"
            while not stop.is_set():
                try:
                    with self.telemetry_lock:
                        self.day.persist(time.time())
                    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as f:
                        temp = Path(f.name)
                        try:
                            json.dump(self.snapshot(), f)
                            f.close()
                            temp.replace(path)
                        finally:
                            temp.unlink(missing_ok=True)
                except OSError as err:
                    print(f"Монитор тайлов: {err}", flush=True)
                stop.wait(1)

        reporter = Thread(target=report, daemon=True)
        reporter.start()
        if self.server_address == ("127.0.0.1", 18776):
            import sys
            sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
            from backend.task_status import collect
            Thread(target=collect,args=(self,stop),daemon=True).start()
        try:
            super().serve_forever(poll_interval)
        finally:
            stop.set()
            reporter.join(timeout=2)
            with self.telemetry_lock:
                self.day.persist(time.time(),force=True)


    def process_request(self, request, address):
        if not self.slots.acquire(blocking=False):
            with self.telemetry_lock:
                self.http_refused += 1
            print("HTTP 503 Busy: лимит соединений до разбора запроса",flush=True)
            try:
                request.settimeout(.2)
                request.sendall(b"HTTP/1.0 503 Busy\r\nRetry-After: 2\r\nCache-Control: no-store\r\nContent-Length: 0\r\n\r\n")
            except OSError:
                pass
            finally:
                self.shutdown_request(request)
            return
        try:
            super().process_request(request, address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request, address):
        try:
            super().process_request_thread(request, address)
        finally:
            self.slots.release()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--store", type=Path, required=True)
    parser.add_argument("--bind", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=18770)
    args = parser.parse_args()
    address = ipaddress.IPv4Address(args.bind)
    if not (address.is_loopback or any(address in ipaddress.ip_network(net)
            for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))):
        parser.error("Предпросмотр только на loopback или LAN")
    root, store = args.root.resolve(), args.store.resolve()
    if store.is_relative_to(root):
        parser.error("Индекс и кэш должны быть вне HTTP-каталога")
    with PreviewServer((str(address), args.port), partial(Handler, directory=str(root))) as server:
        server.tiles = Tiles(root, store)
        print(f"Карта: http://{address}:{args.port}/", flush=True)
        server.serve_forever()


if __name__ == "__main__":
    main()
