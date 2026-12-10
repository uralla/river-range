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
function rankTone(color, full) {
  return ["case", ["==", ["get","isolated"], 1], isolatedColor,
    byRank(0,"#91C9E0", 4,"#69B4D3", full-1,"#008BBF", full,color)];
}
const riverTone = byZoom(...toneStops.flatMap(([zoom,full]) => [zoom, rankTone(riverColor,full)]));
const macroTone = byZoom(...toneStops.flatMap(([zoom,full]) => [zoom,
  ["match", ["coalesce", ["get","macro_basin"], "other"],
    ...Object.entries(macro).flatMap(([key,[,color]]) => [key, rankTone(color,full)]),
    rankTone(macro.other[1],full)]
]));
const names = {river: "река", stream: "ручей", canal: "канал", ditch: "канава", drain: "дренаж"};
const checks = {confirmed_continuation: "переход между суббассейнами", mapped_headwater: "контроль истока"};
const base = new URL(".", location.href);
const absolute = path => new URL(path, base).href;
let map, current, popup;

async function json(path) {
  const response = await fetch(absolute(path), {cache: "no-cache"});
  if (!response.ok) throw new Error(`HTTP ${response.status}: ${path}`);
  return response.json();
}
function message(text) { status.textContent = text; }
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
function addPlaces(data, before, params) {
  if (!Array.isArray(data?.places) || !data.places.length) return;
  map.addImage("place-dot", placeDot(), {pixelRatio:2});
  map.addSource("places", {type:"geojson", data:{
    type:"FeatureCollection", features:data.places.map(([name, lon, lat, size, zoom, pop]) => ({
      type:"Feature", geometry:{type:"Point", coordinates:[lon,lat]},
      properties:{name, size, zoom, priority:zoom*10000000-pop}
    }))
  }});
  const bySize = (major,town,village) =>
    ["match",["get","size"],"major",major,"town",town,village];
  map.addLayer({id:placesLayer, type:"symbol", source:"places",
    filter:["<=",["get","zoom"],["zoom"]],
    layout:{"icon-image":"place-dot", "icon-size":bySize(1.05,.78,.50),
      "icon-padding":2, "text-field":["get","name"], "text-size":bySize(15,13,11),
      "text-font":["Arial","sans-serif"], "text-anchor":"left", "text-offset":[.53,0],
      "text-padding":3, "symbol-sort-key":["get","priority"]},
    paint:{"text-color":"#43342c","text-halo-color":"#f6f4ea","text-halo-width":1.4}
  }, before);
  const control = $("places-toggle");
  control.checked = params.get("places") !== "0";
  control.onchange = () => {
    map.setLayoutProperty(placesLayer, "visibility", control.checked ? "visible" : "none");
    $("places-credit").hidden = !control.checked;
  };
  control.onchange();
  $("places-control").hidden = false;
}
const basinModeLayers = {
  macro:["basin-macro-fill"],
  sub:["basin-sub-fill"]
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
function releaseBasin(meta) {
  if (meta.audit_kind !== "basin-scales") return null;
  if (["belaya","kama","ural"].includes(meta.coverage_basin)) return meta.coverage_basin;
  // Releases produced by the original basin-scales.md command were clipped
  // to the Belaya catchment, before the manifest carried coverage_basin.
  return meta.coverage_basin == null && !meta.hasBasin &&
    /^belaya-scales-\d{8}-\d{6}$/.test(meta.release) ? "belaya" : null;
}
function fit() { map.fitBounds(current.bounds, {padding: 48, maxZoom: 12, duration: 0}); }

async function start() {
  const params = new URLSearchParams(location.search);
  const showAudit = params.get("audit") === "1";
  const basinData = fetch(absolute("basin-overlay.json"), {cache:"no-cache", signal:AbortSignal.timeout(8000)})
    .then(r => r.ok ? r.json() : null).catch(() => null);
  const placeData = fetch(absolute("places.json"), {cache:"no-cache", signal:AbortSignal.timeout(8000)})
    .then(r => r.ok ? r.json() : null).catch(() => null);
  const latest = await json("current.json");
  const sourceControl = $("source");
  const selection = params.get("release");
  if (selection && !safeRelease.test(selection)) throw new Error("Недопустимый выпуск");
  const selectedSource = sources.find(entry => entry.id === params.get("source")) ||
    (selection && sources.find(entry => entry.release === selection)) || sources[0];
  const release = selection || selectedSource.release || latest.release;
  if (!safeRelease.test(release)) throw new Error("Некорректный манифест выпуска");
  current = release === latest.release ? latest : await json(`river-tiles/${release}/manifest.json`);
  if (current.release !== release) throw new Error("Некорректный манифест выпуска");
  for (const entry of sources) {
    sourceControl.add(new Option(entry.label, entry.id, false, entry === selectedSource));
  }
  sourceControl.disabled = sources.length < 2;
  const download = $("ranked-download");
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
  if (showAudit || params.has("compare")) {
    const control = $("release");
    const extra = (params.get("compare") || "").split(",").filter(id => safeRelease.test(id)).slice(0, 5);
    const recent = (latest.recent || []).filter(id => safeRelease.test(id));
    for (const id of new Set([latest.release, current.release, ...recent, ...extra])) {
      control.add(new Option(id, id, false, id === current.release));
    }
    $("release-control").hidden = false;
    control.onchange = () => {
      params.set("release", control.value);
      reload();
    };
  }
  $("all").checked = params.get("all") === "1";
  const legacyMode = params.get("basins");
  const defaultMode = current.macroBasins?.length ? "macro" : "none";
  const requestedMode = ({0:"none",1:"macro",none:"none",macro:"macro",sub:"sub"})[legacyMode] || defaultMode;
  const extent = [[current.bounds[0], current.bounds[1]], [current.bounds[2], current.bounds[3]]];
  map = new maplibregl.Map({
    container: "map", attributionControl: false, bounds: extent, fitBoundsOptions: {padding: 48, maxZoom: 12},
    minZoom: 5, maxZoom: 19, maxPitch: 0, dragRotate: false, hash: true,
    style: {version: 8, sources: {}, layers: [
      {id: "paper", type: "background", paint: {"background-color": "#ecf1e7"}}
    ]}
  });
  map.addControl(new maplibregl.NavigationControl({showCompass: false}));
  map.addControl(new maplibregl.ScaleControl({unit: "metric"}), "bottom-right");
  map.on("error", event => {
    if (event.error?.status === 404 && event.tile) return; // No river in a sparse tile.
    message("Часть карты недоступна. Попробуйте обновить страницу.");
    console.warn(event.error);
  });
  map.on("load", async () => {
    const ids = [];
    // Late-tier features are physically absent in lower-zoom tiles.
    const add = (mode, minimum) => map.addSource(mode, {
      type: "vector",
      tiles: [absolute(`river-tiles/${current.release}/{z}/{x}/{y}.mvt`)
        .replaceAll("%7B", "{").replaceAll("%7D", "}")],
      bounds: current.bounds, minzoom: minimum, maxzoom: current.maxzoom
    });
    add("normal", 5);
    // MapLibre underzooms no vector tiles. "Все ранги" instead zooms into the first
    // level where all of them exist, and holds the map there while selected.
    for (const [layer, minzoom] of Object.entries(current.layers).sort((a,b) => b[1]-a[1])) {
      const id = "river-" + layer;
      ids.push(id);
      map.addLayer({id, type:"line", source:"normal", "source-layer":layer, minzoom,
        paint: {"line-color": riverTone,
          "line-width": riverWidth,
          "line-opacity": .88}, layout: {"line-cap": "round", "line-join": "round"}});
    }
    const labelTiers = Object.entries(current.layers).sort((a,b) => a[1]-b[1]);
    for (const [layer, minzoom] of labelTiers) {
      map.addLayer({id: "river-" + layer + "-name", type:"symbol", source:"normal", "source-layer":layer,
        minzoom: Math.max(7, minzoom), filter: ["all", ["has", "name"], [">=", rank, labelMinRank]],
        layout: {"symbol-placement":"line",
          "text-field":["case", [">=", rank, 14], ["upcase", ["get","name"]], ["get","name"]],
          "text-size":riverLabelSize,
          "text-font":["sans-serif"], "symbol-spacing":400, "symbol-sort-key":["-", 0, rank]},
        paint: {"text-color":"#184655", "text-halo-color":"#ecf1e7", "text-halo-width":1.5}});
    }
    placeData.then(data => addPlaces(data, "river-" + labelTiers[0][0] + "-name", params))
      .catch(error => console.warn("Слой ориентиров недоступен", error));
    const selectBasins = $("basins");
    const options = Object.fromEntries([...selectBasins.options].map(option => [option.value, option]));
    options.macro.disabled = !current.macroBasins?.length;
    swatches([...(current.macroBasins || []), "other"]);
    $("hydro-credit").hidden = !current.macroBasins?.length;
    let basinOverlay;
    function applyMode(mode) {
      selectBasins.value = options[mode] && !options[mode].disabled ? mode : "none";
      const chosen = selectBasins.value;
      if (chosen !== "none" && basinOverlay) addBasinOverlay(basinOverlay, chosen, ids[0]);
      for (const id of ids) map.setPaintProperty(id, "line-color",
        chosen === "macro" && current.macroBasins?.length ? macroTone : riverTone);
      for (const [key, layers] of Object.entries(basinModeLayers)) {
        for (const layer of layers) if (map.getLayer(layer)) {
          map.setLayoutProperty(layer, "visibility", key === chosen ? "visible" : "none");
        }
      }
      $("basin-legend").hidden = chosen !== "macro";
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
      if (!validBasinOverlay(data)) return;
      basinOverlay = data;
      const groups = data.groups;
      options.macro.disabled = false;
      options.sub.disabled = false;
      swatches(groups);
      $("hydro-credit").hidden = false;
      applyMode(changed ? selectBasins.value : requestedMode);
    }).catch(error => console.warn("Границы бассейнов недоступны", error));
    $("all").onchange = () => map.setMinZoom($("all").checked ? 11 : 5);
    $("all").onchange();
    $("reset").onclick = () => { $("all").checked = false; $("all").onchange(); popup?.remove(); fit(); };
    let auditPoints = [];
    const auditLayer = "audit-points";
    const scaleAudit = current.audit_kind === "basin-scales";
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
    map.on("mousemove", e => {
      map.getCanvas().style.cursor = map.queryRenderedFeatures(e.point, {layers: hitLayers()}).length ? "pointer" : "";
    });
    map.on("click", e => {
      const {x,y} = e.point;
      const feature = map.queryRenderedFeatures([[x-5,y-5],[x+5,y+5]], {layers:hitLayers()})[0];
      if (!feature) return;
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
        `Ранг: ${p.river_index ?? "нет"} · Бассейн: ${basinName}`,
        `Слой: ${names[p.waterway] || p.waterway || "нет"} · OSM ID: ${p.osm_id || "нет"}`
      ];
      if (p.basin_id) lines.push(`Суббассейн: ${p.basin_id}`);
      else if (coverage) lines.push("Суббассейн: не вычислялся в этом выпуске");
      if (p.isolated === 1) lines.push("На обоих концах нет стыков в этом расчёте.");
      if (p.raw_index != null) lines.push(`Ранг до корректировок: ${p.raw_index}`);
      if (p.upstream_unique_km != null) lines.push(`Сеть выше по течению: ${p.upstream_unique_km.toFixed(3)} км`);
      if (p.length_m != null) lines.push(`Длина сегмента: ${p.length_m.toFixed(1)} м`);
      if (p.braid_id && p.braid_id !== "0") lines.push(`Группа рукавов: ${p.braid_id}`);
      if (p.rank_status) lines.push(`Диагностика: ${p.rank_status}`);
      lines.push(`${e.lngLat.lat.toFixed(5)}, ${e.lngLat.lng.toFixed(5)}`);
      show(e.lngLat, p.name || "Без названия", lines);
    });
    if (!showAudit || !current.audit_points || map.getLayer(auditLayer)) {
      message(`${selection || !selectedSource.release ? "Предпросмотр: " + current.release : selectedSource.label}${scaleAudit ? " · независимый расчёт" : current.hasBasin ? "" : " · без бассейнов"}${showAudit && current.audit_points ? " · точек проверки: " + current.audit_points : ""}`);
    }
  });
  if (!showAudit) return;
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
start().catch(error => message(`Карта не открылась: ${error.message}`));
