"""Aggregate the last minute and 24 hours of River Range tile traffic on exje."""
from datetime import datetime
import json
import os
import sys
from collections import deque
from pathlib import Path
import re
import subprocess
import time
from urllib.request import build_opener, ProxyHandler, Request

if __package__:
    from web.tile_stats import Day, codes
else:
    sys.path.insert(0,str(Path(__file__).resolve().parent))
    from tile_stats import Day, codes

LOG = Path("/var/log/nginx/river-range-cache.log")
CACHE = Path("/var/cache/nginx/river-range")
LINE = re.compile(r'^(\S+) "(?:GET|HEAD) /river-range/[^"]+\.(?:mvt|png|webp)" (\d{3}) '
                  r'cache=(\S+) origin=\S+ seconds=([\d.]+)(?: bytes=(\d+))?$')


def parse(line,now):
    match=LINE.fullmatch(line.strip())
    if not match:
        return None
    stamp,code,cache,seconds,size=match.groups()
    try:
        when=datetime.fromisoformat(stamp).timestamp()
        latency=float(seconds)
    except (ValueError,OverflowError,OSError):
        return None
    if 0<=now-when<86400:
        return when,latency,cache=="HIT",int(code),int(size) if size else -1


def totals(rows):
    hits=[r[4] for r in rows if r[2]]
    return dict(total=len(rows),hits=len(hits),errors=sum(r[3]>=400 for r in rows),
                mean_ms=round(sum(r[1] for r in rows)*1000/max(1,len(rows))),
                saved=-1 if -1 in hits else sum(hits))


def summarize(lines,now):
    return totals([row for line in lines if (row:=parse(line,now)) and now-row[0]<60])


class LogWindow:
    """Read each completed line once, following Debian log rotation by inode."""
    def __init__(self,path):
        self.path=path
        self.day=Day()
        self.fd=None
        self.recent=deque()

    def consume(self,f,now):
        while True:
            pos=f.tell()
            line=f.readline()
            if not line.endswith(b"\n"):
                f.seek(pos)
                break
            row=parse(line.decode(errors="replace"),now)
            if row:
                when,_,hit,code,size=row
                self.day.add(when,hit,code>=400,size,code=code)
                if now-when<60:
                    self.recent.append(row)

    def sample(self,now):
        if self.fd is None:
            rotated=self.path.with_suffix(".log.1")
            if rotated.is_file() and now-rotated.stat().st_mtime<86400:
                with rotated.open("rb") as f:
                    self.consume(f,now)
            self.fd=self.path.open("rb")
        st=self.path.stat()
        if st.st_ino!=os.fstat(self.fd.fileno()).st_ino:
            self.consume(self.fd,now)
            self.fd.close()
            self.fd=self.path.open("rb")
        elif st.st_size<self.fd.tell():
            self.fd.seek(0)
        self.consume(self.fd,now)
        self.recent=deque(row for row in self.recent if 0<=now-row[0]<60)
        return dict(totals(self.recent),codes=codes(r[3] for r in self.recent),day=self.day.snapshot(now))


def main():
    window=LogWindow(LOG)
    size = -1
    next_scan = 0
    opener = build_opener(ProxyHandler({}))
    while True:
        try:
            if time.monotonic() >= next_scan:
                result = subprocess.run(["du","-sx","-B1",CACHE], capture_output=True, timeout=60)
                size = int(result.stdout.split()[0]) if not result.returncode else -1
                next_scan = time.monotonic()+600
            now = time.time()
            data = dict(window.sample(now),cache=size)
            request = Request("http://127.0.0.1:18084/_rr_stats", data=json.dumps(data).encode(),
                              headers={"Content-Type":"application/json"})
            with opener.open(request,timeout=4) as response:
                if response.status != 204:
                    print("Unexpected status", response.status, flush=True)
        except (OSError, ValueError, subprocess.TimeoutExpired) as err:
            print(err,flush=True)
        time.sleep(20)


if __name__ == "__main__":
    main()
