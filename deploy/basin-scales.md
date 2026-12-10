# Независимый расчёт крупного бассейна и контроль границ

Первый результат — уже имеющийся `ranked_baseline`. Для второго прохода выбираем
все водосборы выше выхода Белой по `NEXT_DOWN` из HydroBASINS, объединяем их
в одну границу и обрезаем **исходный** слой `waterways`. Внутренние границы
суббассейнов не передаём ранжированию. Стадия не копирует ранги, точки соединений
или исправления из первого результата.

Третий проход сопоставляет точки в 5 м с каждой стороны проверяемого перехода
(для коротких отрезков — на их середине). Сравниваются только участки одного
OSM way. Неоднозначное совпадение, отсутствие связи, рукава и циклы требуют
ручной проверки. В отчёте накопленная длина относится к концу совпавшего
сегмента, а не к точной координате клика. Этот тест не доказывает правильность
всего крупного расчёта и не разрешает автоматически соединять линии.

## Команда для exje-bkp

```bash
(
  set -euo pipefail
  cd /mnt/nod/river-range
  git -C git pull --ff-only origin main
  input=work/south-ural-test-multi.gpkg
  test -s "$input"
  run=$(mktemp -d work/belaya-scales.XXXXXX)

  hydro=$(find work -type f -name 'hybas_eu_lev08_v1c.shp' -print -quit)
  if [[ -z "$hydro" ]]; then
    cache=work/data/static/hydrobasins-eu-v1c
    mkdir -p "$cache"
    curl -fL --retry 2 \
      https://data.hydrosheds.org/file/hydrobasins/standard/hybas_eu_lev01-12_v1c.zip \
      -o "$run/hydrobasins.zip"
    unzip -jo "$run/hydrobasins.zip" '*hybas_eu_lev08_v1c.*' -d "$cache"
    rm -- "$run/hydrobasins.zip"
    hydro="$cache/hybas_eu_lev08_v1c.shp"
  fi

  /usr/bin/python3 git/river_quality_audit.py "$input" "$run/fine-audit.geojson"
  /usr/bin/python3 git/tools/coarse_basin.py "$hydro" "$input" "$run/belaya"
  py=work/quality-venv/bin/python
  if [[ ! -x "$py" ]]; then py=/usr/bin/python3; fi
  "$py" git/water_print_pipeline.py "$run/belaya/raw-waterways.gpkg" \
    --layer waterways --runtime-dir work/runtime --output "$run/coarse"
  /usr/bin/python3 git/tools/compare_basin_scales.py \
    "$input" "$run/fine-audit.geojson" "$run/coarse/01-ranked/01-ranked.gpkg" \
    "$run/compare.geojson"
  printf '\nОтчёт: %s/compare.geojson\n' "$run"
)
```

HydroBASINS скачивается только если нужный Shapefile не найден в `work`.
Первое скачивание — около 345 МиБ. Работаем в новом каталоге `work/belaya-scales.*`.
Не публикуем тайлы и не меняем текущую карту.

## Результат проверки на исходном пилоте

185 суббассейнов водосбора Белой, 15 723 исходные линии после обрезки.
Из 270 точек внутри Белой на 248 крупный проход подтвердил непрерывность;
22 оставлены на разбор из-за рукавов или признаков циклов.
На Инзере (OSM 34561443) мелкий проход давал 8 → 1, 1 → 1 и 1 → 1;
независимый крупный прогон нашёл на всех трёх переходах один непрерывный
сегмент ранга 12. Это диагностическое сравнение, не замена всего выпуска.
