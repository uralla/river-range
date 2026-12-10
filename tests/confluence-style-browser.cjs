const assert = require("node:assert/strict");
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || "playwright");

// Fixture: belaya-test from the real independent catchment calculation.
(async () => {
  const b = await chromium.launch({executablePath:process.env.CHROMIUM || undefined,
    args:["--no-sandbox","--use-gl=angle","--use-angle=swiftshader","--enable-unsafe-swiftshader"]});
  try {
    const url = process.env.PILOT_URL || "http://127.0.0.1:18769";
    const p = await b.newPage({viewport:{width:1500,height:1010}});
    await p.goto(url + "/?release=belaya-test#13/54.703/55.963");
    await p.waitForFunction(() => {
      if (typeof map === "undefined" || !map?.getLayer("river-main-name")) return false;
      const visible = map.queryRenderedFeatures({layers:["river-main-name"]});
      return ["Белая","Дёма","Уфа"].every(name => visible.some(f => f.properties.name === name));
    });
    const data = await p.evaluate(() => {
      const l = map.style._layers["river-main"];
      const labels = map.style._layers["river-main-name"];
      const width = l._transitionablePaint._values["line-width"].value.expression;
      const font = labels._unevaluatedLayout._values["text-size"].expression;
      const features = map.queryRenderedFeatures({layers:["river-main-name"]});
      const result = {};
      for (const f of features) {
        const {name,river_index:r} = f.properties;
        if (!["Белая","Дёма","Уфа"].includes(name)) continue;
        const metrics = {rank:r, width:width.evaluate({zoom:13},f),
          font:font.evaluate({zoom:13},f)};
        const key = name + ":" + r;
        result[key] = metrics;
      }
      return result;
    });
    const dema = data["Дёма:12"];
    const main = data["Белая:15"];
    const upstream = data["Белая:14"];
    assert(dema && main && (upstream || data["Уфа:14"]));
    assert(main.width >= dema.width * 1.7 && main.font >= dema.font * 1.45);
    if (upstream) assert(upstream.width >= dema.width * 1.4 && upstream.font >= dema.font * 1.3);
    await p.waitForTimeout(600);
    if (process.env.CONFLUENCE_SCREENSHOT) await p.screenshot({path:process.env.CONFLUENCE_SCREENSHOT});
    console.log(JSON.stringify(data));
  } finally { await b.close(); }
})().catch(err => {console.error(err); process.exitCode = 1});
