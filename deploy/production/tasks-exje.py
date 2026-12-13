"""Add read-only monitor routes to the existing site, preserving local settings."""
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
    if "location = /river-range/tasks.json" not in location:
        index = location.index("\n",location.index(start))
        # Insert after parent's proxy include and directives, before the next location.
        index = location.index("    location ",index)
        location = location[:index]+"""    location = /river-range/tasks.json {
        include /etc/nginx/river-range.proxy.conf;
        proxy_cache_bypass 1;
        proxy_no_cache 1;
    }

"""+location[index:]
    return cache,location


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
        except BaseException:
            for path in paths:
                shutil.copy2(backup/path.name,path)
            raise
    print("Маршруты монитора готовы")


if __name__=="__main__":
    main()
