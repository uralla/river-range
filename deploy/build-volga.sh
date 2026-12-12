#!/usr/bin/env bash
# Build a review candidate only. Never publish or replace the live release.
set -euo pipefail
cd "$(dirname "$0")/.."
work=$(cd ../work && pwd)
[[ "$work" != /mnt/nod/* ]] || mountpoint -q /mnt/nod
[[ ${1:-} == channels || ${1:-} == full ]] || exit 2
mkdir -p "$work/processing" "$work/releases"
exec 8>"$work/processing/volga.lock"
flock -n 8 || { echo "Уже запущен расчёт Волги"; exit 1; }
RR_STAGE=$(mktemp -d "$work/processing/.build-volga.XXXXXXXX")
export RR_STAGE RR_BUILD_ONLY=1
echo "Временные файлы до проверки: $RR_STAGE"
src="$work/processing/volga"
if [[ $1 == full ]]; then
    bash deploy/preview-volga-lazy.sh "$work/data/osm/waterways.gpkg"
    sources=("$RR_STAGE"/volga-lazy.*)
    src=${sources[0]}
fi
bash deploy/preview-volga-forks.sh --channels "$src"
runs=("$RR_STAGE"/volga-fork.*)
result=${runs[0]}
for release in volga-base volga-channels; do
    test -s "$result/index/$release.gpkg"
    test -s "$result/http/river-tiles/$release/manifest.json"
done
test -s "$result/http/qa-context.json"
test -s "$result/http/relief-tiles.json"
/usr/bin/python3 -u web/warm.py --candidate "$result"
if [[ $1 == full ]]; then
    mkdir "$result/source"
    mv "$src"/{basin,coarse,fine,compare.geojson} "$result/source/"
    ln -s ../http "$result/source/http"
fi
dest="$work/releases/volga-$(date -u +%Y%m%d-%H%M%S)-${RR_STAGE##*.}"
[[ ! -e "$dest" ]]
mv -T "$result" "$dest"
[[ $RR_STAGE == "$work/processing/.build-volga."* ]]
rm -rf --one-file-system -- "$RR_STAGE"
echo "Кандидат готов для проверки: $dest. Действующий выпуск сохранён."
