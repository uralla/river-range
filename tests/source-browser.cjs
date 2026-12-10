const assert = require("node:assert/strict");
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || "playwright");

(async () => {
  const b = await chromium.launch({executablePath:process.env.CHROMIUM || undefined,
    args:["--no-sandbox","--use-gl=angle","--use-angle=swiftshader","--enable-unsafe-swiftshader"]});
  try {
    const base = process.env.PILOT_URL || "http://127.0.0.1:18769";
    const p = await b.newPage({viewport:{width:375,height:720}});
    const source = p.getByLabel("Исходный дамп");
    const download = p.getByRole("link", {name:"Скачать файл с рангами"});
    await p.goto(base + "/");
    await source.locator("option").waitFor({state:"attached"});
    assert.equal(await p.getByRole("heading", {name:"Ранжирование рек"}).count(), 1);
    assert.deepEqual(await source.locator("option").allTextContents(), ["russia-latest.osm.pbf"]);
    assert.equal(await source.isDisabled(), true);
    assert.equal(await p.locator("#release-control").isVisible(), false);
    assert.equal(await download.getAttribute("href"), null);
    assert.equal(await download.isDisabled(), true);
    assert.equal(await p.locator("footer a").getAttribute("href"), "https://github.com/uralla/river-range");
    assert.equal(await p.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);

    // Clone a second catalog entry in the browser fixture, never in production.
    await p.route("**/map.js?*", async route => {
      const response = await route.fetch();
      const js = await response.text();
      const testJS = js.replace('label:"russia-latest.osm.pbf", release:null, download:null}',
          'label:"russia-latest.osm.pbf", release:null, download:null},' +
          '{id:"pilot", label:"pilot.osm.pbf", release:"belaya-test", download:"downloads/pilot.gpkg"}');
      assert.notEqual(testJS, js);
      await route.fulfill({response, body:testJS});
    });
    const target = base + "/?release=belaya-test&all=1&basins=none#10/54.468/56.438";
    await p.goto(target);
    await source.locator("option").nth(1).waitFor({state:"attached"});
    assert.equal(await source.inputValue(), "pilot");
    assert.equal(await source.isDisabled(), false);
    assert.equal(await download.getAttribute("href"), null);
    await p.waitForFunction(() => map.loaded());
    const before = new URL(p.url());
    await Promise.all([
      p.waitForURL(/source=russia/),
      source.selectOption("russia")
    ]);
    const after = new URL(p.url());
    assert.equal(after.searchParams.get("release"), null);
    assert.equal(after.searchParams.get("all"), "1");
    assert.equal(after.hash, before.hash);
    await Promise.all([
      p.waitForURL(/source=pilot/),
      source.selectOption("pilot")
    ]);
    await p.waitForFunction(() => document.getElementById("ranked-download").hasAttribute("href"));
    assert.equal(new URL(await download.getAttribute("href")).pathname, "/downloads/pilot.gpkg");
  } finally { await b.close(); }
})().catch(err => { console.error(err); process.exitCode = 1; });
