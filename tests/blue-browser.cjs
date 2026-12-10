const assert = require("node:assert/strict");
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || "playwright");

// Fixture: actual coarse Belaya with the new isolated field in its tiles.
(async () => {
  const b = await chromium.launch({executablePath:process.env.CHROMIUM || undefined,
    args:["--no-sandbox","--use-gl=angle","--use-angle=swiftshader","--enable-unsafe-swiftshader"]});
  try {
    const url = process.env.PILOT_URL || "http://127.0.0.1:18769";
    const p = await b.newPage({viewport:{width:1500,height:960}});
    await p.goto(url + "/?release=" + (process.env.BLUE_RELEASE || "belaya-blue-test") + "#10/54.468/56.438");
    await p.waitForFunction(() => {
      if (typeof map === "undefined" || !map?.getLayer("river-tributaries")) return false;
      const lines = map.queryRenderedFeatures({layers:["river-main","river-tributaries"]});
      return lines.some(f => f.properties.isolated === 1) &&
        lines.some(f => f.properties.river_index === 1 && f.properties.isolated !== 1);
    });
    const rgb = await p.evaluate(() => {
      const field = map.style._layers["river-main"]._transitionablePaint._values["line-color"].value.expression;
      const color = (rank, zoom, isolated) => {
        const c = field.evaluate({zoom}, {properties:{river_index:rank,isolated}});
        return [c.r,c.g,c.b].map(n => Math.round(n*255));
      };
      return {large:color(15,6.35,0), blueFar:color(14,6.35,0), blueNear:color(9,12,0),
        small:color(1,12,0), isolated:color(1,12,1), mixed:color(14,7,0)};
    });
    assert.deepEqual(rgb.large,[0,104,127]);
    assert.deepEqual(rgb.blueFar,[0,174,255]);
    assert.deepEqual(rgb.blueNear,[0,174,255]);
    assert(rgb.small[0] > rgb.blueNear[0] && rgb.isolated[0] > rgb.small[0]);
    assert(rgb.mixed[1] > rgb.large[1] && rgb.mixed[1] < rgb.blueFar[1]);
    if (process.env.BLUE_SCREENSHOT) {
      await p.waitForTimeout(600);
      await p.screenshot({path:process.env.BLUE_SCREENSHOT});
    }
    console.log("Цвет крупных рек сохранён; точный #00AEFF, плавный зум и отдельный тон изолированных сегментов — OK");
  } finally { await b.close(); }
})().catch(err => {console.error(err); process.exitCode = 1});
