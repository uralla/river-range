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
    const make = q => base + "/?release=belaya-blue-final&basins=none" + q + "#11.6/54.303/57.583";
    await p.goto(make(""));
    const toggle = p.locator("#relief-toggle");
    await toggle.waitFor({state:"visible"});
    assert.equal(await toggle.isChecked(), false);
    assert.equal(requests.some(r => /inzer-relief-.*\.png/.test(r)), false);
    if (process.env.RELIEF_SCREENSHOT) {
      await p.waitForFunction(() => map.loaded());
      await p.screenshot({path:process.env.RELIEF_SCREENSHOT + "-off.png"});
    }
    await toggle.check();
    await p.waitForFunction(() => map.getLayer("inzer-relief") && map.isSourceLoaded("inzer-relief"));
    const ramp = await p.evaluate(() => {
      const field = map.style._layers["inzer-relief"]._transitionablePaint._values["raster-opacity"].value.expression;
      return [7.95, 8, 8.5, 9.5, 10.5, 11].map(zoom => field.evaluate({zoom}));
    });
    assert.deepEqual(ramp, [0, 0, .2, .6, 1, 1]);
    const layers = await p.evaluate(() => map.getStyle().layers.map(l => l.id));
    assert(layers.indexOf("inzer-relief") < layers.indexOf("river-main"));
    assert((new URL(p.url())).searchParams.get("relief") === "1");
    assert.equal(await p.locator("#relief-credit").isVisible(), true);
    assert(requests.every(r => r.startsWith(base) || r.startsWith("blob:")));
    if (process.env.RELIEF_SCREENSHOT) await p.screenshot({path:process.env.RELIEF_SCREENSHOT + "-on.png"});
    await toggle.uncheck();
    await p.waitForFunction(() => map.getLayoutProperty("inzer-relief","visibility") === "none");
    assert.equal(await p.locator("#relief-credit").isVisible(), false);
    await p.route("**/inzer-relief-*.png", r => r.fulfill({status:404}));
    await p.goto(make("&relief=1"));
    await p.waitForFunction(() => document.getElementById("relief-control").title === "Подложка рельефа недоступна");
    assert.equal(await toggle.isChecked(), false);
    assert.equal(await p.evaluate(() => !!map.getLayer("river-main")), true);
    assert.deepEqual(errors,[]);
    console.log("Рельеф загружается только по запросу, под реками; при 404 карта остаётся рабочей.");
  } finally { await b.close(); }
})().catch(err => { console.error(err); process.exitCode = 1; });
