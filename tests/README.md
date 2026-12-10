# Проверка карты

```bash
tmp=$(mktemp -d)
ogr2ogr "$tmp/fixture.gpkg" tests/pilot.geojson -nln ranked_baseline
for release in fixture candidate; do
  /usr/bin/python3 web/build.py "$tmp/fixture.gpkg" --layer ranked_baseline \
    --root "$tmp/http" --release "$release" --maxzoom 12
done
python3 -m http.server 18769 --bind 127.0.0.1 --directory "$tmp/http"
```

В другом терминале: `node tests/browser.cjs` (Playwright и Chromium должны быть установлены).
Для полного пилота соберите свой `south-ural-test-multi.gpkg` и передайте его локальный адрес
через `PILOT_URL` в `node tests/real-browser.cjs`. Тест проверяет слои и подписи на Белой,
но не доказывает правильность самого расчёта.

Для сверки масштабов соберите также выпуск `belaya-test` из полного
прогона Белой (см. [инструкцию](../deploy/basin-scales.md)) с `--no-activate`,
сохранив активным `fixture`. `node tests/scale-browser.cjs` проверяет десять
точек, значения на Инзере, предупреждение и возврат к активному выпуску.

После добавления ориентиров в тот же HTTP-каталог (см. [инструкцию](../deploy/preview.md#населённые-пункты))
`node tests/places-browser.cjs` проверяет Уфу, Белорецк и Инзер на трёх
масштабах, отключение слоя и отсутствие внешних запросов из браузера.

`node tests/river-style-browser.cjs` проверяет изменение толщины с
масштабом и поэтапное появление названий Белой, притока и ручья.

`node tests/confluence-style-browser.cjs` проверяет видимые подписи
Белой, Дёмы и Уфы на реальных тайлах выпуска `belaya-test`. На зуме 13
после слияния линия Белой должна быть как минимум в 1,7 раза толще
линии Дёмы, а подпись минимум в 1,45 раза крупнее.

После [публикации заливок](../deploy/preview.md#окраска-водосборов)
`node tests/basin-ui-browser.cjs` проверяет три режима карты, запоминание
выбора, скрытие диагностических точек, подпись «БЕЛАЯ», осветление малых рек и неизменный тон старших рангов.

`/usr/bin/python3 -m unittest discover -s tests -p test_isolation.py` различает
одиночные линии, обычный исток и совпадение вершины при разных ID узлов.
`node tests/blue-browser.cjs` проверяет новую шкалу цвета и отдельный тон
изолированных линий на реальных тайлах выпуска `belaya-blue-test`.

С теми же выпусками `fixture` и `belaya-test` запустите `node tests/source-browser.cjs`:
проверяются мобильный вид, неактивное скачивание и переключение между двумя дампами.
Второй дамп добавляется только внутри теста.

`node tests/mainstem-browser.cjs` проверяет цвет реального истока Белой,
обычного притока того же ранга и одиночного сегмента. Нужен выпуск
`belaya-blue-final`, собранный из независимого расчёта Белой.

`node tests/relief-browser.cjs` проверяет автоматическое проявление рельефа
по масштабу и работу карты при недоступной подложке. Нужны `belaya-blue-final` и опубликованный рельеф Инзера.

### Ручьи и пересыхающие водотоки
`python3 tests/stream-regression.py` сравнивает два прогона с одинаковыми
реками, но разным числом ручьёв; проверяет геометрию, ранги, фиксированный
ранг 1 для ручьёв и `intermittent` в ранговом и печатном GeoPackage.
Дополнительный пример проверяет ранги истоков 1/2, направление и точность
стыка, сохранение ранга ниже по течению без вклада длины ручья.

В отдельном временном каталоге:
```bash
w=$(mktemp -d)
ogr2ogr -f GPKG -nln water "$w/weather.gpkg" tests/stream-weather.geojson
/usr/bin/python3 web/build.py "$w/weather.gpkg" --layer water --root "$w/http" --release weather
python3 -m http.server 18770 --bind 127.0.0.1 --directory "$w/http"
```
В другом терминале: `node tests/stream-browser.cjs` (условия Playwright как
выше). Проверяются реальные MVT, постоянные и пересыхающие реки и ручьи.
