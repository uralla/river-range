"""Populate the renderer cache for the active national z6 or Volga previews."""
import argparse
import fcntl
import json
import math
from pathlib import Path
import signal
import sys
import tempfile
import time
from urllib.error import HTTPError, URLError
from urllib.request import build_opener, ProxyHandler, Request

if __package__:
    from .lazy_tiles import Tiles, MARGIN, envelope
else:
    from lazy_tiles import Tiles, MARGIN, envelope

ORIGIN = "http://127.0.0.1:18776"
HTTP = build_opener(ProxyHandler({}))
RELEASES = ("volga-base", "volga-channels")
INCIDENT = ((8,167,80),(7,85,40),(7,83,39),(7,84,39),(7,82,39),(7,85,39),(6,42,20),(6,41,19))


def coordinates(bounds, zooms=range(6,9)):
    west,south,east,north = bounds
    if not (-180 <= west < east <= 180 and -85 <= south < north <= 85):
        raise ValueError("Неверные границы карты")
    for z in zooms:
        n = 1 << z
        def col(lon):
            return n*(lon+180)/360
        def row(lat):
            return n*(1-math.asinh(math.tan(math.radians(lat)))/math.pi)/2
        for x in range(max(0,math.floor(col(west)-MARGIN)), min(n,math.floor(col(east)+MARGIN)+1)):
            for y in range(max(0,math.floor(row(north)-MARGIN)), min(n,math.floor(row(south)+MARGIN)+1)):
                w,s,e,t = envelope(z,x,y)
                if w <= east and e >= west and s <= north and t >= south:
                    yield z,x,y


def plan(tiles):
    result = []
    for name in RELEASES:
        if name not in tiles.release:
            raise ValueError(f"Нет индекса {name}")
        points = list(coordinates(tiles.release[name]["bounds"]))
        result.extend((name,*p) for p in points)
    first = [("volga-base",*p) for p in INCIDENT if ("volga-base",*p) in result]
    return first + [p for p in result if p not in first]


def request_tile(path):
    for attempt in range(4):
        try:
            with HTTP.open(Request(ORIGIN+"/river-tiles/"+path, headers={"X-RR-Warm":"1"}),timeout=34) as response:
                if response.status != 200 or response.headers.get("X-River-Tile") not in ("HIT","MISS","SHARED"):
                    raise RuntimeError(f"Неожиданный ответ {path}")
                response.read()
                return
        except HTTPError as err:
            err.close()
            if err.code==429:
                return False
            if err.code!=503 or attempt==3:
                raise
        except (URLError,TimeoutError):
            if attempt==3:
                raise
        time.sleep(2**attempt)


def save(path, state):
    with tempfile.NamedTemporaryFile("w", dir=path.parent,delete=False) as f:
        json.dump(dict(state, timestamp=time.time()),f)
    Path(f.name).replace(path)


def progress(state, elapsed):
    # Cached files discovered at startup must not inflate the rendering rate.
    generated = state["done"] - state["existing"]
    remaining = state["total"] - state["done"]
    state["per_min"] = round(60*generated/elapsed,2) if elapsed>0 else 0
    state["eta"] = (round(remaining*elapsed/generated)
                    if generated>=3 and elapsed>0 and state["state"]=="running" else None)


def run(folder, offline=False, current_z6=False):
    run = folder.resolve(strict=True)
    store = run/"index"
    with (store/"warm.lock").open("a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        tiles = Tiles(run/"http",store)
        if current_z6:
            release = json.loads((run/"http/current.json").read_text())["release"]
            meta = tiles.release[release]
            if meta.get("static_maxzoom", 5) >= 6:
                print(f"{release}: z6 уже входит в выпуск", flush=True)
                return
            jobs = [(release,*p) for p in coordinates(meta["bounds"], (6,))]
        else:
            jobs = plan(tiles)
        status = store/"warm.json"
        state = dict(total=len(jobs),done=0,existing=0,state="running",failed=0)
        if not offline:
            info = json.loads((store/"monitor.json").read_text())
            if info.get("port")!=18776 or time.time()-info["timestamp"]>10 or "waiting" not in info:
                raise RuntimeError("Обновите и перезапустите river-range-map.service")
        missing = [(name,z,x,y) for name,z,x,y in jobs
                   if not (tiles.cache/f"{name}/{z}/{x}/{y}.mvt").is_file()]
        state["existing"] = state["done"] = len(jobs)-len(missing)
        start = time.monotonic()

        def report():
            progress(state,time.monotonic()-start)
            save(status,state)

        print("План z6" if current_z6 else "План z6–8",len(jobs),"осталось",len(missing),flush=True)
        try:
            for name,z,x,y in missing:
                path = f"{name}/{z}/{x}/{y}.mvt"
                state["tile"] = path
                target = tiles.cache/path
                if target.is_file():
                    state["existing"]+=1
                else:
                    report()
                    if offline:
                        tiles.get(name,z,x,y,background=True)
                    else:
                        heartbeat = time.monotonic()
                        while True:
                            if time.monotonic()-heartbeat >= 10:
                                report()
                                heartbeat = time.monotonic()
                            if folder.resolve()!=run:
                                raise RuntimeError("Сменился текущий выпуск")
                            if request_tile(path) is not False:
                                break
                            time.sleep(1)
                    if not target.is_file():
                        raise RuntimeError("Сервер использует другой кэш")
                state["done"]+=1
                if state["done"]%50==0:
                    print(state,flush=True)
            state.update(state="complete",tile="")
        except (KeyboardInterrupt,SystemExit):
            state.update(state="stopped")
            raise
        except Exception as err:
            state.update(state="failed",failed=1,error=str(err)[:180])
            raise
        finally:
            report()
            print(state,flush=True)


def stop(*args):
    raise SystemExit(0)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--candidate",type=Path)
    mode.add_argument("--current-z6",action="store_true")
    args=parser.parse_args()
    signal.signal(signal.SIGTERM,stop)
    work=Path(__file__).resolve().parents[2]/"work"
    folder=args.candidate or work/"current"
    if args.candidate and not folder.resolve().is_relative_to((work/"processing").resolve()):
        sys.exit("Только неопубликованный кандидат в work/processing")
    run(folder,offline=bool(args.candidate),current_z6=args.current_z6)
