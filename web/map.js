"use strict";

const $ = id => document.getElementById(id);
const status = $("status");
const riverColor = "#00687f";
const macro = {belaya:["Белая","#176b87"], kama:["Кама","#357858"], ural:["Урал","#925e35"], other:["Прочие / не определены","#75838a"]};
// A null release follows current.json while the national dataset is not published.
const sources = [
  {id:"russia", label:"russia-latest.osm.pbf", release:null, download:null}
];
const safeRelease = /^[a-z0-9][a-z0-9-]{0,63}$/;
const rank = ["coalesce", ["to-number", ["get", "river_index"], 0], 0];
const byRank = (...stops) => ["interpolate", ["linear"], rank, ...stops];
const byZoom = (...stops) => ["interpolate", ["linear"], ["zoom"], ...stops];
// Width is in screen pixels. Coarse zooms keep a readable hierarchy without
// merging adjacent channels; close zooms increase the gaps between ranks.
const riverWidth = byZoom(
  5, byRank(0,.52, 4,.82, 9,1.30, 12,1.62, 14,2.1, 15,2.45, 18,3.0),
  8, byRank(0,.70, 4,1.08, 9,1.86, 12,2.45, 14,3.6, 15,4.35, 18,5.25),
  12, byRank(0,.93, 4,1.52, 9,2.55, 12,3.45, 14,5.25, 15,6.45, 18,7.75),
  16, byRank(0,1.15, 4,1.95, 9,3.3, 12,4.45, 14,6.85, 15,8.35, 18,9.7),
  19, byRank(0,1.42, 4,2.3, 9,3.85, 12,5.2, 14,7.95, 15,9.55, 18,10.8)
);
const riverLabelSize = byZoom(
  7, byRank(0,10, 4,10.5, 9,11.5, 12,12, 14,16, 15,18, 18,20),
  11, byRank(0,10.5, 4,11.5, 9,13, 12,14, 14,19.5, 15,22, 18,24),
  15, byRank(0,11.5, 4,13, 9,14, 12,15.5, 14,22, 15,25, 18,27),
  19, byRank(0,12.5, 4,14, 9,15, 12,17, 14,24, 15,27, 18,29)
);
const labelMinRank = ["step", ["zoom"], 9, 9, 7, 10, 5, 11, 4, 12, 3, 13, 2, 14, 0];
// Each stop specifies the first full-tone rank. MapLibre blends between stops
// at fractional zooms, so no whole rank changes color in a single frame.
const toneStops = [[6.5,15], [7.5,14], [8.5,13], [9.5,12], [10.5,11], [11.5,10]];
const isolatedColor = "#B7DDEE";
// Explicit display identities, not a promotion of every low-rank named river.
// The optional mainstem field allows future releases to supply verified links.
const stemNames = {belaya:"белая", kama:"кама", ural:"урал"};
// OSM ways matched by name and basin in the South Ural pilot. This also covers
// existing tiles without macro_basin and new releases built from the same ways.
const stemWays = [
  "27433624","27433769","27433873","27434006","27709087","27709311","27709314","27993116",
  "27993191","27993192","27993196","27993368","27993370","27993391","27993457","27993482",
  "28166924","28166934","28166935","28167605","28168117","28168264","28169087","28192651",
  "31679400","31679409","37069457","37069458","37069460","37069659","37069660","37069666",
  "37069679","37070955","37071120","49176753","49176756","81244468","103496243","119022191",
  "119022193","122651891","123284193","128160054","128160055","128971521","133299527","205758533",
  "205758534","205758535","211403727","223451399","227677339","227677340","227909036","227959045",
  "228926748","228945176","228945179","290251184","290251185","290262479","290262480","319672546",
  "319672547","328778210","369740417","371926492","371929775","373175655","373175658","417552625",
  "417552634","474345153","474345154","546873006","559731547","559731550","559731555","559768183",
  "589454194","671294690","671294693","693713915","701835959","768623236","785289382","914333990",
  "914333992","1385509508","1385509509","1385509512","1385509514","1385509515","1385509516","1385509518",
  "1456492688","1456492689","1456492690","1495780458","1495780459","68829906","403933146","27268371",
  "27268552","27270504","27270886","27270912","27271528","27271995","27272004","27272228",
  "27272525","27272542","27273268","27288404","27288596","27288602","27289038","27918197",
  "27918406","28213662","28213665","28213666","28213669","28213671","28213677","28213678",
  "28213682","28213684","28215098","28215099","28215100","28215105","28215106","28493793",
  "28494148","39370309","42443510","46725568","46725714","51350170","52075272","71881043",
  "88699103","99236697","116909394","117911675","118880968","121883616","289339948","290666318",
  "290666319","310746983","310746984","310746985","310746986","310746987","310746988","310746989",
  "310746990","310746991","310882567","310882569","310882570","310882572","310882574","310882576",
  "310882578","310882579","310882582","310882587","367801246","392770641","392770642","405891660",
  "405891667","405891670","405891674","434922519","472474028","472609087","472609090","472867907",
  "472867908","472867909","472879224","472879225","472879228","472883595","472883614","642102442",
  "685562798","685562799","695994173","738179541","738187092","738187094","738187095","738187096",
  "738201274","738201276","738201278","738201280","738449245","738449251","738472952","738472953",
  "738472954","738472955","738472960","738472961","738472963","738472964","738472966","785623542",
  "791431678","857438207","860918201","861352020","861352022","861352023","862009969","862009970",
  "904337594","955702809","955702810","955702811","1076266224","1367261875","1367261876","1367261877",
  "1367261878"
];
const stemHeadwaters = ["693795864", "785623531", "785623534"];
const stemLow = {belaya:"#287594", kama:"#477b61", ural:"#986a4e"};
function rankTone(color, full, mainstem, lowStem) {
  return ["case", ["==", ["get","isolated"], 1], isolatedColor,
    mainstem, byRank(0,lowStem, full,color),
    byRank(0,"#91C9E0", 4,"#69B4D3", full-1,"#008BBF", full,color)];
}
function lineTones(meta) {
  const group = ["coalesce", ["get","macro_basin"], releaseBasin(meta) ?? "other"];
  const name = ["downcase", ["coalesce", ["get","name"], ""]];
  const way = ["to-string", ["get","osm_id"]];
  const kind = ["get","waterway"];
  const mainstem = ["any",
    ["all", ["==", ["get","mainstem"], 1], ["in", kind, ["literal", ["river","stream"]]]],
    ["all", ["==", kind, "stream"], ["in", way, ["literal", stemHeadwaters]]],
    ["all", ["==", kind, "river"], ["any", ["in", way, ["literal", stemWays]],
      ...Object.entries(stemNames).map(([key, value]) =>
        ["all", ["==", group, key], ["==", name, value]])
    ]]
  ];
  return {
    riverTone: byZoom(...toneStops.flatMap(([zoom,full]) =>
      [zoom, rankTone(riverColor,full,mainstem,"#287594")])),
    macroTone: byZoom(...toneStops.flatMap(([zoom,full]) => [zoom,
      ["match", group, ...Object.entries(macro).flatMap(([key,[,color]]) =>
        [key, rankTone(color,full,mainstem,stemLow[key] ?? "#526e7a")]),
        rankTone(macro.other[1],full,mainstem,"#526e7a")]
    ]))
  };
}
const names = {river: "река", stream: "ручей", canal: "канал", ditch: "канава", drain: "дренаж"};
const checks = {confirmed_continuation: "переход между суббассейнами", mapped_headwater: "контроль истока"};
const base = new URL(".", location.href);
const absolute = path => new URL(path, base).href;
let map, current, popup;

