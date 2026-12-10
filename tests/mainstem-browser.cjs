const assert = require("node:assert/strict");
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || "playwright");

(async () => {
  const b = await chromium.launch({executablePath:process.env.CHROMIUM || undefined,
    args:["--no-sandbox","--use-gl=angle","--use-angle=swiftshader","--enable-unsafe-swiftshader"]});
  try {
    const url = process.env.PILOT_URL || "http://127.0.0.1:18769";
    const p = await b.newPage({viewport:{width:1250,height:840}});
    const errors = [];
    p.on("pageerror", e => errors.push(e.message));
    await p.goto(url + "/?release=belaya-blue-final&basins=none#13/54.546/59.035");
    await p.waitForFunction(() => {
      if (typeof map === "undefined" || !map?.getLayer("river-tributaries")) return false;
      return map.queryRenderedFeatures({layers:["river-main","river-tributaries"]})
        .some(f => String(f.properties.osm_id) === "693795864");
    });
    const check = await p.evaluate(() => {
      const inventory = map.queryRenderedFeatures({layers:["river-main","river-tributaries"]});
      const source = inventory.find(f => String(f.properties.osm_id) === "693795864");
      const layer = map.style._layers[source.layer.id];
      const width = layer._transitionablePaint._values["line-width"].value.expression;
      const paint = layer._transitionablePaint._values["line-color"].value.expression;
      const color = (expr, properties, zoom=13) => [expr.evaluate({zoom}, {properties})]
         .map(c => [c.r,c.g,c.b].map(n => Math.round(n*255)))[0];
      const nearby = {...source.properties, name:"Приток", osm_id:"0", isolated:0};
      const head = {...source.properties};
      const large = {...head, waterway:"river", river_index:15, name:"Белая"};
      const unknown = {...large, osm_id:"0", river_index:1};
      const old = {...unknown, osm_id:"693713915"};
      const other = {...unknown, name:"Приток"};
      const expression = map.style._layers["river-main"]._transitionablePaint._values["line-color"].value.expression;
      return {props:head, head:color(paint,head), nearby:color(paint,nearby),
        isolated:color(paint,{...head, isolated:1}),
        large:color(paint,large), old:color(expression,old), other:color(expression,other),
        widthHead:width.evaluate({zoom:13},{properties:head}),
        widthOther:width.evaluate({zoom:13},{properties:nearby})};
    });
    assert(check.props.river_index < 6);
    assert(check.head[1] >= 104 && check.head[1] <= 117);
    assert(check.head[1] < check.nearby[1] - 40);
    assert.deepEqual(check.isolated,[183,221,238]);
    assert.deepEqual(check.large,[0,104,127]);
    assert(check.old[1] < check.other[1] - 40);
    assert.equal(check.widthHead,check.widthOther);
    assert.deepEqual(errors,[]);
    console.log("Белая у истока темнее соседних линий того же ранга; ширина и основные цвета сохранены.");
  } finally { await b.close(); }
})().catch(err => { console.error(err); process.exitCode = 1; });
