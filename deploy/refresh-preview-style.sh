#!/usr/bin/env bash
# Refresh orientation layers without restarting the preview or recalculating rivers.
set -euo pipefail
cd "$(dirname -- "$0")/.."
work=$(cd ../work && pwd)
qa="$work/map-http/qa-russia-full-20261211"
previews=()
shopt -s nullglob
for run in "$work/current" "$work"/volga-lazy.* "$work"/belaya-lazy.* "$work"/volga-fork.* "$work"/chapaevka-fork.*; do
  [[ -f "$run/http/current.json" && -f "$run/http/assets/maplibre-gl.js" ]] || continue
  if /usr/bin/python3 - "$run/http/current.json" <<'PY'
import json
import sys
with open(sys.argv[1]) as f:
    raise SystemExit(0 if json.load(f).get("basin_clip") else 1)
PY
  then
    previews+=(--also-root "$run/http")
  fi
done
exec /usr/bin/python3 -u web/publish_qa_context.py \
  --root "$qa" \
  --macro "$work/processing/russia/large-basins.gpkg" \
  --sub "$work"/data/static/hydrobasins-{eu,si,as,ar}-lev08-valid.gpkg \
  --places-cache "$work/places-cache" "${previews[@]}"
