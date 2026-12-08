# Установка на exje-bkp

Требуются Git, Python 3.9+, `python3-venv`, `osmium-tool` и `gdal-bin`. Для расчёта нужны Shapely 2.x и pyproj ≥ 3.6. Подготовить окружение можно встроенной командой `python3 water_print_pipeline.py --prepare-offline`.

```bash
cd /mnt/nod
git clone https://github.com/uralla/river-range.git
cd river-range
mkdir -p data/static work releases
```

## Извлечение всей речной сети

В команде ниже укажите фактический путь к уже скачанному файлу Garmin. Запускайте после окончания загрузки. Файл читается на месте.

```bash
python3 extract_waterways.py /путь/к/garmin/russia-latest.osm.pbf work/russia-waterways.gpkg
```

В слое `waterways` сохраняются линии `river`, `stream`, `canal`, `ditch` и `drain` с исходным порядком вершин, названием и OSM ID там, где они есть. Промежуточный отфильтрованный PBF и временные файлы GDAL создаются рядом с выходным файлом во временном каталоге и удаляются при завершении. Для новой версии дампа укажите новый путь GeoPackage, чтобы сохранить предыдущий результат.

## Ранжирование

```bash
python3 water_print_pipeline.py work/russia-waterways.gpkg \
  --layer waterways --hydro-root data/static --output releases/russia-waterways
```

Первый расчёт по всей стране может потребовать значительного объёма RAM и места под промежуточные файлы. Статические данные HydroRIVERS размещайте в `data/static`. Слой `water_lines_merged` из `releases/russia-waterways/04-final.gpkg` содержит `river_index`. Полная речная сеть без индексов остаётся в `work/russia-waterways.gpkg`. Если понадобится Инзер, его можно выбрать по полигону бассейна в QGIS. Для просмотра уже рассчитанных индексов обрезайте итоговый слой.

Расписание, сборка MVT и выдача тайлов через SSH-туннель описаны в [ТЗ](../SPEC.md) и относятся к следующим этапам.
