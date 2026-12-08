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

## Извлечение всей речной сети

Укажите путь к уже скачанному файлу Garmin. Запускайте после окончания загрузки. Дамп читается на месте.

```bash
python3 git/extract_waterways.py /путь/к/garmin/russia-latest.osm.pbf work/russia-waterways.gpkg
```

В слое `waterways` сохраняются линии `river`, `stream`, `canal`, `ditch` и `drain` с исходным порядком вершин, названием и OSM ID там, где они есть. Промежуточный PBF и временные файлы GDAL создаются внутри `work/` и удаляются при завершении. Для новой версии дампа укажите новый путь GeoPackage, чтобы сохранить предыдущий результат.

## Ранжирование

Подготовить окружение заранее можно командой `python3 git/water_print_pipeline.py --runtime-dir work/runtime --prepare-offline`.

```bash
python3 git/water_print_pipeline.py work/russia-waterways.gpkg \
  --layer waterways --runtime-dir work/runtime \
  --hydro-root work/data/static --output work/releases/russia-waterways
```

Первый расчёт по всей стране может потребовать значительного объёма RAM и места под промежуточные файлы. HydroRIVERS размещайте в `work/data/static/`. Слой `water_lines_merged` из `work/releases/russia-waterways/04-final.gpkg` содержит `river_index`. Полная речная сеть без индексов остаётся в `work/russia-waterways.gpkg`. Если понадобится Инзер, его можно выбрать по полигону бассейна в QGIS. Для просмотра уже рассчитанных индексов обрезайте итоговый слой.

Расписание, сборка MVT и выдача тайлов через SSH-туннель описаны в [ТЗ](../SPEC.md) и относятся к следующим этапам.
