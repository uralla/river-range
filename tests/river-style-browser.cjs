const assert = require("node:assert/strict");
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || "playwright");

// Fixture: active "fixture" built from tests/pilot.geojson.
(async () => {
  const b = await chromium.launch({executablePath:process.env.CHROMIUM || undefined,
    args:["--no-sandbox","--use-gl=angle","--use-angle=swiftshader","--enable-unsafe-swiftshader"]});
  try {
    const url = process.env.PILOT_URL || "http://127.0.0.1:18769";
    const p = await b.newPage({viewport:{width:1150,height:840}});
    const warnings = [];
    p.on("pageerror", e => warnings.push(e.message));
    p.on("console", m => { if (m.type() === "warning") warnings.push(m.text()); });
    await p.goto(url + "/?places=0#8/54.48/56.6");
    const names = ["river-main-name", "river-tributaries-name"];
    const rendered = (args) => typeof map !== "undefined" && map && args.layers.every(id => map.getLayer(id)) && map.queryRenderedFeatures({layers:args.layers})
      .some(f => f.properties.name === args.name);
    await p.waitForFunction(rendered, {layers:names, name:"Белая"});
    const at8 = await p.evaluate(layers => map.queryRenderedFeatures({layers}).map(f => f.properties.name), names);
    assert.deepEqual([...new Set(at8)], ["Белая"]);

    const measured = await p.evaluate(() => {
      const l = map.style._layers["river-main"];
      const labels = map.style._layers["river-main-name"];
      const width = l._transitionablePaint._values["line-width"].value.expression;
      const font = labels._unevaluatedLayout._values["text-size"].expression;
      return [5,8,11,14,18].map(zoom => {
        const get = (expr,r) => expr.evaluate({zoom}, {properties:{river_index:r}});
        return [get(width,1), get(width,9), get(font,9)];
      });
    });
    for (let i=1; i<measured.length; i++) {
      const [small, large, font] = measured[i];
      const [lastSmall, lastLarge, lastFont] = measured[i-1];
      assert(small > lastSmall && large > lastLarge && large-small > lastLarge-lastSmall);
      assert(font >= lastFont);
    }

    for (const [zoom, center, name] of [
      [11,[56.75,54.6],"Приток"],
      [14,[56.425,54.64],"Ручей"]
    ]) {
      await p.evaluate(v => map.jumpTo(v), {zoom,center});
      await p.waitForFunction(rendered, {layers:names,name});
    }
    assert.deepEqual(warnings, []);
    console.log("Ранги разведены по толщине с зумом; подписи: Белая z8, приток z11, ручей z14 — OK");
  } finally { await b.close(); }
})().catch(err => {console.error(err); process.exitCode = 1});
