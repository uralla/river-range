#!/usr/bin/env bash
# A separate pilot; no changes to the national or Belaya preview.
set -euo pipefail
repo=$(cd -- "$(dirname -- "$0")/.." && pwd)
cd "$repo"
project=$(cd .. && pwd)
work="$project/work"
raw="${1:-$work/russia-extract.k1IV95/waterways.gpkg}"
hydro="$work/data/static/hydrobasins-eu-lev08-valid.gpkg"
source="$work/map-http/qa-russia-full-20261211"
py="$work/quality-venv/bin/python"
[[ -x "$py" ]] || py=/usr/bin/python3
if [[ "$project" == /mnt/nod/* ]]; then
  mountpoint -q /mnt/nod || { echo 'NOD не смонтирован' >&2; exit 1; }
fi
for file in "$raw" "$hydro" "$source/current.json" "$source/qa-context.json" "$source/relief-tiles.json"; do
  [[ -s "$file" ]] || { printf 'Нет файла: %s\n' "$file" >&2; exit 1; }
done
ctx=$(/usr/bin/python3 -c 'import json,re,sys; v=json.load(open(sys.argv[1]))["release"]; assert re.fullmatch(r"ctx-[a-zA-Z0-9]+",v); print(v)' "$source/qa-context.json")
for dir in "$source/$ctx" "$source/relief-tiles"; do
  [[ -d "$dir" ]] || { printf 'Нет слоя: %s\n' "$dir" >&2; exit 1; }
done
run=$(mktemp -d "$work/volga-lazy.XXXXXX")
root="$run/http"
mkdir "$root" "$run/index"
cp "$source/current.json" "$root/"
printf 'Прогон Волги: %s\n' "$run"
rank='01-ranked/01-ranked.gpkg'
# Use the same interlock as Garmin and the existing River Range manager.
# This stage releases the build lock before the long-lived HTTP server starts.
/usr/bin/python3 -u - "$repo" "$project" "$run" "$hydro" "$raw" "$py" <<'PY'
import json
from pathlib import Path
import sqlite3
import subprocess
import sys

repo, project, run, hydro, raw, python = map(Path, sys.argv[1:])
sys.path[:0] = [str(repo/"backend"), str(repo/"tools")]
from manager import Manager
from coarse_basin import prepare

with sqlite3.connect(raw.resolve().as_uri() + '?mode=ro', uri=True) as db:
    fields = {r[1] for r in db.execute("PRAGMA table_info(waterways)")}
    if not fields.intersection({"intermittent","other_tags"}):
        raise SystemExit("В исходнике нет поля intermittent/other_tags. Повторите извлечение из PBF.")

cfg = project/"backend-config.json"
if not cfg.is_file():
    cfg = run/"local-guard.json"
    cfg.write_text(json.dumps({"root": str(project), "python": str(python)}))
manager = Manager(cfg)
if manager.root != project:
    raise SystemExit("Конфигурация относится к другому рабочему каталогу.")
with manager.guard():
    print("[1/5] Объединяю водосбор Волги по HydroBASINS NEXT_DOWN", flush=True)
    prepare(hydro, raw, run/"basin", "Волга", 2080068680)
    opts = [str(python), "-u", str(repo/"water_print_pipeline.py"),
            str(run/"basin/raw-waterways.gpkg"), "--layer", "waterways",
            "--runtime-dir", str(project/"work/runtime"), "--offline", "--rank-only"]
    print("[2/5] Считаю ранги по всему водосбору без внутренних границ", flush=True)
    subprocess.run([*opts, "--output", str(run/"coarse")], check=True)
    print("[3/5] Независимо считаю ранги по суббассейнам L08", flush=True)
    subprocess.run([*opts, "--basins", str(hydro), "--output", str(run/"fine")], check=True)
    print("[4/5] Сверяю два прохода и контрольные стыки в HydroRIVERS", flush=True)
    subprocess.run([sys.executable, "-u", str(repo/"tools/compare_rank_passes.py"), str(run)], check=True)
    subprocess.run(["bash", str(repo/"deploy/review-volga-hydrorivers.sh"),
                    str(run/"coarse/01-ranked/01-ranked.gpkg")], check=True)
    print("[5/5] Готовлю z5 и индекс для речных тайлов по запросу", flush=True)
    cache = project/"work/map-http/map-cache"
    if (cache/"maplibre-gl-5.24.1.tgz").is_file():
        (run/"map-cache").symlink_to(cache, target_is_directory=True)
    subprocess.run([sys.executable, "-u", str(repo/"web/build.py"),
                    str(run/"coarse/01-ranked/01-ranked.gpkg"), "--layer", "osm_segments",
                    "--root", str(run/"http"), "--clip-basin", str(run/"basin/catchment.gpkg"),
                    "--release", "volga-gradual", "--progressive-ranks", "--maxzoom", "12",
                    "--no-activate", "--lazy-store", str(run/"index")], check=True)
PY
cp "$root/river-tiles/volga-gradual/manifest.json" "$root/current.json"
for path in qa-context.json "$ctx" relief-tiles.json relief-tiles; do
  ln -s "$source/$path" "$root/$path"
done
bind="${RR_PREVIEW_BIND:-192.168.1.81}"
echo "Ранги: $run/coarse/$rank"
echo "Сверка масштабов: $run/compare.geojson"
printf 'Волга: http://%s:18771/?release=volga-gradual&basins=sub#10/56.328/43.986\n' "$bind"
exec /usr/bin/python3 -u "$repo/web/lazy_tiles.py" --root "$root" --store "$run/index" --bind "$bind" --port 18771
