#!/usr/bin/env bash
# Publish two separate map previews from the same existing ranked output.
set -euo pipefail
cd "$(dirname -- "$0")/.."
work=$(cd ../work && pwd)
root="$work/map-http/qa-russia-full-20261211"
ranked="${1:-$work/russia-streams.JtBRhK/coarse/01-ranked/01-ranked.gpkg}"
mask="${2:-$work/belaya-scales.sv4zW3/belaya/catchment.gpkg}"
for file in "$ranked" "$mask" "$root/current.json" "$root/qa-context.json" "$root/relief-tiles.json"; do
  test -s "$file" || { printf 'Не найден файл: %s\n' "$file" >&2; exit 1; }
done
tag=$(date -u +%Y%m%d-%H%M%S)
before="belaya-before-$tag"
after="belaya-gradual-$tag"
args=("$ranked" --layer osm_segments --root "$root" --clip-basin "$mask" --maxzoom 12 --no-activate)
echo 'Собираю Белую: исходные ранги'
/usr/bin/python3 -u web/build.py "${args[@]}" --release "$before"
echo 'Собираю Белую: постепенные ранги'
/usr/bin/python3 -u web/build.py "${args[@]}" --release "$after" --progressive-ranks
base="https://map.uralla.netcraze.link/qa-russia-full-20261211/"
printf '\nБыло: %s?release=%s&compare=%s,%s&basins=sub#12/54.417644/58.3837253\n' "$base" "$before" "$before" "$after"
printf 'Стало: %s?release=%s&compare=%s,%s&basins=sub#12/54.417644/58.3837253\n' "$base" "$after" "$before" "$after"
