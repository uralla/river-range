#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname -- "$0")/.."
work=$(cd ../work && pwd)
source="$work/map-http/qa-russia-full-20261211"
ranked="${1:-$work/russia-streams.JtBRhK/coarse/01-ranked/01-ranked.gpkg}"
mask="${2:-$work/belaya-scales.sv4zW3/belaya/catchment.gpkg}"
bind="${RR_PREVIEW_BIND:-192.168.1.81}"
ctx=$(/usr/bin/python3 -c 'import json,re,sys; v=json.load(open(sys.argv[1]))["release"]; assert re.fullmatch(r"ctx-[a-zA-Z0-9]+",v); print(v)' "$source/qa-context.json")
for file in "$ranked" "$mask" "$source/current.json" "$source/relief-tiles.json"; do
  test -s "$file" || { echo "Не найден файл: $file" >&2; exit 1; }
done
for dir in "$source/$ctx" "$source/relief-tiles"; do
  test -d "$dir" || { echo "Не найден каталог: $dir" >&2; exit 1; }
done
run=$(mktemp -d "$work/belaya-lazy.XXXXXX")
root="$run/http"
mkdir "$root" "$run/index"
cp "$source/current.json" "$root/"
echo "Предпросмотр: $run"
args=("$ranked" --layer osm_segments --root "$root" --clip-basin "$mask" --maxzoom 12 --no-activate --lazy-store "$run/index")
if [[ -f "$work/map-http/map-cache/maplibre-gl-5.24.1.tgz" ]]; then
  ln -s "$work/map-http/map-cache" "$run/map-cache"
fi
echo 'Подготавливаю индексы и z5; подробные тайлы сейчас не строятся'
/usr/bin/python3 -u web/build.py "${args[@]}" --release belaya-before
/usr/bin/python3 -u web/build.py "${args[@]}" --release belaya-gradual --progressive-ranks
cp "$root/river-tiles/belaya-gradual/manifest.json" "$root/current.json"
for path in qa-context.json "$ctx" relief-tiles.json relief-tiles; do
  ln -s "$source/$path" "$root/$path"
done
printf '\nБыло: http://%s:18770/?release=belaya-before&compare=belaya-before,belaya-gradual&basins=sub#12/54.417644/58.3837253\n' "$bind"
printf 'Стало: http://%s:18770/?release=belaya-gradual&compare=belaya-before,belaya-gradual&basins=sub#12/54.417644/58.3837253\n\n' "$bind"
if [[ "${RR_PREVIEW_PREPARE_ONLY:-0}" == 1 ]]; then
  printf 'Для запуска через демон: ./rrctl server start --preview %q\n' "$run"
  exit 0
fi
exec /usr/bin/python3 -u web/lazy_tiles.py --root "$root" --store "$run/index" --bind "$bind" --port 18770
