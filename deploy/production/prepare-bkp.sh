#!/usr/bin/env bash
# Run as uralla. Never print private key material.
set -euo pipefail
umask 077
cd "$(dirname "$0")"
[[ $(id -un) == uralla && $HOME == /home/uralla ]]
[[ $(realpath ../..) == /mnt/nod/river-range/git ]]
mountpoint -q /mnt/nod
run=${1:-current}
if [[ $# == 0 && ! -e /mnt/nod/river-range/work/current ]]; then
  run=volga-fork.8rqb1d
fi
[[ $run == current || $run =~ ^volga-fork\.[A-Za-z0-9]+$ ]]
path=/mnt/nod/river-range/work/$run
for f in http/{current.json,qa-context.json,relief-tiles.json,index.html,map.js,assets/maplibre-gl.js} \
  index/{volga-base,volga-channels}.gpkg http/river-tiles/{volga-base,volga-channels}/manifest.json; do
  [[ -s $path/$f ]] || { echo "Не найдено $path/$f" >&2; exit 1; }
done
/usr/bin/python3 - "$path" <<'PY'
import json,re,sys
from pathlib import Path
http=Path(sys.argv[1])/"http"
ctx=json.loads((http/"qa-context.json").read_text())["release"]
if not re.fullmatch("ctx-[a-z0-9]{8}",ctx) or not (http/ctx).is_dir():
    sys.exit("Нет тайлов контекста")
if json.loads((http/"current.json").read_text())["release"]!="volga-channels":
    sys.exit("Нужен выпуск volga-channels")
PY
if systemctl is-active --quiet river-range-tunnel.service; then
  echo "Уже работает системный туннель. Проверьте конфигурацию перед установкой." >&2
  exit 1
fi
key=${RR_KEY:-}
if [[ -z $key ]]; then
  key=$({ systemctl --user show garmin-tunnel.service -p ExecStart --value 2>/dev/null || :
          systemctl show garmin-tunnel.service -p ExecStart --value 2>/dev/null || :; } |
    python3 -c 'import re,sys
keys=set(re.findall(r"(?:-i\s*|IdentityFile=)(/home/uralla/\.ssh/[\w.-]+)", sys.stdin.read()))
print(next(iter(keys)) if len(keys)==1 else "")')
fi
if [[ -z $key ]]; then
  read -r -p "Путь к действующему ключу Garmin на exje-bkp: " key </dev/tty
fi
bash install-bkp-tunnel.sh "$key" "${RR_HOSTS:-$HOME/.ssh/known_hosts}"
install -d -m 700 "$HOME/.config/river-range"
unit="$HOME/.config/systemd/user/river-range-map.service"
if [[ -e $unit ]]; then
  cmp -s river-range-map.service "$unit" || { echo "Существующий юнит карты отличается"; exit 1; }
else
  install -m 644 river-range-map.service "$unit"
fi
envfile="$HOME/.config/river-range/map.env"
if [[ -e $envfile && $(cat "$envfile") != "RR_RUN=$path" ]]; then
  echo "Уже выбран другой выпуск. Проверьте $envfile"; exit 1
fi
printf 'RR_RUN=%s\n' "$path" > "$envfile"
if [[ $(loginctl show-user uralla -p Linger --value) != yes ]]; then
  sudo loginctl enable-linger uralla
fi
systemctl --user daemon-reload
systemctl --user enable --now river-range-map.service
curl --noproxy '*' -fsS --retry 5 --retry-connrefused --retry-delay 1 --max-time 5 \
  http://127.0.0.1:18776/current.json | python3 -c 'import json,sys
if json.load(sys.stdin)["release"]!="volga-channels": sys.exit("Неверный выпуск")
print("Карта на exje-bkp готова")'
echo "Публичный ключ для exje"
ssh-keygen -y -P '' -f "$key" | cut -d' ' -f1,2
