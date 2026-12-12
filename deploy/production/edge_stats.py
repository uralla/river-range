"""Aggregate only the last minute of River Range tile traffic on exje."""
from datetime import datetime
import json
from pathlib import Path
import re
import subprocess
import time
from urllib.request import build_opener, ProxyHandler, Request

LOG = Path("/var/log/nginx/river-range-cache.log")
CACHE = Path("/var/cache/nginx/river-range")
LINE = re.compile(r'^(\S+) "(?:GET|HEAD) /river-range/[^"]+\.(?:mvt|png|webp)" (\d{3}) '
                  r'cache=(\S+) origin=\S+ seconds=([\d.]+)(?: bytes=(\d+))?$')


def summarize(lines, now):
    total = hits = errors = saved = 0
    elapsed = 0.0
    for line in lines:
        match = LINE.fullmatch(line.strip())
        if not match:
            continue
        stamp, code, cache, seconds, size = match.groups()
        try:
            age = now - datetime.fromisoformat(stamp).timestamp()
            duration = float(seconds)
        except (ValueError, OverflowError):
            continue
        if not 0 <= age < 60:
            continue
        total += 1
        errors += int(code) >= 400
        elapsed += duration
        if cache == "HIT":
            hits += 1
            if size is None or saved < 0:
                saved = -1
            else:
                saved += int(size)
    return dict(total=total, hits=hits, errors=errors,
                mean_ms=round(elapsed*1000/max(total,1)), saved=saved)


def recent(path):
    with path.open("rb") as f:
        f.seek(max(0, f.seek(0, 2)-4*1024**2))
        return f.read().decode(errors="replace").splitlines()


def main():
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
            rows = recent(LOG)
            rotated = LOG.with_suffix(".log.1")
            if rotated.exists() and now - rotated.stat().st_mtime < 65:
                rows.extend(recent(rotated))
            data = dict(summarize(rows,now), cache=size)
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
