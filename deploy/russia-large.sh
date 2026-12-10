#!/usr/bin/env bash
# Run from /mnt/nod/river-range, under one resource-limited systemd unit.
set -euo pipefail
if (( $# != 4 )); then
  echo 'Нужны: каталог прогона, исходный waterways.gpkg, первый ранговый файл, контрольный GeoJSON' >&2
  exit 1
fi
run=$1 raw=$2 fine=$3 sample=$4
for f in "$raw" "$fine" "$sample"; do
  test -s "$f" || { echo "Не найден: $f" >&2; exit 1; }
done
hydro=()
for region in eu si as ar; do
  b="$PWD/work/data/static/hydrobasins-${region}-lev08-valid.gpkg"
  test -s "$b" || { echo "Не найден: $b" >&2; exit 1; }
  hydro+=("$b")
done
py="$PWD/work/quality-venv/bin/python"
[[ -x "$py" ]] || py=/usr/bin/python3
echo '[1/3] Объединяю суббассейны по общему выходу'
/usr/bin/python3 -u git/tools/large_basins.py "$run/large-basins.gpkg" "${hydro[@]}"
echo '[2/3] Независимо ранжирую исходные водотоки крупных водосборов'
"$py" -u git/water_print_pipeline.py "$raw" --layer waterways --runtime-dir "$PWD/work/runtime" \
  --basins "$run/large-basins.gpkg" --offline --rank-only --output "$run/coarse"
echo '[3/3] Сверяю до десяти точек с первым проходом'
/usr/bin/python3 -u git/tools/russia_coarse_review.py --sample "$sample" \
  compare "$fine" "$run/coarse/01-ranked/01-ranked.gpkg" "$run/compare.geojson"
printf 'КРУПНЫЙ ПРОХОД И СВЕРКА ГОТОВЫ: %s\n' "$run/compare.geojson"