// The menu uses the footprint of each catchment, including holes and islands.
// Coordinates are unwrapped relative to the camera, including across 180°.
function basinOrder(entries, camera, shapes) {
  if (!camera) return entries;
  const {lng,lat} = camera.getCenter();
  const bounds = camera.getBounds();
  const W = bounds.getWest(), E = bounds.getEast(), S = bounds.getSouth(), N = bounds.getNorth();
  const rad = Math.PI/180, cos = Math.cos(lat*rad);
  function score(b) {
    let distance = Infinity, visible = false, centered = false;
    function ring(points, shift) {
      let inside = false;
      let x = points[points.length-2]+shift, y = points[points.length-1];
      for (let i=0; i<points.length; i+=2) {
        const u = points[i]+shift, v = points[i+1];
        const dx = u-x, dy = v-y;
        if ((y>lat)!==(v>lat) && lng < x+(lat-y)*dx/dy) inside = !inside;
        if (!visible && Math.max(x,u)>=W && Math.min(x,u)<=E &&
            Math.max(y,v)>=S && Math.min(y,v)<=N) {
          // Clip the segment against the viewport, including corner crossings.
          const left = dx ? (W-x)/dx : -Infinity, right = dx ? (E-x)/dx : Infinity;
          const low = dy ? (S-y)/dy : -Infinity, high = dy ? (N-y)/dy : Infinity;
          visible = Math.max(0,Math.min(left,right),Math.min(low,high)) <=
                    Math.min(1,Math.max(left,right),Math.max(low,high));
        }
        const len = dx*dx*cos*cos + dy*dy;
        const t = len ? Math.max(0,Math.min(1,((lng-x)*dx*cos*cos+(lat-y)*dy)/len)) : 0;
        const near = y+t*dy;
        const h = Math.sin((near-lat)*rad/2)**2 +
          cos*Math.cos(near*rad)*Math.sin((x+t*dx-lng)*rad/2)**2;
        distance = Math.min(distance,h);
        x=u; y=v;
      }
      return inside;
    }
    let polygons = shapes?.[b.id];
    if (!polygons && b.bounds?.length===4) {
      const [w,s,e,n] = b.bounds;
      polygons = [[[w,s,e,s,e,n,w,n]]];
    }
    for (const polygon of polygons || []) {
      const outer = polygon[0];
      const shift = 360*Math.round((lng-outer[0])/360);
      let inside = ring(outer,shift);
      for (let i=1;i<polygon.length;i++) if (ring(polygon[i],shift)) inside=false;
      if (inside || distance<1e-22) { centered=true; break; }
    }
    return {b,group:centered ? 0 : visible ? 1 : 2,distance:centered ? 0 : distance};
  }
  return entries.map(score).sort((a,b)=>a.group-b.group || a.distance-b.distance).map(row=>row.b);
}

function decodeBasinShapes(data, release) {
  if (data.release!==release || !data.rings) return null;
  for (const polys of Object.values(data.rings)) for (const poly of polys) for (const ring of poly) {
    let x=0, y=0;
    for (let i=0;i<ring.length;i+=2) {
      x+=ring[i]; y+=ring[i+1];
      ring[i]=x/100000; ring[i+1]=y/100000;
    }
  }
  return data.rings;
}

async function json(path) {
  const response = await fetch(absolute(path), {cache: "no-cache"});
  if (!response.ok) throw new Error(`HTTP ${response.status}: ${path}`);
  return response.json();
}
function message(text) { status.textContent = text; }
// HydroBASINS terminal IDs do not carry human names. Name only verified basins.
const basinNames = new Map([["2080068680", "Бассейн Волги"]]);

let subbasinCatalog = {};
function basinLabel(mode, id) {
  id = String(id ?? "");
  const entry = mode === "sub" && subbasinCatalog[id];
  if (entry) {
    const [river, status, root, main, quality] = entry;
    const label = (name, state) => !name ? "требует проверки" :
      state === "verified" ? name : name + (state === "osm_crossing" ? " (по OSM)" : " (предварительно)");
    return {id, title: "Суббассейн · " + label(river, status),
            parent: "Основной бассейн: " + label(main, quality) + " · " + root};
  }
  return {title: mode === "macro" ? basinNames.get(id) || "Крупный бассейн" : "Суббассейн",
          id};
}

