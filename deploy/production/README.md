# Закрытое сравнение Волги на uralla.ru

После первого запуска см. [переход на work/current и метрики Nginx](../workspace.md).
Берём готовые volga-base и volga-channels из volga-fork.8rqb1d.
Пересчёт и запуск preview-volga-forks.sh не нужны. Сохраните исходный
каталог и цели ссылок на контекст и рельеф. WordPress остаётся без изменений.

## 1. exje-bkp, пользователь uralla

```bash
cd /mnt/nod/river-range/git &&
git pull --ff-only origin main &&
bash deploy/production/prepare-bkp.sh
```

Скрипт проверяет выпуск, ищет ключ в garmin-tunnel.service, устанавливает
два пользовательских юнита, при необходимости включает linger для uralla
и запускает только карту на 127.0.0.1:18776. Linger сохраняет пользовательские
службы после выхода и запускает их при загрузке. Существующие отличающиеся
юниты скрипт не заменяет. При конфликте сначала проверьте прежнюю установку.

Если путь не найден, укажите по запросу абсолютный путь к действующему
неадминистративному ключу Garmin без пароля. Можно задать RR_KEY и RR_HOSTS
перед bash для своего ключа и файла known_hosts. Нужна проверенная запись
exje.ru для порта 22. Последнюю строку с публичным ключом скопируйте
прямо в терминал шага 2. Приватный ключ остаётся на exje-bkp.

## 2. exje, отдельный пользователь туннеля

Сохраните вторую SSH-сессию и оставьте терминал с переменной rr для шага 4.
При уже настроенном туннеле проверьте его параметры до установки.

```bash
rr=$(mktemp -d) &&
git clone --depth 1 https://github.com/uralla/river-range.git "$rr" &&
sudo bash "$rr/deploy/production/prepare-exje.sh" ssh
```

По запросу вставьте публичный ключ. Скрипт проверяет порт, сравнивает
общие настройки sshd, проверяет Match User, сохраняет исходный файл
в /etc/ssh/sshd_config.before-river-range и добавляет Include в конец
sshd_config. После sshd -t и reload ssh создаёт river-range-tunnel
без интерактивных сеансов. При сбое создания пользователя проверьте уже
установленный Include перед повтором. Если действуют AllowUsers или
AllowGroups, проверьте доступ отдельно. Garmin и Restic не меняются.

## 3. exje-bkp, включение туннеля

```bash
systemctl --user enable --now river-range-tunnel.service
journalctl --user -u river-range-tunnel.service -n 10 --no-pager
```

## 4. exje, Nginx

```bash
df -h /var/cache
sudo bash "${rr:?вернитесь в терминал шага 2}/deploy/production/prepare-exje.sh" web
```

Скрипт проверяет current.json через 127.0.0.1:18084, просит отдельный
пароль для логина uralla и ставит файлы для Debian Nginx с www-data
и подключённым conf.d/*.conf в http. Выводит найденные server_name.
Если файлов несколько, проверьте sudo nginx -T локально. Выберите
HTTPS server, который обслуживает сам сайт после всех перенаправлений.
Сохраните копию файла вне подключаемых каталогов, откройте оригинал
через sudoedit и добавьте непосредственно в этот server одну строку.

```nginx
include /etc/nginx/river-range.location.conf;
```

Проверьте наследование add_header, если у сайта есть обязательные
заголовки безопасности. В прокси карты заданы собственные add_header.
Затем примените и проверьте, указав фактическое имя сайта.

```bash
sudo nginx -t && sudo systemctl reload nginx
url=https://uralla.ru/river-range/current.json
curl -sS -o /dev/null -w '%{http_code}\\n' "$url"
for i in 1 2; do
  curl -fsS -u uralla -D - -o /dev/null "$url" | grep -Ei '^(HTTP/|X-River-Cache:)'
done
```

Ожидаем 401 без пароля, затем 200 MISS и 200 HIT. Если сайт перенаправляет
на www, замените хост в проверке и ссылке. В браузере откройте
[сравнение Волги](https://uralla.ru/river-range/?release=volga-channels&compare=volga-base,volga-channels&basins=sub#11.5/53.061/49.713).
Переключите версии и проверьте суббассейны. Журнал на exje
находится в /var/log/nginx/river-range-cache.log.

## Кэш и смена выпуска

Nginx сохраняет успешные ответы с разрешённых путей. Тайлы рек, контекста
и рельефа и версионные манифесты свежие 30 дней, интерфейс и current.json
60 секунд. Целевой объём 10 ГиБ. При сбое туннеля могут отдаваться
сохранённые ответы, новые тайлы потребуют связи. Параметры запроса,
пароль и cookies до сервера карты не доходят. Доступ проверяется и при HIT.

Если меняются данные под тем же названием, смените префикс proxy_cache_key
в /etc/nginx/river-range.proxy.conf на уникальный для нового каталога.
Обновите RR_RUN в ~/.config/river-range/map.env на exje-bkp, перезапустите
river-range-map.service и проверьте выпуск через туннель до reload Nginx.
Не удаляйте каталог работающего выпуска.

## Откат

Уберите строку include из HTTPS-хоста, выполните sudo nginx -t &&
sudo systemctl reload nginx. На exje-bkp выполните
`systemctl --user disable --now river-range-tunnel.service river-range-map.service`.
Для полного отключения доступа на exje сначала уберите отдельный
authorized_keys из /var/lib/river-range-tunnel/.ssh, затем только
добавленную строку Include из sshd_config. Выполните
`sudo sshd -t && sudo systemctl reload ssh`. Не восстанавливайте старую
копию поверх более поздних правок. Сохраните данные и настройки других служб.

## Доступ к готовой карте

На exje от root команда `python3 tasks-exje.py --access public` отключает Basic Auth
только у маршрутов River Range, включая скачивание опубликованных GPKG.
`python3 tasks-exje.py --access private` возвращает запрос пароля. Файл паролей
сохраняется, tasks.json доступен в обоих режимах. Без ключа режим сохраняется.
Скрипт проверяет локальный HTTPS после reload и восстанавливает конфигурацию при ошибке.
