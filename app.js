/* Kitsap Housing Tracker — map + list of housing projects from data/projects.json */
const DEFAULT_AREA = "Silverdale UGA";
const SINGLE_KINDS = new Set(["House", "ADU", "Manufactured home", "House + ADU"]);
const STAGE_ORDER = ["applied", "approved", "construction", "complete", "stalled"];

const state = {
  data: null, stages: {}, active: new Set(STAGE_ORDER),
  q: "", since: new URLSearchParams(location.search).get("since") || "", area: DEFAULT_AREA, kind: "", sort: "units", singles: false, inview: false,
  selected: null,
};
const $ = (id) => document.getElementById(id);
const fmt = (n) => (n == null ? "?" : n.toLocaleString());
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const stageLabel = (p) => p.stage === "stalled" && p.stalledFrom ? `Stalled after ${p.stalledFrom === "applied" ? "applying" : "approval"}` : state.stages[p.stage].label;

// Light or dark follows the visitor's system setting. Light stage colors come from
// data/projects.json; these brighter ones stay visible on the dark page and basemap.
const darkQuery = matchMedia("(prefers-color-scheme: dark)");
const DARK_STAGE = { applied: "#e3b04b", approved: "#e8743f", construction: "#ab8ee6", complete: "#5fa8f0", stalled: "#8f8a82" };
const stageColor = (s) => (darkQuery.matches && DARK_STAGE[s.id]) || s.color;
const basemap = () => `https://tiles.openfreemap.org/styles/${darkQuery.matches ? "dark" : "positron"}`;
const setStageVars = () => state.data.stages.forEach((s) => document.documentElement.style.setProperty(`--stage-${s.id}`, stageColor(s)));

const map = new maplibregl.Map({
  container: "map",
  style: basemap(),
  center: [-122.69, 47.655], zoom: 12.3,
  attributionControl: { compact: true },
});
map.addControl(new maplibregl.NavigationControl({ showCompass: false }), "top-right");
map.addControl(new maplibregl.GeolocateControl({}), "top-right");

Promise.all([
  fetch("data/projects.json").then((r) => r.json()),
  fetch("data/city_limits.geojson").then((r) => r.json()),
  new Promise((res) => map.on("load", res)),
]).then(([data, cities]) => init(data, cities));

function init(data, cities) {
  state.data = data;
  data.stages.forEach((s) => (state.stages[s.id] = s));
  setStageVars();
  $("built").textContent = `Updated ${new Date(data.builtAt).toLocaleDateString()}`;

  const areas = [...new Set(data.projects.map((p) => p.area).filter(Boolean))].sort((a, b) =>
    (b.includes("UGA") - a.includes("UGA")) || a.localeCompare(b));
  $("area").innerHTML += areas.map((a) => `<option ${a === state.area ? "selected" : ""}>${esc(a)}</option>`).join("");
  const years = [...new Set(data.projects.map((p) => (p.firstFiled || "").slice(0, 4)).filter((y) => y >= "2021"))].sort().reverse();
  $("since").innerHTML += years.map((y) => `<option value="${y}">Jan 1, ${y}</option>`).join("");
  $("since").value = state.since;
  if ($("since").value !== state.since) state.since = "";
  $("since").addEventListener("change", (e) => {
    state.since = e.target.value;
    const u = new URL(location.href);
    state.since ? u.searchParams.set("since", state.since) : u.searchParams.delete("since");
    history.replaceState(null, "", u);
    render();
  });
  const kinds = [...new Set(data.projects.map((p) => p.kind))].sort();
  $("kind").innerHTML += kinds.map((k) => `<option>${esc(k)}</option>`).join("");

  $("legend").innerHTML = data.stages.map((s) =>
    `<button type="button" data-stage="${s.id}" aria-pressed="true"><span class="dot" style="background:var(--stage-${s.id});color:var(--stage-${s.id})"></span>${esc(s.label)}</button>`).join("");
  $("legend").addEventListener("click", (e) => {
    const b = e.target.closest("button"); if (!b) return;
    const id = b.dataset.stage;
    state.active.has(id) ? state.active.delete(id) : state.active.add(id);
    b.setAttribute("aria-pressed", state.active.has(id));
    render();
  });

  addMapLayers(cities);
  // Changing the basemap drops our layers, so add them again once the new style loads.
  darkQuery.addEventListener("change", () => {
    setStageVars();
    map.once("style.load", () => {
      if (map.getSource("projects")) return; // toggled twice before the style loaded
      addMapLayers(cities);
      render();
      if (state.selected) map.setFeatureState({ source: "projects", id: state.selected }, { sel: true });
    });
    map.setStyle(basemap(), { diff: false });
  });

  const pop = new maplibregl.Popup({ closeButton: false, closeOnClick: false, offset: 8 });
  map.on("mousemove", "projects", (e) => {
    map.getCanvas().style.cursor = "pointer";
    const p = byId(e.features[0].properties.id);
    pop.setLngLat([p.lng, p.lat]).setHTML(`<b>${esc(p.name)}</b>${fmt(p.units)} homes · ${esc(stageLabel(p))}<br>${esc(p.address || p.area)}`).addTo(map);
  });
  map.on("mouseleave", "projects", () => { map.getCanvas().style.cursor = ""; pop.remove(); });
  map.on("click", "projects", (e) => select(e.features[0].properties.id));
  map.on("moveend", () => state.inview && renderList(filtered()));

  for (const [id, key, ev] of [["search", "q", "input"], ["area", "area", "change"], ["kind", "kind", "change"], ["sort", "sort", "change"]])
    $(id).addEventListener(ev, (e) => { state[key] = e.target.value; render(); if (key === "area") fitArea(); });
  for (const id of ["singles", "inview"])
    $(id).addEventListener("change", (e) => { state[id] = e.target.checked; render(); });

  const fromHash = decodeURIComponent(location.hash.slice(1));
  render();
  if (fromHash && byId(fromHash)) select(fromHash); else fitArea();
}

