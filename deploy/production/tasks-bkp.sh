#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/../.."
[[ $PWD == /mnt/nod/river-range/git ]]
mountpoint -q /mnt/nod
envfile="$HOME/.config/river-range/map.env"
read -r entry < "$envfile"
[[ $entry == RR_RUN=/mnt/nod/river-range/work/* ]]
root=$(realpath -e "${entry#RR_RUN=}/http")
[[ $root == /mnt/nod/river-range/work/*/http ]]
/usr/bin/python3 -c 'from backend import task_status'
/usr/bin/python3 web/publish_viewer.py --root "$root"
systemctl --user restart river-range-map.service
for i in {1..30}; do
    if curl --noproxy '*' -fs --max-time 2 http://127.0.0.1:18776/tasks.json |
        /usr/bin/python3 -c 'import json,sys
raw=sys.stdin.read()
if not raw: sys.exit(1)
s=json.loads(raw)
if s.get("schema")!=1: sys.exit(1)
print("Активных задач",s["active_count"],"· нет данных",s["unavailable"])'
    then exit 0; fi
    sleep 1
done
journalctl --user -u river-range-map.service -n 10 --no-pager
exit 1
