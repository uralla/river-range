const assert = require("node:assert/strict");
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || "playwright");
(async () => {
  const b = await chromium.launch({executablePath:process.env.CHROMIUM || undefined,
    args:["--no-sandbox","--use-gl=angle","--use-angle=swiftshader","--enable-unsafe-swiftshader"]});
  try {
    const url = process.env.PILOT_URL || "http://127.0.0.1:18769";
    const p = await b.newPage({viewport:{width:1100,height:800}});
    await p.goto(url);
    await p.getByText("Предпросмотр: fixture", {exact:true}).waitFor();
    assert.equal(await p.locator("#audit-control").isVisible(), false);
    await p.goto(url + "/?audit=1&release=candidate&compare=fixture,candidate#10/54.6/56.6");
    await p.getByText("Предпросмотр: candidate · точек проверки: 1", {exact:true}).waitFor();
    await p.waitForFunction(() => map.loaded() &&
      map.queryRenderedFeatures({layers:["audit-points"]}).length === 1);
    const pt = await p.evaluate(() => {
      const px = map.project([56.6,54.6]);
      return [px.x,px.y + document.querySelector("#map").getBoundingClientRect().top];
    });
    await p.mouse.click(...pt);
    await p.getByText("Расхождение в исходном расчёте", {exact:true}).waitFor();
    await p.locator(".maplibregl-popup").getByText(/Выход: Белая: ранг 1/).waitFor();
    await p.locator("#audit").uncheck();
    assert.equal(await p.evaluate(() => map.getLayoutProperty("audit-points","visibility")), "none");
    await p.locator("#release").selectOption("fixture");
    await p.getByText("Предпросмотр: fixture", {exact:true}).waitFor();
    assert.match(p.url(), /#10\/54\.6\/56\.6$/);
    console.log("Отдельный выпуск, точка проверки, исходный ранг и возврат без потери масштаба — OK");
  } finally { await b.close(); }
})().catch(err => {console.error(err); process.exitCode = 1});
