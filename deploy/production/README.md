# Публикация River Range через exje

Текущая схема Garmin и Restic не меняется. Никаких удалённых дисков.
Отдельный маршрут: браузер → HTTPS Nginx в существующем виртуальном хосте
Uralla → локальный кэш → 127.0.0.1:18084 → обратный SSH → HTTP-превью
на exje-bkp (192.168.1.81:18769). На exje порт 18084 не открывается наружу.
URI для карты: /river-range/. Новый DNS и TLS-сертификат не нужны.

## Кэш

- Первый успешный GET/HEAD сохраняется сразу. Версионные тайлы рек и
  рельефа свежие 30 дней; HTML, JS, CSS и указатели актуального выпуска
  перепроверяются через 60 секунд. Код 404 и ошибки не кэшируются.
- Просроченный объект отдаётся при недоступности origin, если он ещё на
  диске. Обрыв туннеля не очищает кэш. Никогда не загруженный объект
  не появится сам. После восстановления связи Nginx обновит запрошенное.
- Кэш отдельный: /var/cache/nginx/river-range, max_size=10g. Это целевой
  объём, а не мгновенная файловая квота: кэш-менеджер удаляет наименее
  востребованные объекты порциями. inactive=3650d не даёт месяцу свежести
  превратиться в удаление; старые объекты всё равно могут уйти при
  вытеснении по объёму. Очистка при отказе не настроена.
- Разрешены только файлы публичной карты. Исходные GPKG, рабочие файлы,
  каталоги QA, скачивание GPKG и списки каталогов через этот маршрут
  недоступны. Имена версионных каталогов не переиспользовать.
- Параметры запроса не уходят к origin и не размножают кэш. Координаты
  карты и выбор выпуска в URL по-прежнему обрабатывает браузер.
- Nginx пишет HIT/MISS/STALE и состояние origin в отдельный журнал
  /var/log/nginx/river-range-cache.log. Карта не обращается к WordPress.
  При нестандартной настройке ротации добавьте этот лог в уже принятую
  конфигурацию logrotate для журналов Nginx.

## 1. exje-bkp: подготовить ключ

Запускайте от uralla. Приватный ключ не передавайте на exje или в чат.

```bash
cd /mnt/nod/river-range/git &&
git pull --ff-only origin main &&
curl --noproxy '*' -fsS --max-time 5 http://192.168.1.81:18769/current.json &&
install -d -m 700 ~/.ssh &&
{ test -s ~/.ssh/id_ed25519_river_range.pub ||
  ssh-keygen -q -t ed25519 -N '' -C river-range-exje-bkp -f ~/.ssh/id_ed25519_river_range; } &&
cat ~/.ssh/id_ed25519_river_range.pub
```

## 2. exje: разрешить только этот туннель

Работайте с открытой второй SSH-сессией. Проверьте, что порт 18084 свободен,
конфиг Nginx и SSH валидны, а каталог кэша находится на разделе с запасом
диска. Клонируйте этот репозиторий во временный каталог на exje (подставьте
существующий способ GitHub-доступа, если HTTPS требует аутентификации):

```bash
sudo ss -ltn '( sport = :18084 )'
sudo nginx -t
sudo sshd -t
df -h /var/cache
rr=$(mktemp -d)
git clone --depth 1 https://github.com/uralla/river-range.git "$rr"
```

В следующем блоке вставьте один публичный ключ из шага 1, когда появится
запрос ввода. Если пользователь или конфиг уже существуют, остановитесь:
этот блок не предназначен для перезаписи учётной записи.

```bash
(
  set -e
  d="$rr/deploy/production"
  test -s "$d/river-range-tunnel.sshd.conf"
  test -z "$(getent passwd river-range-tunnel)"
  sudo test ! -e /etc/ssh/sshd_config.d/60-river-range-tunnel.conf
  sudo ss -H -ltn '( sport = :18084 )' | grep -q . && {
    echo 'Порт 18084 уже занят'; exit 1;
  }
  printf 'Вставь публичный ключ с exje-bkp и нажми Enter: '
  IFS= read -r rr_pub
  printf '%s\n' "$rr_pub" | grep -Eq '^ssh-ed25519 [A-Za-z0-9+/=]+( .*)?$'
  printf '%s\n' "$rr_pub" | ssh-keygen -lf /dev/stdin
  sudo useradd --system --create-home --home-dir /var/lib/river-range-tunnel \
    --shell /usr/sbin/nologin river-range-tunnel
  sudo install -d -m 700 -o river-range-tunnel -g "$(id -gn river-range-tunnel)" \
    /var/lib/river-range-tunnel/.ssh
  printf 'restrict,port-forwarding,permitlisten="127.0.0.1:18084" %s\n' "$rr_pub" |
    sudo tee /var/lib/river-range-tunnel/.ssh/authorized_keys >/dev/null
  sudo chown "river-range-tunnel:$(id -gn river-range-tunnel)" \
    /var/lib/river-range-tunnel/.ssh/authorized_keys
  sudo chmod 600 /var/lib/river-range-tunnel/.ssh/authorized_keys
  sudo install -m 644 "$d/river-range-tunnel.sshd.conf" \
    /etc/ssh/sshd_config.d/60-river-range-tunnel.conf
  sudo sshd -t
  effective=$(sudo sshd -T -C user=river-range-tunnel,host=exje.ru,addr=127.0.0.1)
  for line in 'allowtcpforwarding remote' 'permitlisten 127.0.0.1:18084' \
    'maxsessions 0' 'gatewayports no' 'authenticationmethods publickey'; do
    printf '%s\n' "$effective" | grep -Fx "$line"
  done
  sudo systemctl reload ssh
  sudo ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub
)
```

