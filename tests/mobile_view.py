"""Offline smoke test with Playwright and ogr2ogr. Run python3 tests/mobile_view.py /path/to/http/assets."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright

WEB = Path(__file__).resolve().parents[1] / "web"
BASIN = "2080068680"
META = dict(release="ru-20261213-152244", bounds=[-180, 38, 180, 81], minzoom=2, maxzoom=12,
            layers=dict(main=2, tributaries=8, details=11), hasBasin=True, basin_clip=True,
            osm_snapshot=dict(date="2026-12-07"),
            basins=[dict(id=BASIN, name="Волга", bounds=[33, 45, 59, 61])])


def check(browser, assets, tmp):
    geo = tmp / "main.geojson"
    geo.write_text(json.dumps(dict(type="Feature", properties=dict(name="Волга", river_index=16,
        waterway="river", basin_id=BASIN), geometry=dict(type="LineString",
        coordinates=[[49.45, 53.061], [50.1, 53.061]]))))
    subprocess.run(["ogr2ogr", "-f", "MVT", tmp / "tiles", geo, "-dsco", "MINZOOM=8",
                    "-dsco", "MAXZOOM=8", "-dsco", "COMPRESS=NO", "-dsco", "TILE_EXTENSION=mvt"], check=True)

    def serve(route):
        path = urlsplit(route.request.url).path
        name = Path(path).name if not path.endswith("/") else "index.html"
        if name == "current.json":
            return route.fulfill(json=META)
        if path.endswith("/8/163/83.mvt"):
            return route.fulfill(path=tmp / "tiles/8/163/83.mvt", content_type="application/vnd.mapbox-vector-tile")
        if name in ("maplibre-gl.js", "maplibre-gl.css"):
            return route.fulfill(path=assets / name)
        if name in ("map.js", "tasks.js", "index.html", "map.css"):
            return route.fulfill(path=WEB / name)
        route.fulfill(status=204 if name.endswith(".mvt") else 404)

    p = browser.new_page(viewport=dict(width=390, height=844), has_touch=True, is_mobile=True)
    errors = []
    p.on("pageerror", lambda error: errors.append(error))
    p.route("**/*", serve)
    p.set_default_timeout(6000)
    p.goto("https://example.test/river-range/#8/53.061/49.713")
    p.wait_for_function("() => typeof map !== 'undefined' && map?.queryRenderedFeatures().length")
    p.touchscreen.tap(195, 434)
    p.locator("#sheet-title", has_text="Волга").wait_for()
    p.tap("#more-details")
    y = p.locator(".sheet-head").bounding_box()["y"]
    p.mouse.move(70, y + 30)
    p.mouse.down()
    p.mouse.move(70, y + 100, steps=6)
    p.mouse.up()
    assert not p.is_visible("#sheet")
    for w, h in [(320, 568), (844, 390), (1280, 790), (390, 844)]:
        p.set_viewport_size(dict(width=w, height=h))
        p.wait_for_function("desktop => document.body.classList.contains('mobile') !== desktop", arg=w == 1280)
        assert p.is_visible("header") == (w == 1280)
        assert p.is_visible("#tasks-open")
        assert p.evaluate("document.documentElement.scrollWidth <= innerWidth")
    p.tap("#open-layers")
    p.tap("#sheet-close")
    p.tap("#open-search")
    assert not p.is_visible("#ranked-download")
    p.fill("#basin-search", "волг")
    p.tap(f'button[data-id="{BASIN}"]')
    p.wait_for_url(f"**/*basin={BASIN}*")
    p.tap("#open-search")
    assert p.get_attribute("#ranked-download", "href").endswith(f"/{BASIN}.gpkg")
    assert not errors, errors


if __name__ == "__main__":
    with sync_playwright() as pw, tempfile.TemporaryDirectory() as folder:
        chrome = pw.chromium.launch(executable_path=os.getenv("CHROMIUM"), args=["--enable-unsafe-swiftshader"])
        check(chrome, Path(sys.argv[1]), Path(folder))
        chrome.close()
