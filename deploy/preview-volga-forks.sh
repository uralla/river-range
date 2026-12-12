#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname -- "$0")/.."
project=$(cd .. && pwd)
work="$project/work"
[[ "$project" != /mnt/nod/* ]] || mountpoint -q /mnt/nod
release=volga-forks
port=18774
if [[ "${1:-}" == --channels ]]; then
  shift
  release=volga-channels
  port=18775
fi
source="${1:-$work/processing/volga}"
ranked="$source/coarse/01-ranked/01-ranked.gpkg"
base="$source/http"
for file in "$ranked" "$source/basin/catchment.gpkg" "$base/current.json" "$base/qa-context.json" "$base/relief-tiles.json"; do
  [[ -s "$file" ]] || { echo "Не найдено: $file" >&2; exit 1; }
done
ctx=$(/usr/bin/python3 -c 'import json,re,sys; v=json.load(open(sys.argv[1]))["release"]; assert re.fullmatch(r"ctx-[a-zA-Z0-9]+",v); print(v)' "$base/qa-context.json")
[[ -d "$base/$ctx" && -d "$base/relief-tiles" ]]
run=$(mktemp -d "${RR_STAGE:-$work}/volga-fork.XXXXXX")
root="$run/http"
mkdir "$root" "$run/index"
cp "$base/current.json" "$root/"
echo "Опытный каталог всего бассейна: $run"
/usr/bin/python3 -u - "$PWD" "$project" "$run" "$ranked" "$source/basin/catchment.gpkg" "$release" <<'PY'
import json
from pathlib import Path
import subprocess
import sys
repo, project, run, ranked, mask = map(Path,sys.argv[1:6])
release = sys.argv[6]
sys.path.insert(0,str(repo/"backend"))
from manager import Manager

config = project/"backend-config.json"
if not config.is_file():
    config = run/"local-guard.json"
    config.write_text(json.dumps({"root":str(project),"python":sys.executable}))
manager = Manager(config)
if manager.root != project:
    raise ValueError("Конфигурация относится к другому рабочему каталогу.")
from contextlib import ExitStack
import fcntl
with ExitStack() as stack:
    if release == "volga-channels":
        planet = project/"work/planet-west"
        planet.mkdir(exist_ok=True)
        guard = stack.enter_context((planet/"prepare.lock").open("a"))
        try:
            fcntl.flock(guard,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit("Planet занята. Повторите запуск после завершения теста.")
    stack.enter_context(manager.guard())
    if release == "volga-channels":
        subprocess.run([sys.executable,"-u",str(repo/"tools/volga_channels.py"),
                        str(ranked),str(run/"data")],check=True)
    else:
        subprocess.run([sys.executable,"-u",str(repo/"tools/pilot_volga_forks.py"),
                    str(ranked),str(run/"data"),"--runtime",str(project/"work/runtime")],check=True)
    cache = project/"work/map-http/map-cache"
    if (cache/"maplibre-gl-5.24.1.tgz").is_file():
        (run/"map-cache").symlink_to(cache,target_is_directory=True)
    targets = [(release, run/"data/candidate.gpkg")]
    if release == "volga-channels":
        targets.insert(0, ("volga-base",ranked))
    for tag, gpkg in targets:
        subprocess.run([sys.executable,"-u",str(repo/"web/build.py"),str(gpkg),
                    "--layer","osm_segments","--root",str(run/"http"),"--clip-basin",str(mask),
                    "--progressive-ranks","--no-activate","--lazy-store",str(run/"index"),
                    "--release",tag,"--maxzoom","12"],check=True)
PY
cp "$root/river-tiles/$release/manifest.json" "$root/current.json"
for path in qa-context.json "$ctx" relief-tiles.json relief-tiles; do
  ln -s "$(realpath -e "$base/$path")" "$root/$path"
done
[[ ${RR_BUILD_ONLY:-0} == 1 ]] && exit 0
bind="${RR_PREVIEW_BIND:-192.168.1.81}"
printf 'Было: http://%s:18771/?release=volga-gradual&basins=sub#11.5/53.061/49.713\n' "$bind"
if [[ "$release" == volga-channels ]]; then
  printf 'Сравнение в одной карте: http://%s:18775/?release=volga-channels&compare=volga-base,volga-channels&basins=sub#11.5/53.061/49.713\n' "$bind"
else
  printf 'Стало: http://%s:18774/?release=volga-forks&basins=sub#11.5/53.061/49.713\n' "$bind"
fi
echo "Сравнение: $run/data/comparison.json"
exec /usr/bin/python3 -u "$PWD/web/lazy_tiles.py" --root "$root" --store "$run/index" --bind "$bind" --port "$port"
