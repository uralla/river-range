const assert = require("node:assert/strict");
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || "playwright");

(async () => {
  const b = await chromium.launch({executablePath:process.env.CHROMIUM || undefined,
    args:["--no-sandbox","--use-gl=angle","--use-angle=swiftshader","--enable-unsafe-swiftshader"]});
  try {
    const base = process.env.PILOT_URL || "http://127.0.0.1:18769";
    const p = await b.newPage({viewport:{width:1250,height:840}});
    const requests = [], errors = [];
    p.on("request", r => requests.push(r.url()));
    p.on("pageerror", e => errors.push(e.message));
    const make = (q, z) => base + "/?release=belaya-blue-final&basins=none" + q + "#" + z + "/54.303/57.583";
    const sourcePath = "**/relief-tiles.json";
    const noNational = r => r.fulfill({status:404});
    await p.route(sourcePath, noNational);
    await p.goto(make("",7));
    await p.waitForFunction(() => typeof map !== "undefined" && map?.getLayer("river-main"));
    assert.equal(await p.locator("#relief-toggle").count(), 0);
    assert.equal(requests.some(r => /inzer-relief-.*\.png/.test(r)), false);
    await p.evaluate(() => map.setZoom(11.6));
    await p.waitForFunction(() => typeof map !== "undefined" && map?.getLayer("map-relief") && map.isSourceLoaded("map-relief"));
    const ramp = await p.evaluate(() => {
      const field = map.style._layers["map-relief"]._transitionablePaint._values["raster-opacity"].value.expression;
      return [7.95, 8, 8.5, 9.5, 10.5, 11].map(zoom => field.evaluate({zoom}));
    });
    assert.deepEqual(ramp, [0, 0, .2, .6, 1, 1]);
    const layers = await p.evaluate(() => map.getStyle().layers.map(l => l.id));
    assert(layers.indexOf("map-relief") < layers.indexOf("river-main"));
    assert.equal((new URL(p.url())).searchParams.has("relief"), false);
    assert.equal(await p.locator("#relief-credit").isVisible(), true);
    assert(requests.every(r => r.startsWith(base) || r.startsWith("blob:")));
    if (process.env.RELIEF_SCREENSHOT) await p.screenshot({path:process.env.RELIEF_SCREENSHOT + "-on.png"});
    await p.evaluate(() => map.setZoom(7));
    await p.waitForFunction(() => document.getElementById("relief-credit").hidden);
    await p.route("**/inzer-relief-*.png", r => r.fulfill({status:404}));
    const miss = p.waitForResponse(r => /inzer-relief-.*\.png/.test(r.url()) && r.status() === 404);
    await p.goto(make("&relief=1",11.6));
    await p.waitForFunction(() => typeof map !== "undefined" && map?.getLayer("river-main"));
    await miss;
    assert.equal(await p.evaluate(() => !!map.getLayer("map-relief")), false);
    assert.equal(await p.locator("#relief-credit").isVisible(), false);
    await p.unroute(sourcePath, noNational);
    await p.route(sourcePath, r => r.fulfill({json:{release:"sample-tiles", minzoom:7, maxzoom:10,
      format:"png", bounds:[57,54,58,55]}}));
    await p.route("**/relief-tiles/sample-tiles/**/*.png", r => r.fulfill({status:404}));
    const sparse = p.waitForResponse(r => r.url().includes("/relief-tiles/sample-tiles/") && r.status() === 404);
    await p.goto(make("",11.6));
    await sparse;
    await p.waitForFunction(() => typeof map !== "undefined" && map?.isStyleLoaded());
    assert.equal(await p.evaluate(() => map.getStyle().sources["map-relief"].type), "raster");
    assert.equal(await p.evaluate(() => !!map.getLayer("river-main")), true);
    assert(!/Часть карты недоступна/.test(await p.locator("#status").textContent()));
    assert.deepEqual(errors,[]);
    console.log("Автоматический рельеф, плавный зум, запасная подложка и отсутствие тайлов проверены.");
  } finally { await b.close(); }
})().catch(err => { console.error(err); process.exitCode = 1; });
