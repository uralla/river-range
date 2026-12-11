const assert = require("node:assert/strict");
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || "playwright");
(async () => {
  const b = await chromium.launch({executablePath:process.env.CHROMIUM || undefined,
    args:["--no-sandbox","--use-gl=angle","--use-angle=swiftshader","--enable-unsafe-swiftshader"]});
  try {
    const url = process.env.QA_URL || "http://127.0.0.1:18770";
    const p = await b.newPage({viewport:{width:1100,height:800}});
    const warnings = [], requests = new Set();
    p.on("pageerror", e => warnings.push(e.message));
    p.on("console", e => { if(e.type() === "warning") warnings.push(e.text()); });
    p.on("request", r => requests.add(new URL(r.url()).origin));
    await p.goto(url + "/#8/54.73/56");
    await p.waitForFunction(() => map.getLayer("basin-macro-fill") &&
      map.queryRenderedFeatures({layers:["basin-macro-fill"]}).some(f => f.properties.id === "123"));
    assert.equal(await p.locator("#basins").inputValue(), "macro");
    await p.waitForFunction(() => map.queryRenderedFeatures({layers:["place-labels-5"]}).some(f => f.properties.name === "Уфа"));
    await p.locator("#basins").selectOption("sub");
    await p.waitForFunction(() => map.queryRenderedFeatures({layers:["basin-sub-fill"]}).some(f => f.properties.id === "1231"));
    const point = await p.evaluate(() => {
      const px = map.project([55.5, 54.73]);
      const rect = document.querySelector("#map").getBoundingClientRect();
      return [px.x + rect.left, px.y + rect.top];
    });
    await p.mouse.click(...point);
    await p.locator(".maplibregl-popup").getByText("Суббассейн L08 · HydroBASINS 1231").waitFor();
    await p.locator("#places-toggle").uncheck();
    await p.waitForFunction(() => !map.queryRenderedFeatures({layers:["place-labels-5"]}).length);
    await p.locator("#places-toggle").check();
    await p.evaluate(() => map.jumpTo({center:[56.2,54.6], zoom:12}));
    await p.waitForFunction(() => map.queryRenderedFeatures({layers:["place-labels-12"]}).some(f => f.properties.name === "Посёлок"));
    await p.evaluate(() => map.jumpTo({center:[-173,66], zoom:10}));
    await p.waitForFunction(() => map.queryRenderedFeatures({layers:["basin-sub-fill"]}).some(f => f.properties.id === "8881") &&
      map.queryRenderedFeatures({layers:["place-labels-8"]}).some(f => f.properties.name === "Чукотка (проверка)"));
    await p.locator("#basins").selectOption("none");
    assert.equal(await p.evaluate(() => map.getLayoutProperty("basin-sub-fill","visibility")), "none");
    assert.deepEqual([...requests], [new URL(url).origin]);
    assert.deepEqual(warnings.filter(s=>!/GPU stall|GL Driver|ReadPixels/.test(s)), []);
    console.log("Браузер: два масштаба водосборов, ID по клику, подписи по зумам и Чукотка — OK");
  } finally { await b.close(); }
})().catch(err => {console.error(err); process.exitCode = 1});
