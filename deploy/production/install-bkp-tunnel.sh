#!/usr/bin/env bash
# Install only the new user unit; does not create keys or start any service.
set -euo pipefail
umask 077
if (( $# < 1 || $# > 2 )); then
  printf 'Usage: %s /home/uralla/.ssh/EXISTING_KEY [/home/uralla/.ssh/known_hosts]\n' "$0" >&2
  exit 2
fi
[[ $(id -un) == uralla && $HOME == /home/uralla ]] || {
  echo 'Запустите локально от uralla, не через sudo.' >&2; exit 1;
}
key=$1
hosts=${2:-/home/uralla/.ssh/known_hosts}
[[ $key =~ ^/home/uralla/\.ssh/[A-Za-z0-9][A-Za-z0-9_.-]*$ && $key != *.pub && -f $key && -r $key && ! -L $key ]] || {
  echo 'Нужен существующий приватный ключ туннеля в /home/uralla/.ssh, не ссылка и не .pub.' >&2; exit 1;
}
[[ $hosts =~ ^/home/uralla/\.ssh/known_hosts([._-][A-Za-z0-9_.-]+)?$ && -f $hosts && -r $hosts && ! -L $hosts ]] || {
  echo 'Нужен существующий доверенный файл known_hosts.' >&2; exit 1;
}
ssh-keygen -F exje.ru -f "$hosts" >/dev/null || {
  echo 'В выбранном known_hosts нет доверенной записи для exje.ru.' >&2; exit 1;
}
ssh-keygen -y -P '' -f "$key" >/dev/null || {
  echo 'Ключ не читается без запроса пароля. Проверьте конфигурацию штатного Garmin; ключ не изменён.' >&2; exit 1;
}
dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
dest="$HOME/.config/systemd/user/river-range-tunnel.service"
[[ -d $(dirname -- "$dest") ]] || install -d "$(dirname -- "$dest")"
tmp=$(mktemp "$(dirname -- "$dest")/.rr-unit.XXXXXX")
trap 'rm -f -- "$tmp"' EXIT
sed -e "s|@RR_IDENTITY@|$key|g" -e "s|@RR_KNOWN_HOSTS@|$hosts|g" "$dir/river-range-tunnel.service.in" >"$tmp"
chmod 644 "$tmp"
if [[ -e $dest || -L $dest ]]; then
  [[ ! -L $dest ]] && cmp -s -- "$tmp" "$dest" || {
    echo 'Установленный юнит отличается. Файл не перезаписан.' >&2; exit 1;
  }
else
  ln -- "$tmp" "$dest"
fi
systemctl --user daemon-reload
printf 'Подготовлен %s. Ничего не запущено.\n' "$dest"
