"""Add read-only monitor routes to the existing site, preserving local settings."""
import time
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
from urllib.request import build_opener, ProxyHandler
import json

CACHE = Path("/etc/nginx/conf.d/river-range-cache.conf")
LOCATION = Path("/etc/nginx/river-range.location.conf")


def routes(cache, location):
    anchor = "    /river-range/ /index.html;"
    start = "location ^~ /river-range/ {"
    if cache.count(anchor)!=1 or location.count(start)!=1:
        raise ValueError("Нестандартные настройки River Range. Изменений нет.")
    for name in ("tasks.js","tasks.json"):
        rule = f"    /river-range/{name} /{name};"
        if rule not in cache:
            cache = cache.replace(anchor,anchor+"\n"+rule)
    if r"subbasins\.json" not in cache:
        cache=cache.replace(r"manifest\.json|audit",r"manifest\.json|subbasins\.json|audit")
    previous = """    location = /river-range/tasks.json {
        include /etc/nginx/river-range.proxy.conf;
        proxy_cache_bypass 1;
        proxy_no_cache 1;
    }

"""
    public = """    location = /river-range/tasks.json {
        auth_basic off;
        if ($request_method !~ ^(GET|HEAD)$) { return 405; }
        if ($river_range_origin_uri != "/tasks.json") { return 404; }
        proxy_pass_request_headers off;
        proxy_pass_request_body off;
        proxy_set_header Content-Length "";
        proxy_set_header Host 127.0.0.1;
        proxy_set_header Connection close;
        proxy_pass http://127.0.0.1:18084$river_range_origin_uri;
        proxy_connect_timeout 2s;
        proxy_read_timeout 5s;
        proxy_cache off;
        proxy_hide_header Cache-Control;
        add_header Cache-Control "no-store" always;
        add_header X-Robots-Tag "noindex, nofollow" always;
        add_header X-Content-Type-Options nosniff always;
    }

"""
    if previous in location:
        location = location.replace(previous,public,1)
    elif "location = /river-range/tasks.json" not in location:
        index = location.index("    location ",location.index(start))
        location = location[:index]+public+location[index:]
    elif public not in location:
        raise ValueError("Нестандартный маршрут tasks.json. Изменений нет.")
    download = r"""    ~^/river-range/(?<rr_basin>downloads/ru-[0-9]+-[0-9]+/[0-9]+\.gpkg)$ /$rr_basin;"""
    if download not in cache:
        if "downloads/" in cache or "rr_basin" in cache:
            raise ValueError("Нестандартное правило скачивания")
        marker = "    ~^/river-range/(?<rr_vendor>"
        if cache.count(marker) != 1:
            raise ValueError("Не найден список разрешённых путей")
        cache = cache.replace(marker, download + "\n" + marker)
    current = """    location = /river-range/current.json {
        include /etc/nginx/river-range.proxy.conf;
        proxy_cache_bypass 1;
        proxy_no_cache 1;
    }"""
    files = """    location ^~ /river-range/downloads/ {
        include /etc/nginx/river-range.proxy.conf;
        proxy_cache_bypass 1;
        proxy_no_cache 1;
        proxy_buffering off;
        add_header Content-Disposition attachment;
    }"""
    for block in (files, current):
        if block not in location:
            if block.splitlines()[0].strip() in location:
                raise ValueError("Нестандартное правило " + block.splitlines()[0])
            marker = "    # Stable paths"
            if block == current:
                marker = files
            if location.count(marker) != 1:
                raise ValueError("Не найдено место для маршрута")
            location = location.replace(marker, block + "\n\n" + marker)
    return cache,location


def probe():
    paths = ("", "current.json", "downloads/ru-20261213-152244/2080068680.gpkg", "tasks.json")
    for _ in range(10):
        codes = [subprocess.check_output([
            "curl", "--noproxy", "*", "--resolve", "uralla.ru:443:127.0.0.1",
            "-sSI", "--max-time", "8", "-o", "/dev/null", "-w", "%{http_code}",
            "https://uralla.ru/river-range/" + path], text=True) for path in paths]
        if codes == ["401", "401", "401", "200"]:
            print("Карта, current.json и GPKG требуют входа. Монитор доступен.")
            return
        time.sleep(1)
    raise RuntimeError(dict(zip(paths,codes)))



def main():
    if os.geteuid():
        raise SystemExit("Запустите от root на exje")
    subprocess.run(["nginx","-t"],check=True)
    opener = build_opener(ProxyHandler({}))
    with opener.open("http://127.0.0.1:18084/tasks.json",timeout=6) as reply:
        if json.load(reply).get("schema")!=1:
            raise SystemExit("Сначала обновите exje-bkp")
    paths = (CACHE,LOCATION)
    old = tuple(p.read_text() for p in paths)
    new = routes(*old)
    if old!=new:
        backup = Path(tempfile.mkdtemp(prefix="river-tasks-",dir="/root"))
        for path in paths:
            shutil.copy2(path,backup/path.name)
        print("Копии конфигурации",backup)
        try:
            for path,text in zip(paths,new):
                path.write_text(text)
            subprocess.run(["nginx","-t"],check=True)
            subprocess.run(["systemctl","reload","nginx"],check=True)
            probe()
        except BaseException:
            for path in paths:
                shutil.copy2(backup/path.name,path)
            subprocess.run(["nginx","-t"],check=True)
            subprocess.run(["systemctl","reload","nginx"],check=True)
            raise
    else:
        probe()
    print("Маршруты карты готовы")


if __name__=="__main__":
    main()
