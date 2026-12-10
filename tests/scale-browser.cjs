const assert = require("node:assert/strict");
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || "playwright");

// Fixture: an active "fixture" release and a non-active "belaya-test" built from the full pilot.
(async () => {
  const b = await chromium.launch({executablePath:process.env.CHROMIUM || undefined,
    args:["--no-sandbox","--use-gl=angle","--use-angle=swiftshader","--enable-unsafe-swiftshader"]});
  try {
    const url = process.env.PILOT_URL || "http://127.0.0.1:18769";
    const p = await b.newPage({viewport:{width:1100,height:800}});
    const errors = [];
    p.on("pageerror", error => errors.push(error.message));
    await p.goto(url + "/?audit=1&release=belaya-test#12/54.50404/56.51236");
    await p.getByText("Предпросмотр: belaya-test · независимый расчёт · точек проверки: 10", {exact:true}).waitFor();
    assert.equal(await p.locator("#scale-checks option").count(), 11);
    assert.equal(await p.locator("#scale-checks option").filter({hasText:/^[0-9]+\. Инзер$/}).count(), 3);
    const review = p.locator("#scale-checks option").filter({hasText:"· проверить"});
    assert.equal(await review.count(), 3);

    await p.waitForFunction(() => map.queryRenderedFeatures({layers:["audit-points"]})
      .some(f => f.properties.index === 0));
    const point = await p.evaluate(() => {
      const px = map.project([56.51235914804893, 54.5040447834292]);
      const rect = document.querySelector("#map").getBoundingClientRect();
      return [px.x + rect.left, px.y + rect.top];
    });
    await p.mouse.click(...point);
    const popup = p.locator(".maplibregl-popup");
    await popup.getByText("По суббассейнам: 8 → 1", {exact:true}).waitFor();
    await popup.getByText("По крупному бассейну: 12 → 12", {exact:true}).waitFor();

    await p.locator("#audit").uncheck();
    assert.equal(await p.evaluate(() => map.getLayoutProperty("audit-points","visibility")), "none");
    await p.locator("#scale-checks").selectOption(await review.first().getAttribute("value"));
    await popup.getByText("Требует проверки: возможная петля или рукава.", {exact:true}).waitFor();
    assert.equal(await p.locator("#audit").isChecked(), true);
    await p.locator("#release").selectOption("fixture");
    await p.getByText("Предпросмотр: fixture", {exact:true}).waitFor();
    assert.equal(await p.locator("#scale-control").isVisible(), false);
    assert.deepEqual(errors, []);
    console.log("10 точек, клик по Инзеру, спорный стык, переключение на активный выпуск — OK");
  } finally { await b.close(); }
})().catch(err => {console.error(err); process.exitCode = 1});
