const assert = require("node:assert/strict");
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || "playwright");
(async () => {
  const b = await chromium.launch({executablePath:process.env.CHROMIUM || undefined,
    args:["--no-sandbox","--use-gl=angle","--use-angle=swiftshader","--enable-unsafe-swiftshader"]});
  try {
    const url = process.env.PILOT_URL || "http://127.0.0.1:18769";
    const p = await b.newPage({viewport:{width:1100,height:800}});
    const warnings = [];
    const domains = new Set();
    p.on("pageerror", e => warnings.push(e.message));
    p.on("console", e => { if(e.type() === "warning") warnings.push(e.text()); });
    p.on("request", r => domains.add(new URL(r.url()).origin));
    await p.goto(url + "/?audit=1");
    await p.waitForFunction(() => window.document.querySelector("#status").textContent.startsWith("Предпросмотр:"));
    await p.waitForFunction(() => map.loaded() && map.queryRenderedFeatures({layers:["river-main"]}).length > 0);
    await p.evaluate(() => map.jumpTo({center:[56.62,54.55], zoom:7}));
    await p.waitForFunction(() => map.loaded() && [1,9].every(rank => map.queryRenderedFeatures({layers:["river-main"]}).some(f => f.properties.name === "Белая" && f.properties.river_index === rank)));
    assert.equal(await p.evaluate(() => new Set(map.queryRenderedFeatures({layers:["river-main"]})
      .filter(f => f.properties.name === "Белая").map(f => f.properties.macro_basin)).size), 1);
    await p.locator("#basins").selectOption("macro");
    await p.locator("#basin-legend").getByText("Белая", {exact:true}).waitFor();
    const applied = await p.evaluate(() => {
      const field = map.style._layers["river-main"]._transitionablePaint._values["line-color"].value.expression;
      return field.evaluate({zoom:7},{properties:{river_index:15, macro_basin:"belaya"}}).toString();
    });
    assert.equal(applied, "rgba(23,107,135,1)");
    await p.waitForFunction(() => !map.getSource("basins-macro") || map.isSourceLoaded("basins-macro"));
    await p.locator("#basins").selectOption("none");
    const pt = await p.evaluate(() => {
      const px = map.project([56.5, 54.5]);
      return [px.x,px.y + document.querySelector("#map").getBoundingClientRect().top];
    });
    await p.mouse.click(...pt);
    await p.locator(".maplibregl-popup").getByText(/Ранг: (4|9) · Бассейн:/).waitFor();
    await p.locator("#checks").selectOption({label:"Юрмаш"});
    await p.locator(".maplibregl-popup").getByText(/Ожидаемый ранг у истока: 1/).waitFor();
    await p.locator("#reset").click();
    await p.locator("#all").check();
    await p.waitForFunction(() => map.getZoom() >= 11 && map.getMinZoom() === 11);
    await p.goto(url + "/?compare=fixture");
    await p.waitForFunction(() => typeof map !== "undefined" && !!map?.getLayer("river-main") && map.loaded());
    await p.locator("#release").selectOption("fixture");
    await p.waitForURL(/release=fixture/);
    await p.waitForFunction(() => document.querySelector("#status").textContent.startsWith("Предпросмотр: fixture"));
    assert.deepEqual([...domains].filter(x=>x.startsWith("http")), [new URL(url).origin]);
    assert.deepEqual(warnings.filter(s=>!/GPU stall|GL Driver|ReadPixels/.test(s)), []);
    console.log("Браузер: слои, клик, контрольные точки, переключение выпуска, автономная загрузка — OK");
  } finally { await b.close(); }
})().catch(err => {console.error(err); process.exitCode = 1});