function pointDetails(title, lines) {
  const holder = document.createElement("div");
  const heading = document.createElement("strong");
  heading.textContent = title;
  holder.append(heading);
  for (const line of lines) {
    const p = document.createElement("p");
    p.textContent = line;
    holder.append(p);
  }
  return holder;
}
function show(where, title, lines) {
  popup?.remove();
  if (phone?.enabled()) return phone.details(title,lines);
  popup = new maplibregl.Popup({maxWidth: "19rem"}).setLngLat(where)
    .setDOMContent(pointDetails(title, lines)).addTo(map);
}
const scaleStatus = {
  continuous_in_coarse: "Крупный расчёт подтвердил непрерывность.",
  review_cycle_or_braid: "Требует проверки: возможная петля или рукава.",
  review_coarse_not_joined: "Требует проверки: участки не соединены.",
  review_coarse_rank_or_length_drop: "Требует проверки: падает ранг или накопленная длина.",
  no_coarse_match: "Требует проверки: нет совпадения в крупном расчёте.",
  ambiguous_coarse_match: "Требует проверки: найдено несколько совпадений."
};
function showScale(item, index) {
  const p = item.properties;
  const a = p.incoming[0], b = p.outgoing;
  const transition = (left, right) => `${left?.rank ?? "нет данных"} → ${right?.rank ?? "нет данных"}`;
  show(item.geometry.coordinates, `${index+1}. ${b.name || "Без названия"}`, [
    `По суббассейнам: ${transition(a, b)}`,
    `По крупному бассейну: ${transition(p.coarse_upstream, p.coarse_downstream)}`,
    scaleStatus[p.basin_scale_check] || "Требует проверки.",
    `OSM way: ${b.osm_way_id || "нет"} · ${item.geometry.coordinates.slice().reverse().map(v => v.toFixed(5)).join(", ")}`
  ]);
}
const placesLayer = "place-labels";
function placeDot() {
  const size = 24;
  const data = new Uint8Array(size * size * 4);
  for (let y=0; y<size; y++) for (let x=0; x<size; x++) {
    const d = Math.hypot(x - 11.5, y - 11.5);
    const color = d < 8.3 ? [82, 62, 49] : [249, 246, 235];
    const alpha = Math.min(1, Math.max(0, 10.4 - d));
    data.set([...color, Math.round(255*alpha)], (y*size+x)*4);
  }
  return {width:size, height:size, data};
}
function addPlaces(data, before, params, context) {
  if (!context && (!Array.isArray(data?.places) || !data.places.length)) return;
  map.addImage("place-dot", placeDot(), {pixelRatio:2});
  if (!context) map.addSource("places", {type:"geojson", data:{
    type:"FeatureCollection", features:data.places.map(([name, lon, lat, size, zoom, pop]) => ({
      type:"Feature", geometry:{type:"Point", coordinates:[lon,lat]},
      properties:{name, size, zoom, priority:zoom*10000000-pop}
    }))
  }});
  const bySize = (major,town,village) =>
    ["match",["get","size"],"major",major,"town",town,village];
  const levels = context ? context.placeZooms : [null];
  const layers = levels.map(zoom => zoom == null ? placesLayer : `${placesLayer}-${zoom}`);
  levels.forEach((zoom, index) => map.addLayer({
    id:layers[index], type:"symbol", source:context ? contextSource : "places",
    ...(zoom == null ? {filter:["<=",["get","zoom"],["zoom"]]} :
      {"source-layer":`p${zoom}`, minzoom:zoom}),
    layout:{"icon-image":"place-dot", "icon-size":bySize(1.05,.78,.50),
      "icon-padding":2, "text-field":["get","name"], "text-size":bySize(15,13,11),
      "text-font":["Arial","sans-serif"], "text-anchor":"left", "text-offset":[.53,0],
      "text-padding":3, "symbol-sort-key":["get","priority"]},
    paint:{"text-color":"#43342c","text-halo-color":"#f6f4ea","text-halo-width":1.4}
  }, before));
  const control = $("places-toggle");
  control.checked = params.get("places") !== "0";
  control.onchange = () => {
    for (const layer of layers) map.setLayoutProperty(layer, "visibility", control.checked ? "visible" : "none");
    $("places-credit").hidden = !control.checked;
  };
  control.onchange();
  $("places-control").hidden = false;
}
const contextSource = "qa-context";
const contextColors = ["#92b9ad","#cdbf8e","#b1a7ce","#9cb8d3","#caa3a1","#b5c78b","#d8ab82","#a4b8aa"];
function validContext(data) {
  return /^ctx-[a-z0-9]{8}$/.test(data?.release ?? "") && data.maxzoom === 8 &&
    Array.isArray(data.placeZooms) && data.placeZooms.length > 0 &&
    data.placeZooms.every(z => [5,6,7,8,9,10,11,12].includes(z)) &&
    new Set(data.placeZooms).size === data.placeZooms.length;
}
function mutedBasinColor(hex) {
  // Retain distinct hue slots in existing tiles, but let relief and rivers
  // dominate. Mix the display color toward the warm gray of the basemap.
  const neutral = [185, 181, 170];
  return "#" + neutral.map((gray, i) => {
    const channel = parseInt(hex.slice(1 + 2*i, 3 + 2*i), 16);
    return Math.round(gray + .55 * (channel - gray)).toString(16).padStart(2, "0");
  }).join("");
}
function addContextBasin(mode, before, context) {
  const palette = context.subbasinPalette;
  const contrast = mode === "sub" && Array.isArray(palette) && palette.length > 1 && palette.length <= 16 &&
    palette.every(c => typeof c === "string" && /^#[0-9a-f]{6}$/i.test(c)) &&
    Number.isFinite(context.subbasinOpacity) && context.subbasinOpacity > 0 && context.subbasinOpacity <= 1;
  const colors = contrast ? palette.map(mutedBasinColor) : contextColors;
  const [id, border] = basinModeLayers[mode];
  const stroke = mode === "macro" ? "#527e70" : "#6f7d8b";
  if (map.getLayer(id)) return;
  map.addLayer({id, type:"fill", source:contextSource, "source-layer":mode,
    minzoom:mode === "macro" ? 5 : 6,
    paint:{"fill-color":["match",["get","tone"], ...colors.flatMap((c,i) => [i,c]), "#92b9ad"],
      "fill-outline-color":context.seamBorders ?
        ["case", ["==", ["get","seam"], 1], "rgba(0,0,0,0)", stroke] : stroke,
      "fill-opacity":mode === "macro" ? .40 : (contrast ? Math.min(context.subbasinOpacity, .33) : .34)}}, before);
  if (context.seamBorders) {
    map.addLayer({id:border, type:"line", source:contextSource, "source-layer":mode+"_border",
      minzoom:mode === "macro" ? 5 : 6,
      paint:{"line-color":stroke, "line-width":1, "line-opacity":mode === "macro" ? .40 : .33}}, before);
  }
}
const basinModeLayers = {
  macro:["basin-macro-fill","basin-macro-border"],
  sub:["basin-sub-fill","basin-sub-border"]
};
function swatches(groups) {
  const legend = $("basin-legend");
  legend.replaceChildren();
  for (const key of ["belaya", "kama", "ural", "other"]) {
    if (!groups.includes(key)) continue;
    const item = document.createElement("span");
    const swatch = document.createElement("i");
    swatch.style.backgroundColor = macro[key][1];
    item.append(swatch, macro[key][0]);
    legend.append(item);
  }
}
function validBasinOverlay(data) {
  return Array.isArray(data?.groups) && Array.isArray(data.coordinates) &&
    ["macro","sub"].every(mode => new RegExp(`^basins-${mode}-[0-9a-f]{16}[.]png$`).test(data.images?.[mode]));
}
function addBasinOverlay(data, mode, before) {
  const [layer] = basinModeLayers[mode];
  const source = `basins-${mode}`;
  if (map.getLayer(layer)) return;
  map.addSource(source, {type:"image", url:absolute(data.images[mode]), coordinates:data.coordinates});
  map.addLayer({id:layer, type:"raster", source,
    paint:{"raster-opacity":mode === "macro" ? .19 : .38, "raster-fade-duration":0}}, before);
}
const reliefLayer = "map-relief";
const reliefAccent = "map-relief-accent";
const reliefStart = 8;
function validRelief(data) {
  return typeof data?.image === "string" && /^inzer-relief-[a-f0-9]{16}\.png$/.test(data.image) &&
    Array.isArray(data.coordinates) && data.coordinates.length === 4 &&
    data.coordinates.every(point => Array.isArray(point) && point.length === 2 &&
      point.every(Number.isFinite) && Math.abs(point[0]) <= 180 && Math.abs(point[1]) <= 85.05);
}
function validReliefTiles(data) {
  const b = data?.bounds;
  return typeof data?.release === "string" && safeRelease.test(data.release) &&
    ["webp", "png"].includes(data.format ?? "png") &&
    Number.isInteger(data.minzoom) && Number.isInteger(data.maxzoom) &&
    data.minzoom >= 0 && data.minzoom <= data.maxzoom && data.maxzoom <= 18 &&
    (b == null || (Array.isArray(b) && b.length === 4 && b.every(Number.isFinite) &&
      b[0] >= -180 && b[2] <= 180 && b[0] < b[2] &&
      b[1] >= -85.051129 && b[3] <= 85.051129 && b[1] < b[3]));
}
async function optionalRelief(path) {
  try {
    const response = await fetch(absolute(path), {cache:"no-cache", signal:AbortSignal.timeout(8000)});
    return response.ok ? await response.json() : null;
  } catch { return null; }
}
async function addRelief(before) {
  const data = await optionalRelief("relief-tiles.json");
  const national = validReliefTiles(data);
  const relief = national ? data : await optionalRelief("relief.json");
  if (!(national || validRelief(relief))) return;

  const start = national ? Math.max(reliefStart, relief.minzoom) : reliefStart;
  const full = start + 1.3;
  const credit = $("relief-credit");
  let image;
  let ready = false;
  const toggle = $("relief-toggle");
  const syncCredit = () => { credit.hidden = !ready || toggle?.checked === false || map.getZoom() <= start; };
  async function addSource() {
    try {
      if (national) {
        const tiles = absolute(`relief-tiles/${relief.release}/{z}/{x}/{y}.${relief.format ?? "png"}`)
          .replaceAll("%7B", "{").replaceAll("%7D", "}");
        map.addSource(reliefLayer, {type:"raster", tiles:[tiles], tileSize:256,
          minzoom:relief.minzoom, maxzoom:relief.maxzoom, ...(relief.bounds ? {bounds:relief.bounds} : {})});
      } else {
        const response = await fetch(absolute(relief.image), {signal:AbortSignal.timeout(8000)});
        if (!response.ok) throw new Error(`HTTP ${response.status}`);
        const blob = await response.blob();
        const bitmap = await createImageBitmap(blob);
        bitmap.close();
        image = URL.createObjectURL(blob);
        map.addSource(reliefLayer, {type:"image", url:image, coordinates:relief.coordinates});
      }
      const below = map.getStyle().layers.find(layer =>
        layer.id === before || Object.values(basinModeLayers).flat().includes(layer.id))?.id;
      // Reuse the same decoded tiles: a second pass strengthens the alpha without regenerating the DEM.
      for (const [id, strength] of [[reliefLayer,1],[reliefAccent,.62]]) {
        map.addLayer({id, type:"raster", source:reliefLayer, minzoom:start,
          paint:{"raster-opacity":["interpolate",["linear"],["zoom"],start,0,full,strength],
            "raster-fade-duration":0}}, below ?? before);
      }
      const link = credit.querySelector("a");
      link.textContent = typeof relief.credit === "string" ? relief.credit.slice(0, 100) : "Источник DEM";
      link.href = absolute(national ? `relief-tiles/${relief.release}/credit.txt` : "relief-credit.txt");
      ready = true;
      if (toggle) {
        $("phone-relief").hidden = false;
        toggle.onchange = () => {
          for (const id of [reliefLayer,reliefAccent]) map.setLayoutProperty(id,"visibility",toggle.checked ? "visible" : "none");
          syncCredit();
        };
      }
      map.on("zoom", syncCredit);
      syncCredit();
    } catch (error) {
      if (map.getLayer(reliefAccent)) map.removeLayer(reliefAccent);
      if (map.getLayer(reliefLayer)) map.removeLayer(reliefLayer);
      if (map.getSource(reliefLayer)) map.removeSource(reliefLayer);
      if (image) URL.revokeObjectURL(image);
      console.warn("Рельеф недоступен", error);
    }
  }
  if (national || map.getZoom() >= start) {
    await addSource();
  } else {
    const onZoom = () => {
      if (map.getZoom() < start) return;
      map.off("zoom", onZoom);
      void addSource();
    };
    map.on("zoom", onZoom);
  }
}
function releaseBasin(meta) {
  if (meta.audit_kind !== "basin-scales") return null;
  if (["belaya","kama","ural"].includes(meta.coverage_basin)) return meta.coverage_basin;
  // Releases produced by the original basin-scales.md command were clipped
  // to the Belaya catchment, before the manifest carried coverage_basin.
  return meta.coverage_basin == null && !meta.hasBasin &&
    /^belaya-scales-\d{8}-\d{6}$/.test(meta.release) ? "belaya" : null;
}
function fit() { map.fitBounds(current.viewBounds || current.bounds, {padding: 48, maxZoom: 12, duration: 0}); }

async function start() {
  const params = new URLSearchParams(location.search);
  const initialHash = location.hash;
  let showAudit = params.get("audit") === "1";
  const latest = await json("current.json");
  const national = Array.isArray(latest.basins);
  const basinData = national ? Promise.resolve(null) : fetch(absolute("basin-overlay.json"), {cache:"no-cache", signal:AbortSignal.timeout(8000)})
    .then(r => r.ok ? r.json() : null).catch(() => null);
  const placeData = national ? Promise.resolve(null) : fetch(absolute("places.json"), {cache:"no-cache", signal:AbortSignal.timeout(8000)})
    .then(r => r.ok ? r.json() : null).catch(() => null);
  const sourceControl = $("source");
  const selection = national ? null : params.get("release");
  if (selection && !safeRelease.test(selection)) throw new Error("Недопустимый выпуск");
  const selectedSource = sources.find(entry => entry.id === params.get("source")) ||
    (selection && sources.find(entry => entry.release === selection)) || sources[0];
  const release = selection || selectedSource.release || latest.release;
  if (!safeRelease.test(release)) throw new Error("Некорректный манифест выпуска");
  current = release === latest.release ? latest : await json(`river-tiles/${release}/manifest.json`);
  if (current.release !== release) throw new Error("Некорректный манифест выпуска");
  if (current.subbasinCatalog) {
    subbasinCatalog = await json(`river-tiles/${release}/subbasins.json`).catch(error => {
      console.warn("Справочник суббассейнов недоступен", error);
      return {};
    });
  }
  showAudit ||= current.audit_kind === "rank-comparison";
  const context = (!national || current.hasContext) && (current.audit_kind === "rank-comparison" || current.basin_clip || (current.progressive_ranks && latest.audit_kind === "rank-comparison")) ?
    await fetch(absolute("qa-context.json"), {cache:"no-cache", signal:AbortSignal.timeout(3500)})
      .then(r => r.ok ? r.json() : null).then(d => validContext(d) ? d : null).catch(() => null) : null;
  const version = $("osm-version");
  if (version) {
    const date = current.osm_snapshot?.date;
    if (typeof date === "string" && /^[0-9]{4}-[0-9]{2}-[0-9]{2}$/.test(date)) {
      const time = document.createElement("time");
      time.dateTime = date;
      time.textContent = date.split("-").reverse().join(".");
      const range = current.osm_snapshot_range;
      const endDate = Array.isArray(range) ? String(range[1] || "").slice(0, 10) : "";
      const parts = [time];
      if (endDate !== date && /^[0-9]{4}-[0-9]{2}-[0-9]{2}$/.test(endDate)) {
        const end = document.createElement("time");
        end.dateTime = endDate;
        end.textContent = endDate.split("-").reverse().join(".");
        parts.push(" – ", end);
      }
      if (current.survey_preview) parts.push(" · контрольный выпуск");
      if (national) version.replaceChildren(...parts);
      else version.replaceChildren("Версия данных OSM: ", ...parts);
    } else {
      version.textContent = "Версия данных OSM: дата не подтверждена";
    }
    version.hidden = false;
  }
  for (const entry of sources) {
    sourceControl.add(new Option(entry.label, entry.id, false, entry === selectedSource));
  }
  sourceControl.disabled = sources.length < 2;
  const download = $("ranked-download");
  const minimumZoom = current.minzoom ?? 5;
  const chosen = national && current.basins.find(b => b.id === params.get("basin"));
  const forBasin = filter => chosen ?
    ["all", ["==", ["to-string", ["get", "basin_id"]], chosen.id], filter] : filter;
  if (national) {
    $("source-control").hidden = true;
    $("hydro-credit").hidden = false;
    $("catchment-control").hidden = false;
    const select = $("catchment");
    const sorted = [...current.basins].sort((a,b) => a.name.localeCompare(b.name, "ru"));
    let shapes = null;
    json("basin-overlay.json").then(data => {
      shapes = decodeBasinShapes(data,release);
    }).catch(() => {}); // The catalog bounds work offline too.
    const ordered = () => basinOrder(sorted,map,shapes);
    phone?.basins(ordered,chosen);
    const options = new Map();
    for (const basin of sorted) {
      const option = new Option(basin.name + " · " + basin.id, basin.id, false, basin === chosen);
      options.set(basin.id,option);
      select.add(option);
    }
    const allOption = select.options[0];
    let lastOrder = "";
    function reorder() {
      const list = ordered();
      const key = list.map(b=>b.id).join(",");
      if (key===lastOrder) return;
      lastOrder = key;
      const previous = select.value;
      select.replaceChildren(allOption,...list.map(b=>options.get(b.id)));
      select.value = previous;
    }
    select.addEventListener("pointerdown",reorder);
    select.addEventListener("keydown",event => {
      if (["Enter"," ","F4","ArrowDown","ArrowUp"].includes(event.key)) reorder();
    });
    if (chosen) current.bounds = chosen.bounds;
    if (!chosen || /^[0-9]+$/.test(chosen.id)) {
      const file = chosen ? chosen.id : "all";
      const href = absolute(`downloads/${release}/${file}.gpkg`);
      const label = chosen ? "Скачать GPKG" : "Скачать все бассейны";
      download.textContent = label;
      function enable(bytes) {
        const unit = bytes >= 2**30 ? "ГиБ" : "МиБ";
        const size = (bytes / (unit === "ГиБ" ? 2**30 : 2**20)).toLocaleString("ru-RU", {maximumFractionDigits:2});
        download.textContent = label + (bytes > 0 ? " · " + size + " " + unit : "");
        download.href = href;
        download.download = chosen ? file + ".gpkg" : release + "-all.gpkg";
        download.setAttribute("aria-label",download.textContent + (chosen ? " · " + chosen.name : " · GPKG"));
        download.removeAttribute("aria-disabled");
      }
      if (chosen) enable(0);
      fetch(href, {method:"HEAD", cache:"no-store", signal:AbortSignal.timeout(15000)})
        .then(response => {
          const bytes = Number(response.headers.get("Content-Length"));
          if (!response.ok || !(bytes > 0)) throw new Error("GPKG");
          enable(bytes);
        }).catch(() => {
          if (!chosen) download.textContent = "Общий GPKG пока недоступен";
        });
    }
    select.onchange = () => {
      if (select.value) params.set("basin", select.value); else params.delete("basin");
      for (const key of ["release","compare","source","all"]) params.delete(key);
      location.assign(location.pathname + "?" + params.toString());
    };
  }
  // Do not offer the currently selected archive when viewing a historic build.
  if (!selection && selectedSource.release &&
      /^downloads\/[a-zA-Z0-9][a-zA-Z0-9._-]*\.gpkg$/.test(selectedSource.download ?? "")) {
    download.href = absolute(selectedSource.download);
    download.download = "";
    download.removeAttribute("aria-disabled");
  }
  function reload() {
    if ($("all").checked) params.set("all", "1"); else params.delete("all");
    params.set("basins", $("basins").value);
    if (!$("places-control").hidden) {
      if ($("places-toggle").checked) params.delete("places"); else params.set("places", "0");
    }
    location.search = params.toString();
  }
  sourceControl.onchange = () => {
    params.set("source", sourceControl.value);
    params.delete("release");
    params.delete("compare");
    reload();
  };
  // Keep selection of previous builds on explicit QA links, not in the main UI.
  if (!national && (showAudit || params.has("compare"))) {
    const control = $("release");
    const extra = (params.get("compare") || "").split(",").filter(id => safeRelease.test(id)).slice(0, 5);
    const recent = (latest.recent || []).filter(id => safeRelease.test(id));
    for (const id of new Set([latest.release, current.release, ...recent, ...extra])) {
      const caption = current.audit_kind === "rank-comparison" ? ({fine:"Суббассейны L08",coarse:"Крупные бассейны"})[id] : null;
      const trialName = ({"volga-base":"Волга · до опыта","volga-channels":"Волга · разделение рукавов"})[id];
      control.add(new Option(caption || trialName || id, id, false, id === current.release));
    }
    $("release-control").hidden = false;
    control.onchange = () => {
      params.set("release", control.value);
      reload();
    };
  }
  $("all").checked = params.get("all") === "1";
  const legacyMode = params.get("basins");
  const defaultMode = context || current.macroBasins?.length ? "macro" : "none";
  const requestedMode = ({0:"none",1:"macro",none:"none",macro:"macro",sub:"sub"})[legacyMode] || defaultMode;
  // Keep the Pacific edge of Russia next to Chukotka on the wrapped map.
  if (national && !chosen && current.bounds[2] - current.bounds[0] > 300) {
    current.viewBounds = [18, current.bounds[1], 192, current.bounds[3]];
  }
  const extent = current.viewBounds || current.bounds;
  map = new maplibregl.Map({
    transformRequest: (url, kind) => {
      if (kind === "Tile" && /\/river-tiles\/[a-z0-9-]+\/5\/\d+\/\d+\.mvt$/.test(url)) {
        return {url: url + "?v=z5-primary-3"};
      }
      return {url};
    },
    container: "map", attributionControl: false, bounds: extent, fitBoundsOptions: {padding: 48, maxZoom: 12},
    minZoom: minimumZoom, maxZoom: 19, maxPitch: 0, dragRotate: false, hash: true,
    style: {version: 8, sources: {}, layers: [
      {id: "paper", type: "background", paint: {"background-color": "#ecf1e7"}}
    ]}
  });
  map.addControl(new maplibregl.NavigationControl({showCompass: false}));
  map.addControl(new maplibregl.ScaleControl({unit: "metric"}), "bottom-right");
  map.on("error", event => {
    if (event.sourceId === reliefLayer || event.source?.id === reliefLayer ||
        event.error?.url?.includes("/relief-tiles/")) return; // Optional sparse relief.
    if (event.error?.status === 404 && event.tile) return; // No river in a sparse tile.
    message("Часть карты недоступна. Попробуйте обновить страницу.");
    console.warn(event.error);
  });
  map.on("load", async () => {
    const {riverTone, macroTone} = lineTones(current);
    const ids = [];
    // Late-tier features are physically absent in lower-zoom tiles.
    const add = (mode, minimum) => map.addSource(mode, {
      type: "vector",
      tiles: [absolute(`river-tiles/${current.release}/{z}/{x}/{y}.mvt`)
        .replaceAll("%7B", "{").replaceAll("%7D", "}")],
      bounds: current.bounds, minzoom: minimum, maxzoom: current.maxzoom
    });
    add("normal", minimumZoom);
    // MapLibre underzooms no vector tiles. "Все ранги" instead zooms into the first
    // level where all of them exist, and holds the map there while selected.
    for (const [layer, minzoom] of Object.entries(current.layers).sort((a,b) => b[1]-a[1])) {
      const id = "river-" + layer;
      const intermittent = ["==", ["get", "intermittent"], "yes"];
      for (const dashed of [false, true]) {
        const lineId = dashed ? id + "-intermittent" : id;
        ids.push(lineId);
        map.addLayer({id:lineId, type:"line", source:"normal", "source-layer":layer, minzoom,
          filter: forBasin(dashed ? intermittent : ["!", intermittent]),
          paint: {"line-color": riverTone, "line-width": riverWidth, "line-opacity": .88,
            ...(dashed ? {"line-dasharray": [3, 2.5]} : {})},
          layout: {"line-cap": dashed ? "butt" : "round", "line-join": "round"}});
      }
    }
    const labelTiers = Object.entries(current.layers).sort((a,b) => a[1]-b[1]);
    for (const [layer, minzoom] of labelTiers) {
      map.addLayer({id: "river-" + layer + "-name", type:"symbol", source:"normal", "source-layer":layer,
        minzoom: Math.max(7, minzoom), filter: forBasin(["all", ["has", "name"], [">=", rank, labelMinRank]]),
        layout: {"symbol-placement":"line",
          "text-field":["case", [">=", rank, 14], ["upcase", ["get","name"]], ["get","name"]],
          "text-size":riverLabelSize,
          "text-font":["sans-serif"], "symbol-spacing":400, "symbol-sort-key":["-", 0, rank]},
        paint: {"text-color":"#184655", "text-halo-color":"#ecf1e7", "text-halo-width":1.5}});
    }
    const beforeLabels = "river-" + labelTiers[0][0] + "-name";
    if (context) {
      map.addSource(contextSource, {type:"vector", minzoom:5, maxzoom:context.maxzoom,
        tiles:[absolute(`${context.release}/{z}/{x}/{y}.mvt`)
          .replaceAll("%7B","{").replaceAll("%7D","}")]});
      addPlaces(null, beforeLabels, params, context);
    } else {
      placeData.then(data => addPlaces(data, beforeLabels, params))
        .catch(error => console.warn("Слой ориентиров недоступен", error));
    }
    let belowWater = ids[0];
    if (current.waterbody_count && belowWater) {
      const source = "connected-waterbodies";
      map.addSource(source, {type:"geojson",
        data:absolute(`river-tiles/${current.release}/waterbodies.geojson`)});
      map.addLayer({id:source + "-fill", type:"fill", source,
        paint:{"fill-color":"#86bfd1","fill-opacity":0.55}}, belowWater);
      map.addLayer({id:source + "-shore", type:"line", source,
        paint:{"line-color":"#4d899d","line-opacity":0.78,"line-width":0.9}}, belowWater);
      belowWater = source + "-fill";
    }
    if (!national || current.hasRelief) void addRelief(belowWater);
    const selectBasins = $("basins");
    const options = Object.fromEntries([...selectBasins.options].map(option => [option.value, option]));
    options.macro.disabled = !context && !current.macroBasins?.length;
    options.sub.disabled = !context;
    if (context) $("basin-legend-title").textContent = "Крупные водосборы: объединены по общему выходу.";
    else swatches([...(current.macroBasins || []), "other"]);
    $("hydro-credit").hidden = !national && !context && !current.macroBasins?.length;
    let basinOverlay;
    function applyMode(mode) {
      selectBasins.value = options[mode] && !options[mode].disabled ? mode : "none";
      const chosen = selectBasins.value;
      if (chosen !== "none") {
        if (context) addContextBasin(chosen, belowWater, context);
        else if (basinOverlay) addBasinOverlay(basinOverlay, chosen, belowWater);
      }
      for (const id of ids) map.setPaintProperty(id, "line-color",
        chosen === "macro" && !context && current.macroBasins?.length ? macroTone : riverTone);
      for (const [key, layers] of Object.entries(basinModeLayers)) {
        for (const layer of layers) if (map.getLayer(layer)) {
          map.setLayoutProperty(layer, "visibility", key === chosen ? "visible" : "none");
        }
      }
      $("basin-legend").hidden = chosen !== "macro" || Boolean(context);
      if (context) $("basin-legend-title").hidden = chosen !== "macro";
      $("subbasin-legend").hidden = chosen !== "sub";
    }
    let changed = false;
    selectBasins.onchange = () => {
      changed = true;
      applyMode(selectBasins.value);
      params.set("basins", selectBasins.value);
      const url = new URL(location.href);
      url.searchParams.set("basins", selectBasins.value);
      history.replaceState(history.state, "", url);
    };
    applyMode(requestedMode);
    basinData.then(data => {
      if (context || !validBasinOverlay(data)) return;
      basinOverlay = data;
      const groups = data.groups;
      options.macro.disabled = false;
      options.sub.disabled = false;
      swatches(groups);
      $("hydro-credit").hidden = false;
      applyMode(changed ? selectBasins.value : requestedMode);
    }).catch(error => console.warn("Границы бассейнов недоступны", error));
    $("all").onchange = () => map.setMinZoom($("all").checked ? 11 : minimumZoom);
    $("all").onchange();
    $("reset").onclick = () => { $("all").checked = false; $("all").onchange(); popup?.remove(); fit(); };
    let auditPoints = [];
    const auditLayer = "audit-points";
    const scaleAudit = ["basin-scales", "rank-comparison"].includes(current.audit_kind);
    const rankComparison = current.audit_kind === "rank-comparison";
    if (showAudit && current.audit_points > 0) {
      try {
        const data = await json(`river-tiles/${current.release}/audit.geojson`);
        auditPoints = data.features;
        $("audit-control").hidden = false;
        map.addSource("audit", {type:"geojson", data:{
          type:"FeatureCollection", features:auditPoints.map((f, index) => ({
            type: "Feature", geometry:f.geometry,
            properties:{index, evidence:f.properties.evidence || "",
              scaleStatus:f.properties.basin_scale_check || ""}
          }))
        }});
        map.addLayer({id:auditLayer, type:"circle", source:"audit", minzoom:6,
          paint:{"circle-radius":["interpolate",["linear"],["zoom"],6,3,11,5,15,7],
            "circle-color":scaleAudit ?
              ["match",["get","scaleStatus"],"continuous_in_coarse","#11685d","#b7520a"] :
              ["case",["in",["get","evidence"],["literal",["same_directed_osm_way","same_directed_osm_way_latent"]]],"#8653a3","#b7520a"],
            "circle-stroke-color":"#fff", "circle-stroke-width":1.2}});
        if (scaleAudit) {
          $("scale-control").hidden = false;
          $("scale-legend").hidden = false;
          const select = $("scale-checks");
          auditPoints.forEach(({properties:p}, i) => select.add(new Option(
            `${i+1}. ${p.outgoing.name || "Без названия"}${p.basin_scale_check === "continuous_in_coarse" ? "" : " · проверить"}`, i)));
          select.onchange = () => {
            if (select.value === "") return;
            const index = Number(select.value);
            const item = auditPoints[index];
            $("audit").checked = true;
            $("audit").onchange();
            map.jumpTo({center:item.geometry.coordinates, zoom:13});
            showScale(item, index);
          };
          if (rankComparison && !initialHash && auditPoints.length) {
            select.value = "0";
            // Toggle handler is installed below before opening the first point.
            setTimeout(() => select.onchange(), 0);
          }
        }
        $("audit").onchange = () => {
          map.setLayoutProperty(auditLayer, "visibility", $("audit").checked ? "visible" : "none");
          popup?.remove();
        };
        $("audit").onchange();
      } catch (error) {
        $("audit-control").hidden = true;
        message("Выпуск открыт, но точки проверки не загрузились.");
        console.warn(error);
      }
    }
    const hitLayers = () => $("audit").checked && map.getLayer(auditLayer) ? [auditLayer, ...ids] : ids;
    function basinAt(point) {
      const layer = basinModeLayers[selectBasins.value]?.[0];
      if (!context || !layer || !map.getLayer(layer)) return null;
      const item = map.queryRenderedFeatures(point, {layers:[layer]})[0];
      if (!item) return null;
      return basinLabel(selectBasins.value, item.properties.id);
    }
    map.on("mousemove", e => {
      map.getCanvas().style.cursor = map.queryRenderedFeatures(e.point, {layers: hitLayers()}).length ||
        basinAt(e.point) ? "pointer" : "";
    });
    map.on("click", e => {
      const {x,y} = e.point;
      let feature;
      for (const r of phone?.enabled() ? [2,6,12,18] : [5]) {
        feature = map.queryRenderedFeatures([[x-r,y-r],[x+r,y+r]], {layers:hitLayers()})[0];
        if (feature) break;
      }
      const basin = basinAt(e.point);
      if (!feature) {
        phone?.close();
        if (basin) show(e.lngLat, basin.title, [
          ...(basin.parent ? [basin.parent] : []),
          ...(basin.id ? [`HydroBASINS ID: ${basin.id}`] : []),
          `${e.lngLat.lat.toFixed(5)}, ${e.lngLat.lng.toFixed(5)}`
        ]);
        return;
      }
      if (feature.layer.id === auditLayer) {
        const index = Number(feature.properties.index);
        const item = auditPoints[index];
        if (!item) return;
        if (scaleAudit) {
          $("scale-checks").value = String(index);
          showScale(item, index);
          return;
        }
        const p = item.properties;
        const line = edge => `${edge.name || "Без названия"}: ранг ${edge.rank ?? "нет"}, ${edge.network_km == null ? "длина не указана" : Number(edge.network_km).toFixed(2) + " км сети"} · OSM ${edge.osm_way_id || "нет"}`;
        const incoming = Array.isArray(p.incoming) ? p.incoming : [];
        show(item.geometry.coordinates, "Расхождение в исходном расчёте", [
          ...incoming.map(edge => "Вход: " + line(edge)),
          ...(p.outgoing ? ["Выход: " + line(p.outgoing)] : []),
          String(p.evidence).startsWith("same_directed_osm_way") ? "Направление подтверждено исходной линией OSM." : "Требует проверки.",
          ...(p.kind === "cross_basin_latent_reset" ? ["Исходно ранг одинаков с обеих сторон: предыдущий разрыв уже сбросил накопление."] : []),
          "Текущий ранг можно проверить по самой линии, отключив точки."
        ]);
        return;
      }
      const p = feature.properties;
      const coverage = releaseBasin(current);
      const group = p.macro_basin || coverage;
      const basinName = group ? macro[group]?.[0] || "не определён" : "не определён";
      const lines = [
        `Ранг: ${p.river_index ?? "нет"}${context ? "" : " · Бассейн: " + basinName}`,
        `Слой: ${names[p.waterway] || p.waterway || "нет"} · OSM ID: ${p.osm_id || "нет"}`
      ];
      if (p.intermittent === "yes") lines.push("Пересыхающий водоток");
      if (basin) {
        lines.push(basin.title + " · " + basin.id);
        if (basin.parent) lines.push(basin.parent);
      }
      if (p.basin_id) lines.push(`${context ? "ID водосбора в расчёте" : "Суббассейн"}: ${p.basin_id}`);
      else if (coverage) lines.push("Суббассейн: не вычислялся в этом выпуске");
      if (p.isolated === 1) lines.push("На обоих концах нет стыков в этом расчёте.");
      if (p.progressive_status === "progressive") {
        lines.push(`Ранг целого участка в исходном выпуске: ${p.baseline_rank}`);
      } else {
        if (p.raw_index != null) lines.push(`Ранг до корректировок: ${p.raw_index}`);
        if (p.progressive_status === "topology_review") lines.push("Стык, цикл или рукав. Показан ранг целого участка.");
        if (p.progressive_status === "unavailable") lines.push("Не хватает надёжных данных для деления по порогам.");
      }
      if (p.upstream_unique_km != null) lines.push(`Сеть выше по течению: ${p.upstream_unique_km.toFixed(3)} км`);
      if (p.length_m != null) lines.push(`Длина сегмента: ${p.length_m.toFixed(1)} м`);
      if (p.fork_baseline_rank != null) lines.push(`До опыта: ${p.fork_baseline_rank} (исходный ${p.fork_baseline_raw})`);
      if (p.channel_class) lines.push(`Опыт: ${p.channel_class}`);
      if (p.braid_id && p.braid_id !== "0") lines.push(`Группа рукавов: ${p.braid_id}`);
      if (p.rank_status) lines.push(`Диагностика: ${p.rank_status}`);
      lines.push(`${e.lngLat.lat.toFixed(5)}, ${e.lngLat.lng.toFixed(5)}`);
      show(e.lngLat, p.name || "Без названия", lines);
    });
    if (!showAudit || !current.audit_points || map.getLayer(auditLayer)) {
      if (national) message(chosen ? chosen.name + " · " + chosen.id : "Водосборов на карте — " + current.basins.length);
      else message(`${selection || !selectedSource.release ? "Предпросмотр: " + current.release : selectedSource.label}${current.progressive_ranks ? " · ранг по длине" : scaleAudit ? " · независимый расчёт" : current.hasBasin ? "" : " · без бассейнов"}${showAudit && current.audit_points ? " · точек проверки: " + current.audit_points : ""}`);
    }
  });
  if (!showAudit || current.audit_kind === "rank-comparison") return;
  try {
    const reference = await json("control.json");
    const points = reference.rivers.flatMap(river => river.checks.map((point, i, all) =>
      ({...point, label: river.name + (all.length > 1 ? ` · ${i+1}` : "")})));
    points.forEach((point,i) => $("checks").add(new Option(point.label, i)));
    $("reference-control").hidden = points.length === 0;
    $("checks").onchange = () => {
      if ($("checks").value === "") return;
      const point = points[Number($("checks").value)];
      map.jumpTo({center:point.coordinates, zoom:13});
      const old = point.baseline || {};
      show(point.coordinates, point.label, [
        checks[point.kind] || point.kind, `Участок OSM: ${point.osm_way_id}`,
        point.expected_start_rank !== undefined ? `Ожидаемый ранг у истока: ${point.expected_start_rank}. Старый: ${old.rank ?? "нет"}.` :
          `Старый расчёт выше и ниже по течению: ${old.rank_before} → ${old.rank_after}.`
      ]);
    };
  } catch (error) { console.warn(error); $("checks").disabled = true; }
}
// Move the existing controls, preserving selections and listeners on rotation.
const compactView = matchMedia("(max-width:760px), (max-width:1024px) and (max-height:520px) and (pointer:coarse)");
function phoneUI() {
  const sheet = $("sheet");
  if (!sheet) return null;
  const search = $("basin-search"), results = $("basin-results"), handle = $("sheet-handle");
  const targets = [
    ["phone-layers", [$("basins").parentElement, $("places-control"), $("all").parentElement, $("audit-control")]],
    ["phone-options", ["source-control","release-control","reference-control","scale-control"].map($)],
    ["phone-download", [$("ranked-download")]], ["phone-info", [document.querySelector("main aside")]],
    ["phone-tasks", [$("tasks-open")]]
  ];
  const origins = new Map();
  for (const [, nodes] of targets) for (const node of nodes) {
    const marker = document.createComment("desktop control");
    node.before(marker);
    origins.set(node, marker);
  }
  const enabled = () => document.body.classList.contains("mobile");
  const close = () => { if (sheet.open) sheet.close(); };
  function layout() {
    close();
    popup?.remove();
    document.body.classList.toggle("mobile", compactView.matches);
    for (const [id,nodes] of targets) for (const node of nodes) {
      if (enabled()) $(id).append(node); else origins.get(node).after(node);
    }
    requestAnimationFrame(() => map?.resize());
  }
  layout();
  compactView.addEventListener("change", layout);
  const scroll = $("sheet-scroll");
  function keyboard() {
    const v = window.visualViewport;
    if (v) sheet.style.setProperty("--keyboard", Math.max(0,innerHeight-v.height-v.offsetTop)+"px");
  }
  window.visualViewport?.addEventListener("resize", keyboard);
  window.visualViewport?.addEventListener("scroll", keyboard);
  function open(section, title) {
    close();
    const card = section === "details";
    sheet.classList.toggle("compact",card);
    sheet.classList.toggle("search-open",section === "find");
    $("sheet-title").textContent = title;
    for (const el of scroll.children) el.hidden = el.id !== "phone-" + section;
    handle.setAttribute("aria-label",card ? "Развернуть карточку" : "Закрыть панель");
    handle.setAttribute("aria-expanded",String(!card));
    keyboard();
    if (card) sheet.show(); else sheet.showModal();
    scroll.scrollTop = 0;
  }
  function expand(value) {
    sheet.classList.toggle("compact",!value);
    handle.setAttribute("aria-expanded",String(value));
    handle.setAttribute("aria-label",value ? "Свернуть карточку" : "Развернуть карточку");
    $("more-details").textContent = value ? "Свернуть" : "Подробнее";
    scroll.scrollTop = 0;
  }
  function details(title, lines) {
    const body = $("phone-details");
    body.replaceChildren();
    for (const line of lines) {
      const row = document.createElement("p");
      row.textContent = line;
      body.append(row);
    }
    const more = document.createElement("button");
    more.id = "more-details";
    more.onclick = () => expand(sheet.classList.contains("compact"));
    body.append(more);
    open("details",title);
    expand(false);
  }
  handle.onclick = () => $("phone-details").hidden ? close() : expand(sheet.classList.contains("compact"));
  const head = sheet.querySelector(".sheet-head");
  let drag;
  head.onpointerdown = e => {
    if (!e.isPrimary || e.target === $("sheet-close")) return;
    drag = e.clientY;
    e.target.setPointerCapture(e.pointerId);
  };
  head.onpointercancel = () => {drag = undefined;};
  head.onpointerup = e => {
    if (drag === undefined) return;
    const dy = e.clientY - drag;
    drag = undefined;
    if (Math.abs(dy) < 38) return;
    // Suppress the synthetic click following a touch drag.
    head.addEventListener("click", ev => ev.stopPropagation(), {capture:true,once:true,signal:AbortSignal.timeout(350)});
    if (dy > 0) close();
    else if (!$("phone-details").hidden) expand(true);
  };
  $("sheet-close").onclick = close;
  sheet.onclick = e => {
    const r = sheet.getBoundingClientRect();
    if (e.target === sheet && (e.clientY < r.top || e.clientX > r.right || e.clientX < r.left)) close();
  };
  $("open-menu").onclick = () => {
    $("phone-about").textContent = $("osm-version").hidden ? "" : "OSM · " + $("osm-version").textContent;
    $("menu-search").hidden = $("open-search").disabled;
    open("menu","Ранжирование рек");
  };
  $("menu-info").onclick = $("open-info").onclick = () => open("info","Легенда и источники");
  $("menu-layers").onclick = $("open-layers").onclick = () => open("layers","Слои карты");
  $("phone-fit").onclick = () => { close(); $("reset").click(); };
  $("tasks-open").addEventListener("click",close,true);
  function basins(ordered, chosen) {
    $("phone-selection").textContent = chosen?.name || "Все бассейны";
    $("open-search").disabled = false;
    const normalize = value => value.toLocaleLowerCase("ru").replaceAll("ё","е").trim();
    let items = [];
    function render() {
      const term = normalize(search.value);
      const matches = term ? items.filter(b => b.key.includes(term)) : items;
      results.replaceChildren();
      function option(name,id) {
        const button = document.createElement("button");
        button.textContent = name;
        button.dataset.id = id;
        const code = document.createElement("small");
        code.textContent = id;
        button.append(code);
        if (id === (chosen?.id || "")) button.setAttribute("aria-current","true");
        results.append(button);
      }
      option("Все бассейны","");
      let next = 0;
      function batch() {
        for (const b of matches.slice(next,next+50)) option(b.name,b.id);
        next += 50;
        if (next < matches.length) {
          const more = document.createElement("button");
          more.textContent = "Показать ещё · осталось " + (matches.length-next);
          more.onclick = () => { more.remove(); batch(); };
          results.append(more);
        }
      }
      batch();
      if (!matches.length) results.append("Нет совпадений");
      scroll.scrollTop = 0;
    }
    results.onclick = e => {
      const button = e.target.closest("button[data-id]");
      if (!button) return;
      close();
      const select = $("catchment");
      if (select.value === button.dataset.id) return;
      select.value = button.dataset.id;
      select.dispatchEvent(new Event("change"));
    };
    search.oninput = render;
    $("menu-search").onclick = $("open-search").onclick = () => {
      items = ordered().map(b => ({...b, key:normalize(b.name+" "+b.id)}));
      search.value = "";
      render();
      open("find","Бассейны");
      search.focus({preventScroll:true});
    };
    if (chosen) $("ranked-download").setAttribute("aria-label","Скачать GPKG · " + chosen.name);
  }
  return {enabled, details, basins, close};
}
const phone = phoneUI();

start().catch(error => {
  message(`Карта не открылась: ${error.message}`);
  if ($("phone-alert")) {
    $("phone-alert").textContent = status.textContent;
    $("phone-alert").hidden = false;
  }
});
