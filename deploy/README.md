# Установка на exje-bkp

Основной каталог проекта — `/mnt/nod/river-range`. В `git/` находится клон репозитория, в `work/` — локальные данные, окружение и результаты.

Требуются Git, Python 3.9+, `python3-venv`, `osmium-tool` и `gdal-bin`. Для расчёта нужны Shapely 2.x и pyproj ≥ 3.6.

```bash
mkdir -p /mnt/nod/river-range
cd /mnt/nod/river-range
git clone https://github.com/uralla/river-range.git git
mkdir -p work/data/static work/releases
```

Команды ниже выполняются из `/mnt/nod/river-range`. Обновление кода — `git -C git pull --ff-only`.

## Полные трансграничные водосборы

[Снимок OSM Planet: подготовка от Калининграда до Красноярского края](planet.md).

## Извлечение всей речной сети

Для большого дампа используйте [фоновый старт на exje-bkp](russia.md) с ограничениями нагрузки.

Укажите путь к уже скачанному файлу Garmin. Запускайте после окончания загрузки. Дамп читается на месте.

```bash
python3 git/extract_waterways.py /путь/к/garmin/russia-latest.osm.pbf work/russia-waterways.gpkg
```

В слое `waterways` сохраняются линии `river`, `stream`, `canal`, `ditch` и `drain` с исходным порядком вершин, названием и OSM ID там, где они есть. Промежуточный PBF и временные файлы GDAL создаются внутри `work/` и удаляются при завершении. Для новой версии дампа укажите новый путь GeoPackage, чтобы сохранить предыдущий результат.

## Ранжирование

Подготовить окружение заранее можно командой `python3 git/water_print_pipeline.py --runtime-dir work/runtime --prepare-offline`.

Скачайте [HydroBASINS Standard](https://www.hydrosheds.org/products/hydrobasins). Для пилота возьмите один уровень для нужного региона. Для всей России используйте файлы одного уровня для всех регионов, которые покрывают область расчёта. Каждый GeoPackage должен содержать один полигональный слой с полем `HYBAS_ID`. Пример конвертации распакованного ShapeFile:

```bash
ogr2ogr -f GPKG work/data/static/hydrobasins-eu.gpkg /путь/к/слою.shp
```

В примере ниже имена GeoPackage условные. Для каждого дополнительного региона того же уровня укажите ещё один `--basins`.

```bash
python3 git/water_print_pipeline.py work/russia-waterways.gpkg \
  --layer waterways --runtime-dir work/runtime \
  --hydro-root work/data/static \
  --basins work/data/static/hydrobasins-eu.gpkg \
  --basins work/data/static/hydrobasins-si.gpkg \
  --output work/releases/russia-waterways-basins
```

Первый расчёт по всей стране может потребовать значительного объёма RAM и места под промежуточные файлы. HydroRIVERS размещайте в `work/data/static/`. Слой `water_lines_merged` из `work/releases/russia-waterways-basins/04-final.gpkg` содержит `river_index` и `basin_id`. В `00-input/input-water.gpkg` таблица `basin_review` содержит FID и OSM ID разрезанных или спорных линий. Сводка находится в `00-input/summary.json`. Участки без однозначного бассейна имеют пустой `basin_id`, а их топология изолирована от остальной сети. Если границы изменятся, используйте новый каталог результата. Для предварительной проверки входных файлов добавьте `--check-only` к команде ранжирования. Полная речная сеть без индексов остаётся в `work/russia-waterways.gpkg`. Если понадобится Инзер, его можно выбрать по полигону бассейна в QGIS. Для просмотра уже рассчитанных индексов обрезайте итоговый слой.

[Открыть пилотную карту в браузере](preview.md). Сборка MVT для локального просмотра уже предусмотрена. Публикация через SSH-туннель и расписание остаются отдельным этапом.

## Локальный бэкенд

[Установка, меню, ручные расчёты и расписание на exje-bkp](backend.md).
