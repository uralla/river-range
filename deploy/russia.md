# Первый фоновый прогон по России на exje-bkp

Тяжёлую подготовку данных отделяем от оформления карты. Первый запуск извлекает
из уже скачанного Garmin-дампа все водотоки в отдельный GeoPackage на NOD.
Дамп читается без изменений; прежние выпуски, HTTP-каталог и сервис карты
не затронуты. На стороне Garmin не нужно скачивать или копировать PBF заново.

На **exje-bkp** от пользователя **uralla**:

```bash
(
  set -euo pipefail
  test "$(hostname -s)" = exje-bkp
  test "$(id -un)" = uralla
  mountpoint -q /mnt/nod
  cd /mnt/nod/river-range
  src=/mnt/nod/garmin_dev/input/russia-latest.osm.pbf
  test -s "$src" || { echo "Не найден дамп: $src" >&2; exit 1; }
  command -v osmium >/dev/null
  command -v ogr2ogr >/dev/null
  osmium fileinfo "$src" >/dev/null
  mkdir -p work
  free=$(df -B1 --output=avail work | awk 'NR==2 {print $1}')
  size=$(stat -Lc %s "$src")
  [[ "$free" =~ ^[0-9]+$ ]]
  if (( free < 3*size + 20*1024*1024*1024 )); then
    echo 'Не хватило запаса места для первого прогона. Ничего не запущено.' >&2
    df -h work
    exit 1
  fi
  if systemctl is-active --quiet river-range-russia-extract.service; then
    echo 'Извлечение уже запущено.' >&2
    exit 1
  fi
  git -C git pull --ff-only origin main
  run=$(mktemp -d "$PWD/work/russia-extract.XXXXXX")
  git -C git rev-parse HEAD > "$run/revision.txt"
  sudo systemd-run --unit=river-range-russia-extract --service-type=exec --collect \
    --uid="$(id -u)" --gid="$(id -g)" --working-directory="$PWD" \
    -p Nice=15 -p IOSchedulingClass=idle -p CPUQuota=150% \
    -p MemoryHigh=60% -p MemoryMax=75% \
    /usr/bin/python3 -u "$PWD/git/extract_waterways.py" "$src" "$run/waterways.gpkg"
  printf '\nИтоговый файл: %s/waterways.gpkg\n' "$run"
  printf 'Журнал: sudo journalctl -fu river-range-russia-extract.service\n'
)
```

