const assert = require("node:assert/strict");
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || "playwright");
(async () => {
  const b = await chromium.launch({executablePath:process.env.CHROMIUM || undefined,
    args:["--no-sandbox","--use-gl=angle","--use-angle=swiftshader","--enable-unsafe-swiftshader"]});
  try {
    const url = process.env.PILOT_URL || "http://127.0.0.1:18770";
    const p = await b.newPage({viewport:{width:1100,height:800}});
    const errors = [];
    p.on("pageerror", e => errors.push(e.message));
    await p.goto(url);
    await p.waitForFunction(() => map.loaded() && map.queryRenderedFeatures({layers:["river-main"]}).length > 0);
    await p.locator("#checks").selectOption({label:"Белая · 1"});
    await p.locator(".maplibregl-popup").getByText("Старый расчёт выше и ниже по течению: 9 → 1.").waitFor();
    await p.locator(".maplibregl-popup-close-button").click();
    await p.evaluate(() => map.jumpTo({zoom: 10}));
    await p.waitForFunction(() => map.loaded() && [1, 9].every(rank =>
      map.queryRenderedFeatures({layers:["river-main"]}).some(f =>
        f.properties.name === "Белая" && f.properties.river_index === rank)));
    await p.evaluate(() => map.jumpTo({zoom: 13}));
    await p.waitForFunction(() => map.loaded() && map.queryRenderedFeatures({layers:["river-main","river-details"]}).some(f => f.properties.name === "Белая"));
    const test = await p.evaluate(() => {
      const fs = map.queryRenderedFeatures({layers:["river-main","river-details","river-tributaries"]});
      return {
        segments: fs.filter(f=>f.properties.name === "Белая").length,
        ranks: [...new Set(fs.filter(f=>f.properties.name === "Белая").map(f=>f.properties.river_index))].sort(),
        upstream: fs.some(f=>f.properties.name === "Белая" && f.properties.upstream_unique_km != null),
        labels: map.queryRenderedFeatures({layers:["river-main-name","river-details-name","river-tributaries-name"]}).length
      };
    });
    assert.ok(test.segments > 0);
    assert.ok(test.upstream);
    assert.ok(test.labels > 0, "Cyrillic labels not rendered");
    assert.deepEqual(errors, []);
    assert.match(await p.locator("#status").innerText(), /^Предпросмотр:/);
    console.log("Южный Урал, контрольная точка на Белой:", JSON.stringify(test));
  } finally { await b.close(); }
})().catch(err => {console.error(err); process.exitCode = 1});