Если проверка SSH остановилась, не перезагружайте sshd; уберите только
новый конфиг из sshd_config.d, затем снова проверьте sshd -t. Если на
сервере действует AllowUsers/AllowGroups или нестандартный путь к
authorized_keys, сначала согласуйте изменение локальных ограничений.

## 3. exje-bkp: проверить ключ сервера, включить туннель

Получите кандидат ключа exje и сравните его отпечаток с тем, что показала
команда в существующей доверенной сессии на exje. Если отпечаток отличается
или вывод пуст, не устанавливайте его. Не заменяйте существующий файл
known_hosts_river_range без выяснения причины.

```bash
rr_hostkey=$(mktemp) &&
ssh-keyscan -T 5 -t ed25519 exje.ru > "$rr_hostkey" &&
ssh-keygen -lf "$rr_hostkey"
```

После совпадения:

```bash
test -s "$rr_hostkey" &&
test ! -e ~/.ssh/known_hosts_river_range &&
install -m 600 "$rr_hostkey" ~/.ssh/known_hosts_river_range &&
rm -- "$rr_hostkey" &&
install -D -m 644 /mnt/nod/river-range/git/deploy/production/river-range-tunnel.service \
  ~/.config/systemd/user/river-range-tunnel.service &&
systemctl --user daemon-reload &&
systemctl --user enable --now river-range-tunnel.service
```

Если linger для uralla выключен и сервис должен переживать выход из сеанса,
включите его явно: sudo loginctl enable-linger uralla. Статус:
systemctl --user status river-range-tunnel.service.

## 4. exje: проверить origin и включить Nginx

В той же сессии, где задан rr, сначала убедитесь, что к origin есть доступ.
Уточните владельца рабочих процессов Nginx (на Debian обычно www-data).
Конфиг Nginx устанавливается отдельными файлами. Добавьте одну строку
include в **существующий канонический HTTPS server {} uralla.ru**, не в
глобальный http {}, не в текущие настройки Garmin. Перед редактурой
сохраните копию конкретного файла виртуального хоста вне sites-enabled.

```bash
curl -fsS --max-time 5 http://127.0.0.1:18084/current.json &&
sudo install -d -m 750 -o www-data -g www-data /var/cache/nginx/river-range &&
sudo install -m 644 "$rr/deploy/production/nginx-cache.conf" /etc/nginx/conf.d/river-range-cache.conf &&
sudo install -m 644 "$rr/deploy/production/river-range.proxy.conf" /etc/nginx/river-range.proxy.conf &&
sudo install -m 644 "$rr/deploy/production/river-range.location.conf" /etc/nginx/river-range.location.conf
```

Строка для виртуального хоста:

```nginx
include /etc/nginx/river-range.location.conf;
```

Применять только после успешной проверки:

```bash
sudo nginx -t && sudo systemctl reload nginx
```

Дважды открыть https://www.uralla.ru/river-range/current.json и
проверить sudo tail /var/log/nginx/river-range-cache.log: обычно MISS,
затем HIT (либо HIT, если файл уже доступен из кэша). Проверить также HTML,
map.js и существующий тайл из опубликованного выпуска. При согласованной
проверке обрыва остановите **только** river-range-tunnel на exje-bkp,
после 60 секунд проверьте прежний URL (STALE/UPDATING) и сразу запустите
туннель обратно. Кэш при этом не удалять. Не проводите тест обрыва во время
важного просмотра.

## Откат

Сначала убрать единственную строку include из HTTPS-хоста, затем отключить
только новый HTTP-конфиг river-range-cache.conf, выполнить nginx -t и reload.
Остановить и отключить только river-range-tunnel.service на exje-bkp.
При необходимости отключить только добавленный Match-конфиг sshd на exje
и проверить sshd -t перед reload. Папку кэша, Garmin, Restic, основную карту
и существующие SSH-учётные записи оставить без изменений.