function addMapLayers(cities) {
  const dark = darkQuery.matches;
  // Cities run their own permit systems: shade them as "not yet tracked".
  map.addSource("cities", { type: "geojson", data: cities });
  const PARTIAL = { Poulsbo: "land-use cases only" }; // cities with some coverage
  cities.features.forEach((f) => (f.properties.note = PARTIAL[f.properties.name] || "not yet tracked"));
  map.addLayer({ id: "cities-fill", type: "fill", source: "cities",
    paint: { "fill-color": "#9aa3ad", "fill-opacity": ["case", ["==", ["get", "note"], "not yet tracked"], 0.18, 0.05] } });
  map.addLayer({ id: "cities-line", type: "line", source: "cities", paint: { "line-color": "#7d8792", "line-width": 1, "line-dasharray": [3, 2] } });
  const labels = [["Bremerton", -122.655, 47.567], ["Poulsbo", -122.643, 47.737], ["Port Orchard", -122.637, 47.527], ["Bainbridge Island", -122.53, 47.645]];
  map.addSource("city-labels", { type: "geojson", data: { type: "FeatureCollection", features: labels.map(([name, x, y]) =>
    ({ type: "Feature", properties: { name, note: PARTIAL[name] || "not yet tracked" }, geometry: { type: "Point", coordinates: [x, y] } })) } });
  map.addLayer({ id: "cities-label", type: "symbol", source: "city-labels",
    layout: { "text-field": ["concat", ["get", "name"], "\n(", ["get", "note"], ")"], "text-size": 11, "text-font": ["Noto Sans Italic"] },
    paint: { "text-color": dark ? "#a2a8af" : "#6b7480", "text-halo-color": dark ? "#0f1113" : "#fff", "text-halo-width": 1.2 } });

  map.addSource("projects", { type: "geojson", data: { type: "FeatureCollection", features: [] }, promoteId: "id" });
  const color = ["match", ["get", "stage"], ...state.data.stages.flatMap((s) => [s.id, stageColor(s)]), "#999"];
  // Circle area grows with homes: radius ~ sqrt(units). Scales with zoom.
  const base = ["case", ["==", ["get", "units"], 0], 6, ["+", 3, ["*", 1.6, ["sqrt", ["get", "units"]]]]];
  const radius = ["interpolate", ["linear"], ["zoom"], 9, ["*", 0.45, base], 12, base, 15, ["*", 1.8, base]];
  map.addLayer({ id: "projects", type: "circle", source: "projects",
    paint: {
      "circle-radius": radius,
      "circle-color": color,
      "circle-opacity": ["case", ["==", ["get", "units"], 0], 0, 0.78],
      "circle-stroke-color": ["case", ["==", ["get", "units"], 0], color, "#fff"],
      "circle-stroke-width": ["case", ["boolean", ["feature-state", "sel"], false], 3, ["==", ["get", "units"], 0], 2, 1],
    } });
}

const byId = (id) => state.data.projects.find((p) => p.id === id);

