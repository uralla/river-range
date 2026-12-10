const assert = require("node:assert/strict");
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || "playwright");

// Two copies of the real Belaya case: legacy documented name and a renamed
// independent release whose basin is explicitly recorded in its manifest.
(async () => {
  const b = await chromium.launch({executablePath:process.env.CHROMIUM || undefined,
    args:["--no-sandbox","--use-gl=angle","--use-angle=swiftshader","--enable-unsafe-swiftshader"]});
  try {
    const url = process.env.PILOT_URL || "http://127.0.0.1:18769";
    const p = await b.newPage({viewport:{width:1250,height:840}});
    for (const id of ["belaya-scales-20261210-101500","belaya-metadata-test"]) {
      await p.goto(url + "/?release=" + id + "#13/54.76766/56.84088");
      const target = await p.waitForFunction(() => {
        if (typeof map === "undefined" || !map?.getLayer("river-main")) return false;
        const center = map.project([56.84088,54.76766]);
        const hits = map.queryRenderedFeatures([[center.x-5,center.y-5],[center.x+5,center.y+5]],
          {layers:["river-main"]});
        if (String(hits[0]?.properties.osm_id) !== "35156779") return false;
        const rect = document.querySelector("#map").getBoundingClientRect();
        return [rect.left+center.x,rect.top+center.y];
      });
      await p.mouse.click(...await target.jsonValue());
      const popup = p.locator(".maplibregl-popup");
      await popup.getByText("Сим", {exact:true}).waitFor();
      await popup.getByText("Ранг: 12 · Бассейн: Белая", {exact:true}).waitFor();
      await popup.getByText("Суббассейн: не вычислялся в этом выпуске", {exact:true}).waitFor();
      const f = await p.evaluate(() => {
        const c = map.project([56.84088,54.76766]);
        return map.queryRenderedFeatures([[c.x-5,c.y-5],[c.x+5,c.y+5]],{layers:["river-main"]})[0].properties;
      });
      assert.equal(f.basin_id, undefined);
    }
    console.log("Сим, OSM 35156779: бассейн Белой в новом и старом выпуске — OK");
  } finally { await b.close(); }
})().catch(err => {console.error(err); process.exitCode = 1});
