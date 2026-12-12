# Подготовка OSM Planet: от Калининграда до Красноярского края

Запускается вручную, отдельно от текущих сборок. Требуются Python ≥3.11 с
`python3-gdal`, `osmium-tool`, `gdal-bin`, `curl` и от 180 ГиБ доступного места
для первого снимка с рабочими файлами. Используются существующие
`work/data/static/hydrobasins-{eu,si,as,ar}-lev08-valid.gpkg`.

```bash
cd /mnt/nod/river-range/git && git pull --ff-only origin main &&
sudo systemd-run --unit=river-range-planet-west --service-type=exec --collect \
  -p "User=$(id -un)" -p "WorkingDirectory=$PWD" \
  -p Nice=12 -p IOSchedulingClass=best-effort -p IOSchedulingPriority=6 \
  /usr/bin/python3 -u "$PWD/tools/prepare_planet.py" &&
sudo journalctl -fu river-range-planet-west.service -o cat
```

[OSM Planet](https://planet.openstreetmap.org/pbf/) по умолчанию закреплён на
`planet-261207.osm.pbf`. Чтобы подготовить другой архивный снимок, передайте
`--snapshot ГГММДД`. Скрипт продолжает частичную загрузку и сверяет
официальную MD5 до открытия данных. Повторный запуск использует готовые
промежуточные файлы этой даты. `--scope-only` строит охват без скачивания
Planet; `--admin` принимает локальный файл Natural Earth ADM1.

## Охват

1. Для отбора берутся российские регионы Natural Earth ADM1, имеющие
   территорию западнее 92,9° в.д., плюс весь Красноярский край.
2. Выбираются суббассейны L08 с пересечением по площади, затем вся их
   сеть до терминального водосбора и все остальные верхние притоки.
   Страны не режут геометрию водосборов. Неразрешённый `NEXT_DOWN` в
   исходной зоне останавливает прогон, а не превращается в «исток».
3. В Planet фильтруются только нужные типы водотоков. При вырезке Osmium
   сохраняет полные OSM way и оригинальные node refs, включая небольшую
   полосу у кромки. `check-refs` проверяет наличие узлов, но не
   подтверждает гидрологическую связность.

Результат в `work/planet-west/ГГММДД/`: `coverage.json` со списком
водосборов, `catchments.geojson` с объединённой геометрией,
`basin-waterways.osm.pbf` с нативной топологией и `waterways.gpkg`
для расчёта. `source.json` содержит происхождение и дату из заголовка
Planet, если она указана. Для ранжирования следующего этапа используйте
полные водосборы и отдельно проверяйте связность по HydroRIVERS.
Текущая карта, тайлы и ранги при подготовке не меняются.

[Измерение скорости суточных диффов Planet на exje-bkp](planet-diffs.md)
