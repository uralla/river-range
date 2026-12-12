#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
[[ $EUID == 0 ]]
cfg=/etc/nginx/conf.d/river-range-cache.conf
nginx -t
curl --noproxy '*' -fsS --max-time 5 http://127.0.0.1:18084/current.json >/dev/null
if ! grep -Fq 'bytes=$body_bytes_sent' "$cfg"; then
  backup=$(mktemp /root/river-cache.XXXXXX)
  cp -p "$cfg" "$backup"
  echo "Копия $backup"
  sed -i 's/seconds=\$request_time/seconds=$request_time bytes=$body_bytes_sent/' "$cfg"
  if ! grep -Fq 'bytes=$body_bytes_sent' "$cfg" || ! nginx -t || ! systemctl reload nginx; then
    cp -p "$backup" "$cfg"
    exit 1
  fi
fi
install -D -m 644 ../../web/tile_stats.py /usr/local/lib/river-range/tile_stats.py
install -D -m 644 edge_stats.py /usr/local/lib/river-range/edge_stats.py
install -m 644 river-range-stats.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable river-range-stats.service
systemctl restart river-range-stats.service
