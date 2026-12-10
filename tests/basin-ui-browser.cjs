const assert = require("node:assert/strict");
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || "playwright");

// Fixture: real belaya-test and rendered basin overlays from HydroBASINS level 08.
(async () => {
  const b = await chromium.launch({executablePath:process.env.CHROMIUM || undefined,
    args:["--no-sandbox","--use-gl=angle","--use-angle=swiftshader","--enable-unsafe-swiftshader"]});
  try {
    const url = process.env.PILOT_URL || "http://127.0.0.1:18769";
    const p = await b.newPage({viewport:{width:1250,height:840}});
    const warnings = [], requests = [];
    p.on("pageerror", e => warnings.push(e.message));
    p.on("console", m => { if (m.type() === "warning") warnings.push(m.text()); });
    p.on("request", r => requests.push(r.url()));
    await p.goto(url + "/?release=belaya-test#13/54.703/55.963");
    await p.waitForFunction(() => !document.querySelector('#basins option[value="sub"]').disabled);
    assert.equal(await p.locator("#reference-control").isVisible(), false);
    assert.equal(await p.locator("#audit-control").isVisible(), false);
    assert.equal(await p.locator("#scale-control").isVisible(), false);
    assert.equal(requests.some(r => /audit\.geojson|control\.json/.test(r)), false);
    assert.equal(await p.locator("#basins").inputValue(), "none");
    const names = await p.evaluate(() => {
      const field = map.style._layers["river-main-name"]._unevaluatedLayout._values["text-field"].expression;
      return [["Белая", 15], ["Дёма", 12]].map(([name,rank]) => String(
        field.evaluate({zoom:13},{properties:{name,river_index:rank}})));
    });
    assert.deepEqual(names, ["БЕЛАЯ","Дёма"]);
    const tones = await p.evaluate(() => {
      const field = map.style._layers["river-main"]._transitionablePaint._values["line-color"].value.expression;
      const tone = (zoom,rank) => {
        const c = field.evaluate({zoom},{properties:{river_index:rank}});
        return .2126*c.r + .7152*c.g + .0722*c.b;
      };
      return {stops:[6.5,7.5,8.5,9.5,10.5,11.5].map((zoom,i) =>
        [tone(zoom,14-i),tone(zoom,15-i),tone(zoom,16-i)]),
      fractional:[tone(6.5,14),tone(7,14),tone(7.5,14)],
      near:[1,4,8,9,10,15].map(rank => tone(13,rank))};
    });
    for (const [light,full,above] of tones.stops) {
      assert(light > full + 0.001 && Math.abs(full-above) < 1e-8);
    }
    const [far,middle,close] = tones.fractional;
    assert(far > middle && middle > close);
    const [r1,r4,r8,r9,r10,r15] = tones.near;
    assert(r1>r4 && r4>r8 && r8>r9 && r9>r10 && Math.abs(r10-r15) < 1e-8);
    await p.evaluate(() => map.jumpTo({center:[56.3,54.35],zoom:8}));
    await p.locator("#basins").selectOption("macro");
    await p.waitForFunction(() => map.isSourceLoaded("basins-macro"));
    assert(requests.some(r => /basins-macro-[0-9a-f]+\.png$/.test(r)));
    assert.equal(await p.locator("#basin-legend").isVisible(), true);
    assert.equal(await p.evaluate(() => !!map.getLayer("basin-sub-fill")), false);
    if (process.env.BASIN_SCREENSHOT) await p.screenshot({path:process.env.BASIN_SCREENSHOT + "-macro.png"});
    await p.locator("#basins").selectOption("sub");
    await p.waitForFunction(() => map.isSourceLoaded("basins-sub"));
    assert(requests.some(r => /basins-sub-[0-9a-f]+\.png$/.test(r)));
    assert.equal(await p.locator("#subbasin-legend").isVisible(), true);
    assert.equal(await p.evaluate(() => map.getLayoutProperty("basin-macro-fill","visibility")), "none");
    if (process.env.BASIN_SCREENSHOT) await p.screenshot({path:process.env.BASIN_SCREENSHOT + "-sub.png"});
    await p.reload();
    await p.waitForFunction(() => document.getElementById("basins").value === "sub");
    await p.locator("#basins").selectOption("none");
    assert.equal(await p.evaluate(() => map.getLayoutProperty("basin-sub-fill","visibility")), "none");
    assert.deepEqual(warnings, []);
    console.log("БЕЛАЯ vs Дёма; диагностика скрыта; переключение бассейнов и восстановление выбора — OK");
  } finally { await b.close(); }
})().catch(err => {console.error(err); process.exitCode = 1});
