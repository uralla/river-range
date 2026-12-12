#!/usr/bin/env bash
# First installation on Debian. Never choose a production vhost automatically.
set -euo pipefail
umask 077
cd "$(dirname "$0")"
die() { echo "$*" >&2; exit 1; }
absent() {
  for f in "$@"; do
    [[ ! -e $f && ! -L $f ]] || die "Уже существует $f. Проверьте прежнюю установку."
  done
}
[[ $EUID == 0 ]] || die "Запустите через sudo"
tmp=$(mktemp -d)
trap 'rm -rf -- "$tmp"' EXIT
case ${1:-} in
ssh)
  account=river-range-tunnel
  home=/var/lib/$account
  conf=/etc/ssh/sshd_config
  rule=/etc/ssh/river-range-tunnel.conf
  backup=/etc/ssh/sshd_config.before-river-range
  sshd -t
  systemctl is-active --quiet ssh || die "Проверьте службу ssh"
  getent passwd "$account" >/dev/null && die "Учётная запись уже есть. Проверьте её настройки."
  absent "$home" "$rule" "$backup"
  [[ -f $conf && ! -L $conf ]] || die "Нестандартный sshd_config"
  listeners=$(ss -H -ltn 'sport = :18084')
  [[ -z $listeners ]] || die "Порт 18084 занят"
  read -r -p "Публичный ключ Garmin из шага 1: " kind data comment </dev/tty
  [[ $kind =~ ^(ssh-ed25519|ssh-rsa|ecdsa-sha2-nistp(256|384|521))$ &&
     $data =~ ^[A-Za-z0-9+/]+=*$ ]] || die "Нужен публичный ключ"
  printf '%s %s\n' "$kind" "$data" > "$tmp/key.pub"
  ssh-keygen -lf "$tmp/key.pub"
  printf 'restrict,port-forwarding,permitlisten="127.0.0.1:18084" %s %s\n' "$kind" "$data" > "$tmp/authorized_keys"
  cp -p "$conf" "$tmp/candidate"
  printf '\nInclude %s\n' "$rule" >> "$tmp/candidate"
  install -m 644 river-range-tunnel.sshd.conf "$rule"
  trap 'rm -f -- "$rule"; rm -rf -- "$tmp"' EXIT
  sshd -t -f "$tmp/candidate"
  sshd -T > "$tmp/before"
  sshd -T -f "$tmp/candidate" > "$tmp/after"
  cmp "$tmp/before" "$tmp/after" || die "Изменились общие параметры SSH"
  sshd -T -f "$tmp/candidate" -C "user=$account,host=exje.ru,addr=127.0.0.1" > "$tmp/effective"
  for setting in 'authenticationmethods publickey' 'allowtcpforwarding remote' \
    'permitlisten 127.0.0.1:18084' 'gatewayports no' 'allowstreamlocalforwarding no' \
    'maxsessions 0' 'disableforwarding no'; do
    grep -Fxq "$setting" "$tmp/effective" || die "Конфликт SSH: $setting"
  done
  cmp "$conf" <(head -c "$(stat -c %s "$conf")" "$tmp/candidate")
  cp -p "$conf" "$backup"
  trap 'cp -p "$backup" "$conf"; rm -f -- "$rule"; rm -rf -- "$tmp"' EXIT
  cat "$tmp/candidate" > "$conf"
  sshd -t
  systemctl reload ssh
  trap 'rm -rf -- "$tmp"' EXIT
  useradd --system --create-home --home-dir "$home" --shell /usr/sbin/nologin "$account"
  install -d -m 700 -o "$account" "$home/.ssh"
  install -m 600 -o "$account" "$tmp/authorized_keys" "$home/.ssh/authorized_keys"
  echo "SSH готов. Запустите туннель на exje-bkp."
  ;;
web)
  nginx -t
  curl --noproxy '*' -fsS --max-time 8 http://127.0.0.1:18084/current.json |
    python3 -c 'import json,sys
if json.load(sys.stdin)["release"]!="volga-channels": sys.exit("Проверьте выпуск")'
  cache=/etc/nginx/conf.d/river-range-cache.conf
  pw=/etc/nginx/river-range.htpasswd
  loc=/etc/nginx/river-range.location.conf
  proxy=/etc/nginx/river-range.proxy.conf
  absent "$cache" "$pw" "$loc" "$proxy" /var/cache/nginx/river-range
  echo "Задайте отдельный пароль карты для uralla"
  hash=$(openssl passwd -6 </dev/tty)
  [[ $hash == '$6$'* ]] || die "Нет пароля"
  printf 'uralla:%s\n' "$hash" > "$tmp/password"
  install -d -o www-data -g www-data -m 750 /var/cache/nginx/river-range
  trap 'rm -f -- "$cache" "$pw" "$loc" "$proxy"; rm -rf -- "$tmp"' EXIT
  install -m 640 -g www-data "$tmp/password" "$pw"
  install -m 644 nginx-cache.conf "$cache"
  install -m 644 river-range.location.conf "$loc"
  install -m 644 river-range.proxy.conf "$proxy"
  nginx -t
  trap 'rm -rf -- "$tmp"' EXIT
  echo "Добавьте в HTTPS server сайта uralla.ru: include $loc;"
  grep -nE 'server_name .*uralla\.ru' /etc/nginx/sites-enabled/* || true
  ;;
*) die "Укажите ssh или web" ;;
esac