[Временный сервис systemd](https://www.freedesktop.org/software/systemd/man/latest/systemd-run.html)
продолжает работу после выхода из SSH, но не переживает перезагрузку.
`sudo` запускает сервис, а процесс извлечения работает от `uralla`.
CPUQuota 150% означает ограничение до полутора ядер по времени CPU,
MemoryMax 75% ограничивает всю задачу, а не только процесс Python.
Дисковая проверка использует консервативный начальный запас (три размера
исходного PBF плюс 20 ГиБ), а не прогноз фактического размера.

Журнал: `sudo journalctl -fu river-range-russia-extract.service`.
`Ctrl+C` закрывает просмотр журнала, не останавливая извлечение.
Для остановки самого процесса: `sudo systemctl stop river-range-russia-extract.service`.
Наличие готового `waterways.gpkg` в выведенном каталоге и путь к нему
в журнале означают, что извлечение завершилось. Старые результаты не заменяются.

## После извлечения

1. Снять число линий, размер GeoPackage, свободное место и доступную RAM.
2. Собрать покрытие HydroBASINS нужных регионов одного уровня; проверить,
   какие линии остались за границами полигонов. Не считать непокрытые зоны
   как один бассейн.
3. Оценить нагрузку на нескольких бассейнах разного размера и разнести
   расчёт по бассейнам, если общий прогон не укладывается в память.
   Не вырезать территории прямоугольниками до расчёта ранга: это создаёт
   искусственные обрывы на границах. Ранжирование и тайлы — отдельные шаги.
4. Собрать отдельный выпуск и проверить контрольные слияния, не переключая
   рабочую карту автоматически.

На всероссийском обзоре оставляем только опорные реки и крупнейшие города.
Мелкая сеть и подписи должны добавляться при приближении. Версия стиля
не должна менять уже извлечённую геометрию или результаты ранжирования.

## Первый ранговый проход по четырём регионам

После извлечения сети на exje-bkp были подтверждены 1 412 576 линий и
четыре исправленных слоя HydroBASINS L08: EU, SI, AS, AR. Ниже запуск
для имеющегося `work/russia-extract.k1IV95/waterways.gpkg`.
Предварительная проверка откроет все четыре слоя и проверит отсутствие
повторяющихся идентификаторов бассейнов. Она не пересекает все российские
линии заранее; покрытие проверяется в самом расчёте.

```bash
(
  set -euo pipefail
  test "$(hostname -s)" = exje-bkp
  test "$(id -un)" = uralla
  mountpoint -q /mnt/nod
  cd /mnt/nod/river-range
  git -C git pull --ff-only origin main

  src="$PWD/work/russia-extract.k1IV95/waterways.gpkg"
  run="$PWD/work/releases/russia-lev08-first"
  test -s "$src"
  py="$PWD/work/quality-venv/bin/python"
  [[ -x "$py" ]] || py=/usr/bin/python3
  args=("$src" --layer waterways --runtime-dir "$PWD/work/runtime"
        --offline --rank-only --output "$run")
  for region in eu si as ar; do
    b="$PWD/work/data/static/hydrobasins-${region}-lev08-valid.gpkg"
    test -s "$b" || { echo "Не найден: $b" >&2; exit 1; }
    args+=(--basins "$b")
  done

  "$py" "$PWD/git/water_print_pipeline.py" "${args[@]}" --check-only
  sudo systemd-run --unit=river-range-russia-rank --service-type=exec --collect \
    --uid="$(id -u)" --gid="$(id -g)" --working-directory="$PWD" \
    -p Nice=15 -p IOSchedulingClass=idle -p CPUQuota=150% \
    -p MemoryHigh=60% -p MemoryMax=75% \
    "$py" -u "$PWD/git/water_print_pipeline.py" "${args[@]}"
  printf '\nЖурнал: sudo journalctl -fu river-range-russia-rank.service\n'
  printf 'Сводка после завершения: %s/rank-pass-summary.json\n' "$run"
)
```

Это черновое ранжирование, без печатного объединения, упрощения и
публикации карты. Движок ранжирует внутри суббассейнов, а не помещает
общероссийскую сеть в единый граф. В памяти всё ещё есть общие структуры,
поэтому ограничение процесса сохраняем. После снижения лимита или сбоя
готовые этапы сохраняются; можно повторить ту же команду с теми же
версиями скрипта и входов. В изменённом наборе данных используйте новый
каталог результата.

Геометрии, реально пересекающие 180-й меридиан, сохраняются в
`01-ranked/01-ranked.gpkg`, но помечаются `antimeridian` в
`00-input/summary.json` и таблице `basin_review`; они не присоединяются
к случайному бассейну в плоском представлении. Их отображение проверяем
отдельно до выпуска. Прочие линии без покрытия также остаются в отчёте.

Для проверки присылайте только сводку из `rank-pass-summary.json`
(разделы `input_summary.basin_review` и `ranking`), а не большой GeoPackage.

## Отбор контрольных мест после первого прогона

Первый проход выдаёт локальный ранг. Ноль нарушений в сохранённых
переходах не гарантирует, что ранг не сбрасывается между графами L08.
Сравните конец и начало участков одного OSM way строго по совпадающим XY и
в разных суббассейнах. Скрипт берёт только русла `waterway=river`, начиная
с ранга 9 на входе и падения на 3 ступени, пропускает неоднозначные стыки и
выводит не больше 10 точек, по одной на название или OSM way без названия.

```bash
(
  set -euo pipefail
  cd /mnt/nod/river-range
  git -C git pull --ff-only origin main
  run=$(mktemp -d "$PWD/work/russia-qa.XXXXXX")
  /usr/bin/python3 git/tools/russia_rank_review.py \
    work/releases/russia-lev08-first/01-ranked/01-ranked.gpkg "$run/rank-drops.geojson"
)
```

GeoPackage открыт только на чтение; карта не переключается. Это первичный
отбор кандидатов, а не исправление и не проверка всей сети: скрипт не находит
стыки разных OSM ways, разрывы даже на несколько метров или ошибки направления.
Если точек нет, из этого нельзя заключить, что сбросов нет. Для подтверждения
сравнивайте с независимым расчётом соответствующего крупного водосбора,
как в [пилоте Белой](basin-scales.md).

## Независимый прогон на Кубани

В первом российском отборе 2 408 однозначных стыков попали под условия
проверки. На Кубани, Лабе, Малой Лабе и Большом Зеленчуке был сброс 12 → 1.
Эти четыре точки сравниваем с независимым расчётом на исходных линиях,
без внутренних границ L08. На исходном HydroBASINS EU L08 окрестности
всех четырёх точек сходятся к выходу `2080006110` (70 суббассейнов);
код проверяет путь по `NEXT_DOWN` по фактическим ID в отчёте на сервере.

```bash
(
  set -euo pipefail
  cd /mnt/nod/river-range
  git -C git pull --ff-only origin main
  run=$(mktemp -d "$PWD/work/kuban-review.XXXXXX")
  sample="$PWD/work/russia-qa.41vpxW/rank-drops.geojson"
  raw="$PWD/work/russia-extract.k1IV95/waterways.gpkg"
  fine="$PWD/work/releases/russia-lev08-first/01-ranked/01-ranked.gpkg"
  rivers=(--river 'Кубань' --river 'Лаба' --river 'Малая Лаба' --river 'Большой Зеленчук')
  py="$PWD/work/quality-venv/bin/python"
  [[ -x "$py" ]] || py=/usr/bin/python3

  /usr/bin/python3 git/tools/russia_coarse_review.py --sample "$sample" "${rivers[@]}" \
    prepare "$raw" "$run/kuban" --hydro work/data/static/hydrobasins-eu-lev08-valid.gpkg

  "$py" -u git/water_print_pipeline.py "$run/kuban/raw-waterways.gpkg" \
    --layer waterways --runtime-dir "$PWD/work/runtime" --offline --rank-only \
    --output "$run/coarse"

  /usr/bin/python3 git/tools/russia_coarse_review.py --sample "$sample" "${rivers[@]}" \
    compare "$fine" "$run/coarse/01-ranked/01-ranked.gpkg" "$run/compare.geojson" --epsg 32637
)
```

Сверка ищет участки того же OSM way в двух точках, по одной с каждой
стороны стыка. Статус `continuous_in_coarse` означает непрерывность на
крупном расчёте; неоднозначные места, циклы и рукава оставляем на проверку.
Геоотчёт не заменяет проверку слияний разных OSM ways. Основной GeoPackage,
активная карта и скачивание не меняются.

## Второй проход по всей России и сверка

По той же схеме, что на Белой, объединяем суббассейны с общим конечным
`NEXT_DOWN` во всех четырёх регионах. Разные выходы не объединяем по
значению `0`; отсутствующая цель или цикл останавливают подготовку.
По полному исходному GeoPackage заново считаем крупные водосборы
без внутренних срезов L08. На последнем шаге автоматически сопоставляем
до десяти точек первого отчёта, отдельно для местной зоны UTM каждой точки.

```bash
(
  set -euo pipefail
  test "$(hostname -s)" = exje-bkp
  test "$(id -un)" = uralla
  mountpoint -q /mnt/nod
  cd /mnt/nod/river-range
  git -C git pull --ff-only origin main
  run=$(mktemp -d "$PWD/work/russia-large.XXXXXX")
  src="$PWD/work/russia-extract.k1IV95/waterways.gpkg"
  fine="$PWD/work/releases/russia-lev08-first/01-ranked/01-ranked.gpkg"
  sample="$PWD/work/russia-qa.41vpxW/rank-drops.geojson"
  sudo systemd-run --unit=river-range-russia-large --service-type=exec --collect \
    --uid="$(id -u)" --gid="$(id -g)" --working-directory="$PWD" \
    -p Nice=15 -p IOSchedulingClass=idle -p CPUQuota=150% \
    -p MemoryHigh=65% -p MemoryMax=80% \
    /bin/bash "$PWD/git/deploy/russia-large.sh" "$run" "$src" "$fine" "$sample"
  printf '\nКаталог: %s\nЖурнал: sudo journalctl -fu river-range-russia-large.service\n' "$run"
)
```

Команда сохраняет отдельный результат на NOD, не заменяет L08 и не
публикует карту. Дождитесь сообщения «КРУПНЫЙ ПРОХОД И СВЕРКА ГОТОВЫ».
Сверка записывается в `compare.geojson`; присылайте итоговые строки
из журнала. Статус `continuous_in_coarse` проверяет непрерывность того же
OSM way, а не все слияния. Чукотские линии, реально пересекающие 180-й
меридиан, по-прежнему проходят отдельно и не считаются исправленными.
Ранги крупного прогона ещё нужно проверить перед публикацией.

## Пересчёт по новому правилу: ручьи всегда имеют ранг 1

Для обычной работы используйте [локальный бэкенд](backend.md). Команды ниже оставлены для переходного периода.

Считаем заново оба масштаба из исходного GPKG: сравнивать старый мелкий
граф, куда ручьи входили, с новым крупным графом как равнозначные нельзя.
Ручьи не добавляют вершины или длину в расчёт; для вывода они
проходят нормализацию и разметку по бассейнам. Речной исток получает ранг 2,
если направленный конец ручья точно совпадает с его началом (иначе ранг 1).
Этим правилом не сбрасываются ранги ниже по течению или на разрезах
HydroBASINS. На объём тайлов исключение из графа само по себе не влияет.
`intermittent` берётся из отдельного поля или OGR `other_tags`;
значение `yes` отображается пунктиром на текущей толщине линии.
Старые тайлы без атрибута не перерисовываются задним числом.

Если старый ранговый процесс ещё работает, не запускайте два тяжёлых
прогона одновременно; дождитесь его завершения или остановите именно
его. Расчёт рельефа независим. Новый запуск не заменяет прошлые файлы,
тайлы, карту или набор DEM.

```bash
(
  set -euo pipefail
  test "$(hostname -s)" = exje-bkp
  test "$(id -un)" = uralla
  mountpoint -q /mnt/nod
  cd /mnt/nod/river-range
  for job in river-range-russia-rank river-range-russia-large river-range-russia-streams; do
    if systemctl is-active --quiet "$job.service"; then
      echo "Уже работает $job.service. Новый прогон не запущен."
      exit 1
    fi
  done
  git -C git pull --ff-only origin main
  run=$(mktemp -d "$PWD/work/russia-streams.XXXXXX")
  sudo systemd-run --unit=river-range-russia-streams --service-type=exec --collect \
    --uid="$(id -u)" --gid="$(id -g)" --working-directory="$PWD" \
    -p Nice=15 -p IOSchedulingClass=idle -p CPUQuota=150% -p MemoryHigh=65% -p MemoryMax=80% \
    /bin/bash "$PWD/git/deploy/russia-streams.sh" "$run" \
    "$PWD/work/russia-extract.k1IV95/waterways.gpkg"
  printf 'Каталог: %s\nЖурнал: sudo journalctl -fu river-range-russia-streams.service\n' "$run"
)
```
