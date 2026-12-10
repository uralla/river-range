const assert = require("node:assert/strict");
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || "playwright");

// Fixture: run the GeoNames publisher against the "belaya-test" setup.
(async () => {
  const b = await chromium.launch({executablePath:process.env.CHROMIUM || undefined,
    args:["--no-sandbox","--use-gl=angle","--use-angle=swiftshader","--enable-unsafe-swiftshader"]});
  try {
    const url = process.env.PILOT_URL || "http://127.0.0.1:18769";
    const p = await b.newPage({viewport:{width:1150,height:840}});
    const errors = [], remote = [];
    p.on("pageerror", error => errors.push(error.message));
    p.on("request", r => { if (!r.url().startsWith(url) && /^https?:/.test(r.url())) remote.push(r.url()); });
    await p.goto(url + "/?release=belaya-test#5/54.4/56.9");
    await p.locator("#places-control").waitFor();
    await p.waitForFunction(() => map.queryRenderedFeatures({layers:["place-labels"]})
      .some(f => f.properties.name === "Уфа"));
    const zoom5 = await p.evaluate(() => map.queryRenderedFeatures({layers:["place-labels"]}).map(f => f.properties.size));
    assert.deepEqual([...new Set(zoom5)], ["major"]);
    for (const [zoom, center, name, size] of [
      [8, [58.39996,53.96206], "Белорецк", "town"],
      [10, [57.5556,54.2167], "Инзер", "village"],
    ]) {
      await p.evaluate(({zoom, center}) => map.jumpTo({zoom, center}), {zoom, center});
      await p.waitForFunction(({name,size}) => map.queryRenderedFeatures({layers:["place-labels"]})
        .some(f => f.properties.name === name && f.properties.size === size), {name, size});
    }
    await p.locator("#places-toggle").uncheck();
    assert.equal(await p.evaluate(() => map.getLayoutProperty("place-labels","visibility")), "none");
    assert.equal(await p.locator("#places-credit").isVisible(), false);
    await p.locator("#places-toggle").check();
    assert.equal(await p.locator("#places-credit").isVisible(), true);
    assert.deepEqual(errors, []);
    assert.deepEqual(remote, []);
    console.log("z5 Уфа, z8 Белорецк, z10 Инзер; переключатель и локальные ресурсы — OK");
    if (process.env.PLACES_SCREENSHOT) await p.screenshot({path:process.env.PLACES_SCREENSHOT});
  } finally { await b.close(); }
})().catch(err => {console.error(err); process.exitCode = 1});