// "Active since" control: cutoff date (YYYY-MM-DD), or null for all data.
function sinceDate() {
  const s = state.since;
  if (!s) return null;
  if (/^\d{4}$/.test(s)) return `${s}-01-01`;
  const d = new Date(); d.setMonth(d.getMonth() - parseInt(s, 10));
  return d.toISOString().slice(0, 10);
}
// Short phrase for the chosen period, e.g. "since Jan 2024" / "in the last 12 months".
function periodPhrase(ps) {
  const s = state.since;
  if (!s) {
    const first = ps.map((p) => p.firstFiled).filter(Boolean).sort()[0];
    return first ? `since ${first.slice(0, 4)}` : "";
  }
  if (/^\d{4}$/.test(s)) return `since Jan ${s}`;
  return `in the last ${s === "12m" ? "12 months" : "2 years"}`;
}
// A project counts as active since the cutoff unless it was already finished
// (completed earlier) or had gone quiet (stalled with no activity since then).
function activeSince(p, cutoff) {
  if (!cutoff) return true;
  if (p.stage === "complete") return (p.completed || p.lastActivity || "") >= cutoff;
  if (p.stage === "stalled") return (p.lastActivity || "") >= cutoff;
  return true; // applied, approved, under construction: still in progress today
}

function filtered() {
  const q = state.q.trim().toLowerCase();
  const cutoff = sinceDate();
  return state.data.projects.filter((p) =>
    state.active.has(p.stage) &&
    activeSince(p, cutoff) &&
    (!state.area || p.area === state.area) &&
    (!state.kind || p.kind === state.kind) &&
    (state.singles || !SINGLE_KINDS.has(p.kind)) &&
    (!q || [p.name, p.address, p.description, p.applicant, ...p.permits.map((x) => x.number)].join(" ").toLowerCase().includes(q)));
}

function render() {
  const ps = filtered();
  map.getSource("projects")?.setData({ type: "FeatureCollection", features: ps
    .slice().sort((a, b) => (b.units || 0) - (a.units || 0)) // big circles underneath
    .map((p) => ({ type: "Feature", geometry: { type: "Point", coordinates: [p.lng, p.lat] },
      properties: { id: p.id, stage: p.stage, units: p.units || 0 } })) });
  renderStats(ps);
  renderList(ps);
}

function renderStats(ps) {
  const by = {}; let total = 0;
  for (const p of ps) { by[p.stage] = (by[p.stage] || 0) + (p.units || 0); total += p.units || 0; }
  const pipeline = (by.applied || 0) + (by.approved || 0);
  $("stats").innerHTML =
    `<div class="stat"><b>${fmt(total)}</b><span>homes ${state.since ? "active " : ""}${esc(periodPhrase(ps))} · ${fmt(ps.length)} project${ps.length === 1 ? "" : "s"}</span></div>` +
    `<div class="stat"><b>${fmt(pipeline)}</b><span>in permit pipeline</span></div>` +
    STAGE_ORDER.filter((s) => s !== "applied" && s !== "approved").map((s) =>
      `<div class="stat"><b>${fmt(by[s] || 0)}</b><span><i class="dot" style="background:var(--stage-${s})"></i>${
        esc(s === "complete" && state.since ? `Completed ${periodPhrase(ps)}` : state.stages[s].label)}</span></div>`).join("");
}

function renderList(ps) {
  if (state.inview) { const b = map.getBounds(); ps = ps.filter((p) => b.contains([p.lng, p.lat])); }
  const rank = Object.fromEntries(STAGE_ORDER.map((s, i) => [s, i]));
  const sorters = {
    units: (a, b) => (b.units || 0) - (a.units || 0),
    recent: (a, b) => (b.lastActivity || "").localeCompare(a.lastActivity || ""),
    stage: (a, b) => (rank[b.stage] % 4) - (rank[a.stage] % 4) || (b.units || 0) - (a.units || 0),
    filed: (a, b) => (b.firstFiled || "").localeCompare(a.firstFiled || ""),
    name: (a, b) => a.name.localeCompare(b.name),
  };
  ps = ps.slice().sort(sorters[state.sort]);
  const shown = ps.slice(0, 400);
  $("list").innerHTML = `<div class="count">${fmt(ps.length)} projects${ps.length > shown.length ? ` (showing ${shown.length})` : ""}</div>` +
    shown.map((p) => `<div class="item" tabindex="0" data-id="${esc(p.id)}">
      <span class="dot" style="background:var(--stage-${p.stage})"></span>
      <div><h3>${esc(p.name)}</h3><p>${esc(p.kind)} · ${esc(stageLabel(p))}${p.review ? " · <b title='Status unclear'>⚑ check</b>" : ""}${p.address ? " · " + esc(p.address) : ""}</p></div>
      <div class="units">${fmt(p.units)}<small>homes</small></div></div>`).join("");
}

$("list").addEventListener("click", (e) => { const it = e.target.closest(".item"); if (it) select(it.dataset.id); });
$("list").addEventListener("keydown", (e) => { const it = e.target.closest(".item"); if (it && e.key === "Enter") select(it.dataset.id); });

