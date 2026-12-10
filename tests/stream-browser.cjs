const assert = require("node:assert/strict");
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || "playwright");
(async () => {
  const b = await chromium.launch({executablePath:process.env.CHROMIUM || undefined,
    args:["--no-sandbox","--use-gl=angle","--use-angle=swiftshader","--enable-unsafe-swiftshader"]});
  try {
    const p = await b.newPage({viewport:{width:1100,height:800}});
    const errors = [];
    p.on("pageerror", e => errors.push(e.message));
    p.on("console", e => { if (e.type() === "error" && !e.text().includes("404")) errors.push(e.text()); });
    await p.goto(process.env.PILOT_URL || "http://127.0.0.1:18770");
    await p.waitForFunction(() => map.loaded() &&
      map.queryRenderedFeatures({layers:["river-main-intermittent","river-tributaries-intermittent"]}).length >= 2);
    const features = await p.evaluate(() => {
      const byId = id => Object.fromEntries(map.queryRenderedFeatures({layers:[id]})
        .map(f => [f.properties.name, [f.properties.river_index, f.properties.intermittent]]));
      return [byId("river-main"), byId("river-main-intermittent"),
        byId("river-tributaries"), byId("river-tributaries-intermittent"),
        map.getPaintProperty("river-main-intermittent","line-dasharray")];
    });
    assert.deepEqual(features, [
      {"Река постоянная": [8,"no"]}, {"Река сезонная": [8,"yes"]},
      {"Ручей постоянный": [1,undefined]}, {"Ручей сезонный": [1,"yes"]}, [3,2.5]
    ]);
    assert.deepEqual(errors, []);
    console.log("PASS: real GDAL tiles rendered in Chromium with the correct solid/dashed layers");
  } finally { await b.close(); }
})().catch(err => {console.error(err); process.exitCode = 1});
