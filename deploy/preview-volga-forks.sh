#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname -- "$0")/.."
project=$(cd .. && pwd)
work="$project/work"
[[ "$project" != /mnt/nod/* ]] || mountpoint -q /mnt/nod
source="${1:-$work/volga-lazy.7xgRYx}"
ranked="$source/coarse/01-ranked/01-ranked.gpkg"
base="$source/http"
for file in "$ranked" "$source/basin/catchment.gpkg" "$base/current.json" "$base/qa-context.json" "$base/relief-tiles.json"; do
  [[ -s "$file" ]] || { echo "Не найдено: $file" >&2; exit 1; }
done
ctx=$(/usr/bin/python3 -c 'import json,re,sys; v=json.load(open(sys.argv[1]))["release"]; assert re.fullmatch(r"ctx-[a-zA-Z0-9]+",v); print(v)' "$base/qa-context.json")
[[ -d "$base/$ctx" && -d "$base/relief-tiles" ]]
run=$(mktemp -d "$work/volga-fork.XXXXXX")
root="$run/http"
mkdir "$root" "$run/index"
cp "$base/current.json" "$root/"
echo "Опытный каталог всего бассейна: $run"
/usr/bin/python3 -u - "$PWD" "$project" "$run" "$ranked" "$source/basin/catchment.gpkg" <<'PY'
import json
from pathlib import Path
import subprocess
import sys
repo, project, run, ranked, mask = map(Path,sys.argv[1:])
sys.path.insert(0,str(repo/"backend"))
from manager import Manager

config = project/"backend-config.json"
if not config.is_file():
    config = run/"local-guard.json"
    config.write_text(json.dumps({"root":str(project),"python":sys.executable}))
manager = Manager(config)
if manager.root != project:
    raise ValueError("Конфигурация относится к другому рабочему каталогу.")
with manager.guard():
    subprocess.run([sys.executable,"-u",str(repo/"tools/pilot_volga_forks.py"),
                    str(ranked),str(run/"data"),"--runtime",str(project/"work/runtime")],check=True)
    cache = project/"work/map-http/map-cache"
    if (cache/"maplibre-gl-5.24.1.tgz").is_file():
        (run/"map-cache").symlink_to(cache,target_is_directory=True)
    subprocess.run([sys.executable,"-u",str(repo/"web/build.py"),str(run/"data/candidate.gpkg"),
                    "--layer","osm_segments","--root",str(run/"http"),"--clip-basin",str(mask),
                    "--progressive-ranks","--no-activate","--lazy-store",str(run/"index"),
                    "--release","volga-forks","--maxzoom","12"],check=True)
PY
cp "$root/river-tiles/volga-forks/manifest.json" "$root/current.json"
for path in qa-context.json "$ctx" relief-tiles.json relief-tiles; do
  ln -s "$base/$path" "$root/$path"
done
bind="${RR_PREVIEW_BIND:-192.168.1.81}"
printf 'Было: http://%s:18771/?release=volga-gradual&basins=sub#11.5/53.061/49.713\n' "$bind"
printf 'Стало: http://%s:18774/?release=volga-forks&basins=sub#11.5/53.061/49.713\n' "$bind"
echo "Сравнение: $run/data/comparison.json"
exec /usr/bin/python3 -u "$PWD/web/lazy_tiles.py" --root "$root" --store "$run/index" --bind "$bind" --port 18774
