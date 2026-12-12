#!/usr/bin/env bash
# Existing Volga service only. No data retirement or tunnel changes.
set -euo pipefail
cd "$(dirname "$0")/.."
[[ $PWD == /mnt/nod/river-range/git && $(id -un) == uralla ]]
mountpoint -q /mnt/nod
command -v ionice >/dev/null
command -v nice >/dev/null
/usr/bin/python3 -m py_compile web/{warm,lazy_tiles,tile_stats}.py backend/{operations,monitor}.py
/usr/bin/python3 tools/workspace.py verify
bash deploy/install-rr.sh
# Resume from the existing cache with the current progress reporting code.
if systemctl --user is-active --quiet river-range-warm.service; then
    systemctl --user stop river-range-warm.service
fi
systemctl --user restart river-range-map.service
for i in {1..20}; do
    if /usr/bin/python3 - <<'PY'
import json,time,sys
from pathlib import Path
try:
    info=json.loads(Path("../work/current/index/monitor.json").read_text())
    sys.exit(0 if "http_refused" in info and time.time()-info["timestamp"]<4 and info["port"]==18776 else 1)
except (ValueError,KeyError,OSError):
    sys.exit(1)
PY
    then
        /usr/bin/python3 tools/workspace.py verify
        if ! systemctl --user is-active --quiet river-range-warm.service; then
            bash deploy/warm-volga.sh
        fi
        exit 0
    fi
    sleep 1
done
journalctl --user -u river-range-map.service -n 12 --no-pager
exit 1
