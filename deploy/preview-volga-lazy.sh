#!/usr/bin/env bash
# A separate pilot; no changes to the national or Belaya preview.
set -euo pipefail
repo=$(cd -- "$(dirname -- "$0")/.." && pwd)
cd "$repo"
project=$(cd .. && pwd)
work="$project/work"
resume=
if [[ "${1:-}" == --resume ]]; then
  [[ $# == 2 ]] || { echo 'Нужен существующий каталог после --resume' >&2; exit 2; }
  resume=$(realpath -e -- "$2")
  [[ "$resume" == "$work"/volga-lazy.* && "${resume%/*}" == "$work" && -d "$resume" ]] ||
    { echo 'Ожидается существующий каталог work/volga-lazy.*' >&2; exit 2; }
fi
raw="${1:-$work/data/osm/waterways.gpkg}"
hydro="$work/data/static/hydrobasins-eu-lev08-valid.gpkg"
source="$work/map-http/qa-russia-full-20261211"
py="$work/quality-venv/bin/python"
[[ -x "$py" ]] || py=/usr/bin/python3
if [[ "$project" == /mnt/nod/* ]]; then
  mountpoint -q /mnt/nod || { echo 'NOD не смонтирован' >&2; exit 1; }
fi
inputs=()
if [[ -z "$resume" ]]; then inputs=("$raw" "$hydro"); fi
for file in "${inputs[@]}" "$source/current.json" "$source/qa-context.json" "$source/relief-tiles.json"; do
  [[ -s "$file" ]] || { printf 'Нет файла: %s\n' "$file" >&2; exit 1; }
done
ctx=$(/usr/bin/python3 -c 'import json,re,sys; v=json.load(open(sys.argv[1]))["release"]; assert re.fullmatch(r"ctx-[a-zA-Z0-9]+",v); print(v)' "$source/qa-context.json")
for dir in "$source/$ctx" "$source/relief-tiles"; do
  [[ -d "$dir" ]] || { printf 'Нет слоя: %s\n' "$dir" >&2; exit 1; }
done
run=${resume:-$(mktemp -d "${RR_STAGE:-$work}/volga-lazy.XXXXXX")}
root="$run/http"
mkdir -p "$root" "$run/index"
[[ -f "$root/current.json" ]] || cp "$source/current.json" "$root/"
printf 'Прогон Волги: %s\n' "$run"
rank='01-ranked/01-ranked.gpkg'
# Use the same interlock as Garmin and the existing River Range manager.
# This stage releases the build lock before the long-lived HTTP server starts.
/usr/bin/python3 -u - "$repo" "$project" "$run" "$hydro" "$raw" "$py" "${resume:+yes}" <<'PY'
import json
from pathlib import Path
import sqlite3
import subprocess
import sys

repo, project, run, hydro, raw, python = map(Path, sys.argv[1:7])
resume = bool(sys.argv[7])
sys.path[:0] = [str(repo/"backend"), str(repo/"tools")]
from manager import Manager
from coarse_basin import prepare

def check_rank(folder):
    summary = json.loads((folder/"rank-pass-summary.json").read_text())
    if summary.get("status") != "RANKED_REQUIRES_MAP_REVIEW":
        raise RuntimeError(f"Ранговый проход не подтверждён: {folder}")
    with sqlite3.connect((folder/"01-ranked/01-ranked.gpkg").resolve().as_uri() + '?mode=ro', uri=True) as db:
        if not db.execute("SELECT 1 FROM osm_segments LIMIT 1").fetchone():
            raise RuntimeError(f"Пустой ранговый проход: {folder}")

if not resume:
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
    if resume:
        for part in ("coarse", "fine"):
            check_rank(run/part)
        print("Оба готовых прохода сохранены. Продолжаю без расчёта рангов.", flush=True)
    else:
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
    if not (run/"compare.geojson").is_file():
        subprocess.run([sys.executable, "-u", str(repo/"tools/compare_rank_passes.py"), str(run)], check=True)
    subprocess.run(["bash", str(repo/"deploy/review-volga-hydrorivers.sh"),
                    str(run/"coarse/01-ranked/01-ranked.gpkg")], check=True)
    print("[5/5] Готовлю z5 и индекс для речных тайлов по запросу", flush=True)
    cache = project/"work/map-http/map-cache"
    if (cache/"maplibre-gl-5.24.1.tgz").is_file() and not (run/"map-cache").exists():
        (run/"map-cache").symlink_to(cache, target_is_directory=True)
    manifest = run/"http/river-tiles/volga-gradual/manifest.json"
    index = run/"index/volga-gradual.gpkg"
    if not (manifest.is_file() and index.is_file()):
        subprocess.run([sys.executable, "-u", str(repo/"web/build.py"),
                        str(run/"coarse/01-ranked/01-ranked.gpkg"), "--layer", "osm_segments",
                        "--root", str(run/"http"), "--clip-basin", str(run/"basin/catchment.gpkg"),
                        "--release", "volga-gradual", "--progressive-ranks", "--maxzoom", "12",
                        "--no-activate", "--lazy-store", str(run/"index")], check=True)
PY
cp "$root/river-tiles/volga-gradual/manifest.json" "$root/current.json"
for path in qa-context.json "$ctx" relief-tiles.json relief-tiles; do
  [[ -e "$root/$path" ]] || ln -s "$source/$path" "$root/$path"
done
[[ ${RR_BUILD_ONLY:-0} == 1 ]] && exit 0
bind="${RR_PREVIEW_BIND:-192.168.1.81}"
echo "Ранги: $run/coarse/$rank"
echo "Сверка масштабов: $run/compare.geojson"
printf 'Волга: http://%s:18771/?release=volga-gradual&basins=sub#10/56.328/43.986\n' "$bind"
exec /usr/bin/python3 -u "$repo/web/lazy_tiles.py" --root "$root" --store "$run/index" --bind "$bind" --port 18771
