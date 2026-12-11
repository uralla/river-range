#!/usr/bin/env bash
# Separate LAN A/B pilot for real side channels, without touching the Volga preview.
set -euo pipefail
cd "$(dirname -- "$0")/.."
work=$(cd ../work && pwd)
source="${1:-$work/volga-lazy.7xgRYx}"
ranked="$source/coarse/01-ranked/01-ranked.gpkg"
base="$source/http"
for file in "$ranked" "$base/current.json" "$base/qa-context.json" "$base/relief-tiles.json"; do
  [[ -s "$file" ]] || { echo "Не найден: $file" >&2; exit 1; }
done
ctx=$(/usr/bin/python3 -c 'import json,re,sys; v=json.load(open(sys.argv[1]))["release"]; assert re.fullmatch(r"ctx-[a-zA-Z0-9]+",v); print(v)' "$base/qa-context.json")
[[ -d "$base/$ctx" && -d "$base/relief-tiles" ]]
run=$(mktemp -d "$work/chapaevka-fork.XXXXXX")
root="$run/http"
mkdir "$root" "$run/index"
cp "$base/current.json" "$root/"
echo "Опытный каталог: $run"
/usr/bin/python3 -u tools/pilot_chapaevka_fork.py "$ranked" "$run/data"
if [[ -f "$work/map-http/map-cache/maplibre-gl-5.24.1.tgz" ]]; then
  ln -s "$work/map-http/map-cache" "$run/map-cache"
fi
/usr/bin/python3 -u web/build.py "$run/data/candidate.gpkg" --layer osm_segments \
  --root "$root" --clip-basin "$run/data/window.gpkg" --progressive-ranks \
  --no-activate --lazy-store "$run/index" --release chapaevka-fork --maxzoom 12
cp "$root/river-tiles/chapaevka-fork/manifest.json" "$root/current.json"
for path in qa-context.json "$ctx" relief-tiles.json relief-tiles; do
  ln -s "$base/$path" "$root/$path"
done
bind="${RR_PREVIEW_BIND:-192.168.1.81}"
port="${RR_PREVIEW_PORT:-18772}"
[[ "$port" == 18772 || "$port" == 18773 ]] || { echo 'Порт опыта: 18772 или 18773' >&2; exit 1; }
printf 'Было: http://%s:18771/?release=volga-gradual&basins=sub#11.5/53.061/49.713\n' "$bind"
printf 'Стало: http://%s:%s/?release=chapaevka-fork&basins=sub#11.5/53.061/49.713\n' "$bind" "$port"
echo "Сравнение: $run/data/comparison.json"
exec /usr/bin/python3 -u web/lazy_tiles.py --root "$root" --store "$run/index" --bind "$bind" --port "$port"