function select(id) {
  if (state.selected) map.setFeatureState({ source: "projects", id: state.selected }, { sel: false });
  const p = byId(id); state.selected = id;
  map.setFeatureState({ source: "projects", id }, { sel: true });
  history.replaceState(null, "", "#" + encodeURIComponent(id));
  map.flyTo({ center: [p.lng, p.lat], zoom: Math.max(map.getZoom(), 14.5) });
  const s = state.stages[p.stage];
  const d = $("detail");
  d.innerHTML = `<button class="back" type="button">← Back to list</button>
    <h2>${esc(p.name)}</h2>
    <span class="pill" style="background:var(--stage-${s.id})">${esc(stageLabel(p))}</span>
    <dl>
      <dt>Homes</dt><dd>${p.units == null ? "Unknown" : fmt(p.units)}</dd>
      <dt>Type</dt><dd>${esc(p.kind)}</dd>
      ${p.address ? `<dt>Address</dt><dd>${esc(p.address)}</dd>` : ""}
      <dt>Area</dt><dd>${esc(p.area)}</dd>
      ${p.zone ? `<dt>Zoning</dt><dd>${esc(p.zoneName || p.zone)} (${esc(p.zone)})</dd>` : ""}
      ${p.applicant ? `<dt>Applicant</dt><dd>${esc(p.applicant)}</dd>` : ""}
      ${p.cityStep ? `<dt>City says</dt><dd>${esc(p.cityStep)}</dd>` : ""}
      <dt>First filed</dt><dd>${esc(p.firstFiled || "—")}</dd>
      <dt>Last activity</dt><dd>${esc(p.lastActivity || "—")}</dd>
    </dl>
    ${p.review ? `<p class="flag review"><b>Status unclear.</b> ${esc(p.review)} Check the SmartGov record, then confirm in <code>data/overrides.json</code>.</p>` : ""}
    ${p.overridden ? `<p class="flag override"><b>Hand-corrected</b> (${esc(p.overridden.join(", "))})${p.verified ? ` · verified ${esc(p.verified)}` : ""}${p.note ? `: ${esc(p.note)}` : ""}${p.sourceUrl ? ` <a href="${esc(p.sourceUrl)}" target="_blank" rel="noopener">Source</a>` : ""}</p>` : ""}
    <p class="desc">${esc(p.description)}</p>
    <h4>Permits (${p.permits.length})</h4>
    ${p.permits.slice(0, 60).map((x) => `<div class="permit">
      <b>${esc(x.number)}</b> · ${esc(x.type)}<br>
      <span class="meta">${esc(x.status)}${x.units ? ` · ${x.units} home${x.units > 1 ? "s" : ""}` : ""} · filed ${esc(x.submitted || "?")}${x.issued ? ` · issued ${esc(x.issued)}` : ""}${x.finaled ? ` · finaled ${esc(x.finaled)}` : ""}${x.tco && !x.finaled ? ` · occupancy (TCO) ${esc(x.tco)}` : ""}</span>
      ${x.description && x.description !== p.description ? `<br>${esc(x.description)}` : ""}
      <br>${x.url ? `<a href="${esc(x.url)}" target="_blank" rel="noopener">SmartGov record</a>` : ""}${!x.url && p.area === "City of Poulsbo" ? `<a href="https://ci-poulsbo-wa.smartgovcommunity.com/ApplicationPublic/ApplicationHome" target="_blank" rel="noopener">Search ${esc(x.number)} in Poulsbo SmartGov</a>` : ""}${x.noa ? ` · <a href="${esc(x.noa)}" target="_blank" rel="noopener">Notice of application</a>` : ""}
    </div>`).join("")}
    ${p.permits.length > 60 ? `<p class="meta">…and ${p.permits.length - 60} more</p>` : ""}
    <p class="meta" style="font-size:12px;color:var(--muted)">Source: ${esc(p.source)}. Stages are inferred from permit status; home counts from permit records or application text.</p>`;
  d.hidden = false; $("list").hidden = true;
  d.querySelector(".back").onclick = closeDetail;
  d.scrollTop = 0;
}

function closeDetail() {
  if (state.selected) map.setFeatureState({ source: "projects", id: state.selected }, { sel: false });
  state.selected = null; history.replaceState(null, "", location.pathname);
  $("detail").hidden = true; $("list").hidden = false;
}

function fitArea() {
  const ps = filtered(); if (!ps.length) return;
  const b = new maplibregl.LngLatBounds();
  ps.forEach((p) => b.extend([p.lng, p.lat]));
  map.fitBounds(b, { padding: 50, maxZoom: 14, duration: 600 });
}

document.addEventListener("keydown", (e) => { if (e.key === "Escape" && state.selected) closeDetail(); });
