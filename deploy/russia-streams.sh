#!/usr/bin/env bash
# Run from /mnt/nod/river-range. Creates a new candidate; never switches the map.
set -euo pipefail
# A historical third argument is ignored; the new fine pass has new FIDs.
if (( $# < 2 || $# > 3 )); then
  printf 'Usage: %s NEW_RUN_DIR WATERWAYS_GPKG\n' "$0" >&2
  exit 2
fi
run=$1 raw=$2
repo=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
test -d "$run"
test -s "$raw"
# Refuse to produce a map that would silently lose the seasonal tag.
/usr/bin/python3 - "$raw" <<'PY'
from pathlib import Path
import sqlite3, sys
with sqlite3.connect(Path(sys.argv[1]).resolve().as_uri()+'?mode=ro', uri=True) as db:
    fields = {r[1] for r in db.execute("PRAGMA table_info(waterways)")}
    if not fields.intersection({"intermittent","other_tags"}):
        raise SystemExit("В исходнике нет поля intermittent/other_tags. Повторите извлечение из PBF.")
PY
hydro=()
fine_args=()
for region in eu si as ar; do
  b="$PWD/work/data/static/hydrobasins-${region}-lev08-valid.gpkg"
  test -s "$b" || { echo "Не найден: $b" >&2; exit 1; }
  hydro+=("$b")
  fine_args+=(--basins "$b")
done
py="$PWD/work/quality-venv/bin/python"
[[ -x "$py" ]] || py=/usr/bin/python3
opts=(--layer waterways --runtime-dir "$PWD/work/runtime" --offline --rank-only)
echo '[1/4] Считаю ранги рек в суббассейнах, ручьи остаются вне графа'
"$py" -u "$repo/water_print_pipeline.py" "$raw" "${opts[@]}" "${fine_args[@]}" --output "$run/fine"
echo '[2/4] Объединяю суббассейны по общему выходу'
if [[ ! -s "$run/large-basins.gpkg" ]]; then
  /usr/bin/python3 -u "$repo/tools/large_basins.py" "$run/large-basins.gpkg" "${hydro[@]}"
fi
echo '[3/4] Независимо считаю ранги рек в крупных водосборах'
"$py" -u "$repo/water_print_pipeline.py" "$raw" "${opts[@]}" --basins "$run/large-basins.gpkg" --output "$run/coarse"
echo '[4/4] Сверяю до десяти контрольных точек нового прохода'
if [[ ! -e "$run/compare.geojson" ]]; then
  /usr/bin/python3 -u "$repo/tools/compare_rank_passes.py" "$run"
fi
printf 'ОБА ПРОХОДА ГОТОВЫ: %s\nСверка: %s\n' "$run/coarse/01-ranked/01-ranked.gpkg" "$run/compare.geojson"
