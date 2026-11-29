/* Fleetrune live operations UI. Plain JS, no build step. */
(() => {
  "use strict";

  const $ = (id) => document.getElementById(id);
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const num = (v, d = 0) => (Number.isFinite(Number(v)) ? Number(v) : d);
  const fmtMs = (ms) => (ms == null ? "–" : ms < 1000 ? `${Math.round(ms)} ms` : `${(ms / 1000).toFixed(1)} s`);
  const fmtDur = (s) => {
    if (s == null) return "–";
    s = Math.max(0, Math.round(s));
    if (s < 3600) { const m = Math.floor(s / 60), r = s % 60; return m ? `${m}m ${String(r).padStart(2, "0")}s` : `${r}s`; }
    const units = [["y", 31_557_600], ["mo", 2_629_800], ["w", 604_800], ["d", 86_400], ["h", 3_600], ["m", 60]];
    const i = units.findIndex(([, n]) => s >= n);
    const [u1, n1] = units[i], [u2, n2] = units[i + 1];
    const a = Math.floor(s / n1), b = Math.floor((s - a * n1) / n2);
    return b ? `${a}${u1} ${u2 === "m" ? String(b).padStart(2, "0") : b}${u2}` : `${a}${u1}`;
  };
  const clock = (ts) => (ts ? new Date(ts).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" }) : "");
  const human = (t) => { const s = String(t || "").replace(/_/g, " "); return s.charAt(0).toUpperCase() + s.slice(1); };
  const reduceMotion = matchMedia("(prefers-reduced-motion: reduce)").matches;
  const EASE = "cubic-bezier(.2, .8, .2, 1)";

  const SCEN = {
    overheat: "Engine overheat", compound: "Overheat, driver ignores", oil_leak: "Oil leak", ev_thermal: "EV battery heat",
    low_energy: "EV low charge", harsh_driver: "Harsh driving", school_speeding: "School-zone speeding",
    no_entry_breach: "Truck enters no-entry zone",
  };
  const GROUPS = [
    ["Vehicle health", "health", ["overheat", "compound", "oil_leak", "ev_thermal", "low_energy"]],
    ["Driving", "driving", ["harsh_driver"]],
    ["Rules and zones", "rules", ["school_speeding", "no_entry_breach"]],
  ];
  const HEALTH = ["engine_thermal", "oil", "ev_battery", "electrical"];
  const STAGE_LABEL = {
    "fr-sim": "Simulator", "fr-normalise": "Normalise", "fr-enricher": "Enricher", "fr-geofence": "Geofence",
    "fr-router": "Router", "fr-thermal": "Threshold rule", "fr-merge": "Merge", "fr-incidents": "Incident engine",
    "fr-dash": "Dashboard",
  };
  const STALE_MS = 30 * 60_000;
  const SIGNAL_LABEL = { coolant_c: "Engine coolant", oil_bar: "Oil pressure", pack_c: "Battery pack", energy_pct: "Charge" };
  const sigLabel = (s) => SIGNAL_LABEL[s] || human(s);

  const state = { vehicles: new Map(), incidents: new Map(), dispatch: [], kpi: {}, skew: 0, token: null, booted: false, pipeline: [], zones: [], trend: [] };
  const FAMILY_GROUP = { engine_thermal: "health", oil: "health", ev_battery: "health", electrical: "health", energy: "energy", driving: "driving", compliance: "rules" };
  const FAMILY_TONE = { health: "--brake", energy: "--ev", driving: "--amber", rules: "--school" };
  const DEFAULTS = { scope: "active", sev: "all", family: "all", vehicle: null, fstatus: "all", ftype: "all", fzone: "all", fsort: "status", tab: "incidents" };
  const filters = { ...DEFAULTS };
  try { Object.assign(filters, JSON.parse(localStorage.getItem("fr-filters") || "{}"), { vehicle: null }); } catch (_) { /* storage blocked */ }
  const saveFilters = () => { try { localStorage.setItem("fr-filters", JSON.stringify({ ...filters, vehicle: null })); } catch (_) { /* storage blocked */ } };
  const filtered = () => filters.sev !== "all" || filters.family !== "all" || !!filters.vehicle;
  try { localStorage.removeItem("fr-token"); } catch (_) { /* storage blocked */ }
  const pending = [];
  let reelOn = false;
  const now = () => Date.now() + state.skew;
  const isOpen = (i) => ["open", "escalated"].includes(i.status);
  const isLive = (i) => isOpen(i) && now() - (i.updated_ts || 0) < STALE_MS;
  const viewT = (fn) => { const t = document.startViewTransition(fn); t.ready?.catch(() => {}); t.finished?.catch(() => {}); t.updateCallbackDone?.catch(() => {}); return t; };
  const css = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();

  // ------------------------------------------------------------------ theme + map
  const theme = () => document.documentElement.dataset.theme || "dark";
  const map = L.map("map", { zoomControl: true, preferCanvas: true }).setView([12.97, 77.6], 11);
  L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
    maxZoom: 19, className: "base-tiles",
    attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors',
  }).addTo(map);
  const markers = new Map();
  const overlays = [];
  let palette = {};
  const readPalette = () => {
    palette = { ok: css("--ok"), go: css("--go"), sky: css("--sky"), rose: css("--rose"), coolant: css("--coolant"), school: css("--school"), warn: css("--amber"), crit: css("--brake"), ev: css("--ev"), night: css("--night"),
      panel: css("--panel"), route: css("--route"), haze: css("--haze") };
  };
  readPalette();

  const systemTheme = () => (matchMedia("(prefers-color-scheme: light)").matches ? "light" : "dark");
  const themePref = () => document.documentElement.dataset.pref || "system";
  function applyTheme(t) {
    document.documentElement.dataset.theme = t;
    readPalette();
    for (const o of overlays) o.layer.setStyle(o.style());
    drawVehicles(true);
  }
  function markPref(pref) {
    document.querySelectorAll("#theme [data-pref]").forEach((b) => {
      const on = b.dataset.pref === pref;
      b.setAttribute("aria-checked", on ? "true" : "false");
      b.tabIndex = on ? 0 : -1;
    });
  }
  function setPref(pref) {
    document.documentElement.dataset.pref = pref;
    try { localStorage.setItem("fr-theme", pref); } catch (_) { /* storage blocked */ }
    markPref(pref);
    const next = pref === "system" ? systemTheme() : pref;
    if (next === theme()) return;
    if (document.startViewTransition && !reduceMotion && !printing) viewT(() => applyTheme(next));
    else applyTheme(next);
  }
  markPref(themePref());
  document.querySelectorAll("#theme [data-pref]").forEach((b) => { b.onclick = () => setPref(b.dataset.pref); });
  $("theme").addEventListener("keydown", (e) => {
    if (!["ArrowLeft", "ArrowRight"].includes(e.key)) return;
    const order = ["system", "light", "dark"];
    const k = (order.indexOf(themePref()) + (e.key === "ArrowRight" ? 1 : 2)) % 3;
    setPref(order[k]);
    $("theme").querySelector(`[data-pref="${order[k]}"]`).focus();
  });
  let printing = false;
  matchMedia("(prefers-color-scheme: light)").addEventListener("change", () => {
    if (!printing && themePref() === "system") setPref("system");
  });
  window.addEventListener("beforeprint", () => { printing = true; });
  window.addEventListener("afterprint", () => {
    printing = false;
    const want = themePref() === "system" ? systemTheme() : themePref();
    if (want !== theme()) applyTheme(want);
  });

  function vehicleStatus(v) {
    let worst = 0;
    for (const inc of state.incidents.values()) {
      if (inc.vehicle_id !== v.vehicle_id || !isLive(inc)) continue;
      worst = Math.max(worst, inc.severity_level || 2);
    }
    if (worst >= 3) return "crit";
    if (worst >= 2 || (v.health_score ?? 100) < 70) return "warn";
    return "ok";
  }

  function popupHtml(v) {
    const ev = v.powertrain === "EV";
    const rows = [
      ["Vehicle", `${v.vehicle_id}, ${ev ? "EV van" : "diesel truck"}`], ["Driver", v.driver_id],
      ["Speed", `${num(v.speed_kmh).toFixed(0)} km/h`],
      ev ? ["Battery pack", `${num(v.pack_c).toFixed(1)} °C`] : ["Coolant", `${num(v.coolant_c).toFixed(1)} °C`],
      ev ? ["Charge", `${num(v.energy_pct).toFixed(0)}%, about ${num(v.range_km).toFixed(0)} km left`] : ["Oil pressure", `${num(v.oil_bar).toFixed(2)} bar`],
      ["Health", `${num(v.health_score).toFixed(0)} of 100`], ["Driver score", num(v.driver_score).toFixed(0)],
    ];
    if (v.forecast_ttt_s > 0) rows.push(["Forecast", `${sigLabel(v.forecast_signal)} limit in ${fmtDur(v.forecast_ttt_s)}`]);
    if (v.dtc) rows.push(["Fault code", v.dtc]);
    return `<table class="vtip">${rows.map(([k, val]) => `<tr><td>${esc(k)}</td><td>${esc(val)}</td></tr>`).join("")}</table>`;
  }

  const glides = new Map();
  const halos = new Map();
  function setHalo(id, st, latlng) {
    let h = halos.get(id);
    if (st === "ok" || reduceMotion || !layers.halos) {
      if (h) { map.removeLayer(h); halos.delete(id); }
      return;
    }
    if (!h) {
      h = L.marker(latlng, { icon: L.divIcon({ className: "halo", html: "<span></span>", iconSize: [44, 44] }), interactive: false, keyboard: false }).addTo(map);
      halos.set(id, h);
    }
    const el = h.getElement();
    if (el) { el.classList.toggle("crit", st === "crit"); el.style.setProperty("--halo", st === "crit" ? palette.crit : palette.warn); }
  }
  function drawVehicles(force) {
    if (replay) return;
    const t = performance.now();
    for (const v of state.vehicles.values()) {
      if (v.lat == null) continue;
      const st = vehicleStatus(v);
      const ev = v.powertrain === "EV";
      let m = markers.get(v.vehicle_id);
      const dim = fleetDims() && !fleetMatch(v);
      const style = { radius: st === "ok" ? 4.5 : 7.5, color: ev ? palette.ev : palette.night, weight: ev ? 2.2 : 1.4,
        fillColor: palette[st], fillOpacity: dim ? 0.18 : 1, opacity: dim ? 0.25 : 1 };
      if (!m) {
        m = L.circleMarker([v.lat, v.lon], style).addTo(map);
        m.bindTooltip(() => popupHtml(state.vehicles.get(v.vehicle_id) || v), { direction: "top", offset: [0, -6], opacity: 1 });
        m.on("click", () => openProfile(v.vehicle_id));
        m._st = st;
        markers.set(v.vehicle_id, m);
      } else {
        const cur = m.getLatLng();
        const far = Math.abs(cur.lat - v.lat) + Math.abs(cur.lng - v.lon) > 0.02;
        if (reduceMotion || far) { m.setLatLng([v.lat, v.lon]); glides.delete(v.vehicle_id); }
        else glides.set(v.vehicle_id, { m, from: [cur.lat, cur.lng], to: [v.lat, v.lon], t0: t });
        if (force || m._st !== st || m._dim !== dim) { m.setStyle(style); m._st = st; m._dim = dim; }
        if (st !== "ok") m.bringToFront();
      }
      setHalo(v.vehicle_id, st, m.getLatLng());
    }
  }
  function glideFrame(ts) {
    for (const [id, g] of glides) {
      const k = Math.min(1, (ts - g.t0) / 980);
      const ll = [g.from[0] + (g.to[0] - g.from[0]) * k, g.from[1] + (g.to[1] - g.from[1]) * k];
      g.m.setLatLng(ll);
      const h = halos.get(id);
      if (h) h.setLatLng(ll);
      if (selRing && selId === id) selRing.setLatLng(ll);
      if (k >= 1) glides.delete(id);
    }
    requestAnimationFrame(glideFrame);
  }
  requestAnimationFrame(glideFrame);

  function ping(vehicleId, severity) {
    const m = markers.get(vehicleId);
    if (!m || reduceMotion) return;
    const icon = L.divIcon({ className: "ping", html: "<span></span><span></span>", iconSize: [38, 38] });
    const p = L.marker(m.getLatLng(), { icon, interactive: false, keyboard: false }).addTo(map);
    p.getElement()?.style.setProperty("--ping", severity === "critical" ? palette.crit : palette.warn);
    setTimeout(() => map.removeLayer(p), 5200);
  }

  let selRing = null, selId = null;
  function selectVehicle(id) {
    if (selRing) { map.removeLayer(selRing); selRing = null; }
    selId = id;
    const m = id && markers.get(id);
    if (!m) return;
    selRing = L.marker(m.getLatLng(), { icon: L.divIcon({ className: "sel-ring", html: "<span></span>", iconSize: [30, 30] }), interactive: false, keyboard: false }).addTo(map);
  }
  function focusVehicle(id) {
    const m = markers.get(id);
    if (!m) return;
    map.flyTo(m.getLatLng(), Math.max(map.getZoom(), 14), { duration: reduceMotion ? 0 : 0.9 });
    selectVehicle(id);
  }

  // ------------------------------------------------------------------ race to fault
  function raceModel(i) {
    const t = now(), live = isLive(i), t0 = i.opened_ts || t;
    const evidence = i.evidence || [];
    const at = (type) => evidence.find((e) => e.type === type)?.ts;
    const notice = state.dispatch.filter((d) => d.incident_id === i.incident_id && d.channel === "driver").map((d) => d.ts).sort((a, b) => a - b)[0];
    const evd = (type) => evidence.find((e) => e.type === type);
    const fault = at("dtc_raised"), stop = at("vehicle_stopped") || at("charged"), ignored = at("notice_ignored");
    const after = (x) => `${clock(x)}, ${fmtDur((x - t0) / 1000)} after it opened`;
    const noticeText = state.dispatch.find((d) => d.incident_id === i.incident_id && d.channel === "driver")?.text;
    const health = HEALTH.includes(i.family);
    const eta = live && !fault && i.eta_failure_ts > t ? i.eta_failure_ts : null;
    const resolved = i.status === "resolved" ? i.resolved_ts : null;
    const end = Math.max(t0 + 60_000, ...[live ? t : null, resolved, fault, eta, stop, notice, ignored].filter(Boolean));
    const span = (end - t0) * 1.1;
    const pos = (x) => Math.max(0, Math.min(100, ((x - t0) / span) * 100));
    const first = evidence[0];
    const pins = [[t0, "start", health ? "Warned" : "Detected", { h: health ? "First warning" : "Detected", t: clock(t0), b: first?.detail || i.detail }]];
    if (notice) pins.push([notice, "notice", "Driver told", { h: "Driver told", t: after(notice), b: noticeText ? `“${noticeText}”` : "" }]);
    if (ignored) pins.push([ignored, "eta", "Ignored", { h: "Notice ignored", t: after(ignored), b: evd("notice_ignored")?.detail }]);
    if (stop) {
      const e = evd("vehicle_stopped") || evd("charged");
      pins.push([stop, "stop", i.family === "energy" ? "Charged" : "Stopped", { h: i.family === "energy" ? "Charged" : "Vehicle stopped", t: after(stop), b: e?.detail }]);
    }
    if (fault) pins.push([fault, "fault", "Fault code", { h: "Fault code set", t: after(fault), b: [evd("dtc_raised")?.detail, i.lead_time_s ? `The first warning came ${fmtDur(i.lead_time_s)} earlier.` : ""].filter(Boolean).join(" ") }]);
    if (eta) pins.push([eta, "eta", "Predicted fault", { h: "Predicted fault", t: clock(eta), b: `If nothing changes, the fault is expected at ${clock(eta)}.` }]);
    if (resolved) pins.push([resolved, "done", "Resolved", { h: "Resolved", t: after(resolved), b: fault ? "Closed after the fault code was handled." : health ? "Closed before any fault code: failure prevented." : i.detail }]);
    pins.sort((a, b) => a[0] - b[0]);
    const head = live ? t : resolved || Math.max(...pins.map((p) => p[0]));
    let outcome = "", tone = "";
    if (fault) { outcome = i.lead_time_s ? `Fault code set ${fmtDur(i.lead_time_s)} after the first warning` : "Fault code set"; tone = "bad"; }
    else if (resolved && health) { outcome = "Failure prevented"; tone = "good"; }
    else if (eta) { outcome = `Fault predicted in <span class="countdown" data-eta="${eta}">${fmtDur((eta - t) / 1000)}</span>`; }
    else if (resolved) { outcome = "Resolved"; tone = "good"; }
    return { t0, span, live, pos, pins, head, eta, outcome, tone, expires: live ? t0 + span : Infinity };
  }

  const RANK = { start: 0, notice: 1, done: 2, stop: 3, eta: 4, fault: 5 };
  function raceHtml(m) {
    const merged = [];
    for (const [ts, cls, label, tip] of m.pins) {
      const x = m.pos(ts), last = merged[merged.length - 1];
      if (last && x - last.x < 4) {
        last.label += `, ${label.toLowerCase()}`;
        last.tips.push(tip);
        if (RANK[cls] > RANK[last.cls]) last.cls = cls;
      } else merged.push({ x, cls, label, tips: [tip] });
    }
    const pins = merged.map(({ x, cls, label, tips }) => {
      const edge = x < 7 ? " edge-l" : x > 93 ? " edge-r" : "";
      return `<span class="pin ${cls}${edge}" data-row="0" style="left:${x.toFixed(2)}%" tabindex="0" aria-describedby="pin-tip" data-tip="${esc(JSON.stringify(tips))}"><i></i><span>${esc(label)}</span></span>`;
    }).join("");
    const headX = m.pos(m.head);
    const ahead = m.eta ? `<span class="ahead" style="left:${headX.toFixed(2)}%;width:${Math.max(0, m.pos(m.eta) - headX).toFixed(2)}%"></span>` : "";
    return `<div class="race" data-t0="${m.t0}" data-span="${m.span}" data-live="${m.live ? 1 : 0}">
      <span class="rail"></span><span class="run" style="--p:${headX.toFixed(2)}%"></span>${ahead}${pins}
      ${m.live ? `<span class="now" style="left:${headX.toFixed(2)}%"></span>` : ""}</div>
      ${m.outcome ? `<div class="outcome ${m.tone}">${m.outcome}</div>` : ""}`;
  }

  // ------------------------------------------------------------------ incidents
  function waterfall(trace, receivedTs) {
    if (!Array.isArray(trace) || trace.length < 2) return "";
    const hops = trace.filter((h) => h && h.out);
    const rows = [];
    for (let k = 1; k < hops.length; k++) {
      const prev = hops[k - 1], h = hops[k];
      const transit = h.in != null ? Math.max(0, h.in - prev.out) : null;
      const proc = h.in != null ? Math.max(0, h.out - h.in) : Math.max(0, h.out - prev.out);
      if (transit != null) rows.push({ label: `To ${STAGE_LABEL[h.s] || h.s}`, ms: transit, kind: "transit" });
      rows.push({ label: STAGE_LABEL[h.s] || h.s, ms: proc, kind: "proc" });
    }
    if (receivedTs) rows.push({ label: "To dashboard", ms: Math.max(0, receivedTs - hops[hops.length - 1].out), kind: "transit" });
    const total = Math.max(1, rows.reduce((a, r) => a + r.ms, 0));
    return `<div class="wf">${rows.map((r) => `<div class="wf-row"><span>${esc(r.label)}</span>
      <div class="wf-bar ${r.kind}" style="width:${Math.max(1, (r.ms / total) * 100)}%"></div><span>${fmtMs(r.ms)}</span></div>`).join("")}
      <div class="wf-row wf-total"><span>End to end</span><span></span><span>${fmtMs(total)}</span></div></div>`;
  }

  function cardHtml(i, stale) {
    const disp = state.dispatch.filter((d) => d.incident_id === i.incident_id);
    const wo = disp.filter((d) => d.work_order).pop();
    const facts = [
      i.corroborated ? `<li class="good">Confirmed by the threshold rule</li>` : "",
      wo ? `<li>Work order ${esc(wo.work_order.wo_id)}, ${esc(wo.work_order.priority)}</li>` : "",
      `<li>${num(i.raw_event_count)} detection${i.raw_event_count === 1 ? "" : "s"}</li>`,
      i.nearest_service ? `<li>${esc(i.nearest_service.name)}, ${esc(i.nearest_service.km)} km</li>` : "",
    ].join("");
    const ev = (i.evidence || []).slice().reverse().map((e) => `<li><time>${esc(clock(e.ts))}</time>${esc(human(e.type))}: ${esc(e.detail)}
      ${e.via && e.via.length ? `<div class="via">Path: ${e.via.map((s) => esc(STAGE_LABEL[s] || s)).join(", ")}</div>` : ""}</li>`).join("");
    const label = stale ? "Stale" : human(i.status);
    const stateTitle = stale ? ' title="No update for 30+ minutes. The incident engine restarted and no longer tracks it."' : "";
    return `<div class="inc-top"><span class="inc-title">${esc(i.title)}</span><span class="state"${stateTitle}>${esc(label)}</span></div>
      <div class="inc-veh"><button type="button" class="idlink" data-veh="${esc(i.vehicle_id)}" title="Open the vehicle profile">${esc(i.vehicle_id)}</button>, driver
        ${i.driver_id ? `<button type="button" class="idlink" data-drv="${esc(i.driver_id)}" title="Open the driver profile">${esc(i.driver_id)}</button>` : "unknown"}, opened ${esc(clock(i.opened_ts))}</div>
      <div class="inc-detail">${esc(i.detail)}</div>
      <div class="inc-action">${esc(i.action)}</div>
      ${raceHtml(raceModel(i))}
      <ul class="facts">${facts}</ul>
      ${ownHtml(i)}
      <details><summary>Evidence and latency</summary><ul class="evidence">${ev}</ul>${waterfall(i._trace, i.dash_received_ts)}</details>`;
  }

  const OPS_KINDS = ["take", "note", "release"];
  const opsActions = (iid) => state.dispatch.filter((d) => d.incident_id === iid && OPS_KINDS.includes(d.kind));
  function ownerOf(iid) {
    let owner = null;
    for (const a of opsActions(iid)) if (a.kind === "take") owner = a; else if (a.kind === "release") owner = null;
    return owner;
  }
  function ownHtml(i) {
    const acts = opsActions(i.incident_id);
    const owner = ownerOf(i.incident_id);
    const notes = acts.filter((a) => a.note).map((a) => `<li><b>${esc(a.assignee)}</b> <time>${esc(clock(a.ts))}</time> ${esc(a.note)}</li>`).join("");
    const open = isOpen(i);
    const who = owner ? `<span class="owner">Taken by <b>${esc(owner.assignee)}</b> ${esc(fmtDur((now() - owner.ts) / 1000))} ago</span>` : open ? `<span class="owner none">Nobody has taken this yet</span>` : "";
    const btns = open ? `${owner ? `<button type="button" class="mini" data-act="release">Release</button>` : `<button type="button" class="mini primary" data-act="take">Take it</button>`}
      <button type="button" class="mini" data-act="note">Add note</button>` : "";
    if (!who && !notes && !btns) return "";
    return `<div class="own">${who}<span class="own-btns">${btns}</span></div>${notes ? `<ul class="notes">${notes}</ul>` : ""}`;
  }

  const cards = new Map();
  function cardClass(i, stale) {
    return `inc ${i.severity === "critical" ? "critical" : ""} ${esc(i.status)}${stale ? " stale" : ""}`;
  }
  function flash(el) {
    if (reduceMotion || !el.animate) return;
    const tone = getComputedStyle(el).getPropertyValue("--tone").trim() || palette.warn;
    el.animate([{ boxShadow: `0 0 0 0 ${tone}` }, { boxShadow: "0 0 0 10px transparent" }], { duration: 900, easing: EASE });
  }

  function drawIncidents() {
    const box = $("incidents");
    const t = now();
    let list = [...state.incidents.values()];
    if (filters.scope === "active") list = list.filter((i) => isLive(i) || t - (i.updated_ts || 0) < 90_000);
    if (filters.sev === "critical") list = list.filter((i) => i.severity === "critical");
    if (filters.family !== "all") list = list.filter((i) => FAMILY_GROUP[i.family] === filters.family);
    if (filters.vehicle) list = list.filter((i) => i.vehicle_id === filters.vehicle);
    list.sort((a, b) => {
      const ra = isLive(a) ? 0 : 1, rb = isLive(b) ? 0 : 1;
      return ra - rb || (b.severity_level || 0) - (a.severity_level || 0) || (b.updated_ts || 0) - (a.updated_ts || 0);
    });
    list = list.slice(0, 40);
    const before = new Map();
    for (const [id, c] of cards) before.set(id, c.el.getBoundingClientRect().top);
    const keep = new Set(list.map((i) => i.incident_id));
    for (const [id, c] of cards) {
      if (keep.has(id)) continue;
      cards.delete(id);
      leave(c.el);
    }
    const entering = [];
    list.forEach((i, idx) => {
      const stale = isOpen(i) && !isLive(i);
      const nDisp = state.dispatch.reduce((n, d) => n + (d.incident_id === i.incident_id), 0);
      const sig = `${i.version}|${i.status}|${stale}|${nDisp}|${t > (cards.get(i.incident_id)?.expires ?? Infinity)}`;
      let c = cards.get(i.incident_id);
      if (!c) {
        const el = document.createElement("article");
        el.dataset.id = i.incident_id;
        c = { el, sig: "", status: i.status, expires: Infinity };
        cards.set(i.incident_id, c);
        entering.push({ el, i });
      }
      if (c.sig !== sig && !c.el.querySelector(".note-form")) {
        const open = c.el.querySelector("details")?.open;
        c.el.className = cardClass(i, stale);
        c.el.innerHTML = cardHtml(i, stale);
        if (open) c.el.querySelector("details").open = true;
        const race = c.el.querySelector(".race");
        c.expires = race && race.dataset.live === "1" ? Number(race.dataset.t0) + Number(race.dataset.span) : Infinity;
        c.needsLayout = true;
        if (c.status !== i.status && c.sig) flash(c.el);
        c.sig = sig;
        c.status = i.status;
      }
      const at = box.children[idx];
      if (at !== c.el) box.insertBefore(c.el, at || null);
      if (c.needsLayout) { c.needsLayout = false; const r = c.el.querySelector(".race"); if (r) layoutRace(r); }
    });
    $("feed-empty").hidden = list.length > 0;
    $("feed-empty").textContent = filtered() ? "No incident matches these filters." : "Nothing needs attention. Run a scenario below to see an incident unfold.";
    if (reduceMotion || !document.body.animate) return;
    for (const [id, c] of cards) {
      const top = before.get(id);
      if (top == null) continue;
      const dy = top - c.el.getBoundingClientRect().top;
      if (Math.abs(dy) > 1) c.el.animate([{ transform: `translateY(${dy}px)` }, { transform: "none" }], { duration: 480, easing: EASE });
    }
    if (!state.booted) return;
    for (const { el, i } of entering) {
      el.animate([{ opacity: 0, transform: "translateY(-12px) scale(.98)" }, { opacity: 1, transform: "none" }], { duration: 520, easing: EASE });
      if (isLive(i)) ping(i.vehicle_id, i.severity);
    }
  }

  function leave(el) {
    if (reduceMotion || !el.animate) { el.remove(); return; }
    const h = el.offsetHeight;
    el.style.pointerEvents = "none";
    el.animate([{ opacity: 1, transform: "none", height: `${h}px`, marginBottom: "0px" },
      { opacity: 0, transform: "translateX(18px)", height: "0px", marginBottom: "-10px", paddingTop: "0px", paddingBottom: "0px" }],
    { duration: 420, easing: EASE }).onfinish = () => el.remove();
  }

  function layoutRace(r) {
    const pins = [...r.querySelectorAll(".pin")];
    pins.forEach((p) => { p.dataset.row = "0"; });
    const rects = pins.map((p) => p.lastElementChild.getBoundingClientRect());
    const rowEnd = [];
    let maxRow = 0;
    pins.forEach((p, k) => {
      const { left, right } = rects[k];
      let row = 0;
      while (row < 3 && rowEnd[row] != null && left < rowEnd[row] + 8) row++;
      rowEnd[row] = right;
      p.dataset.row = String(row);
      maxRow = Math.max(maxRow, row);
    });
    r.style.height = `${40 + maxRow * 15}px`;
  }
  document.fonts?.ready.then(() => document.querySelectorAll(".race").forEach(layoutRace));
  let resizeTimer = null;
  window.addEventListener("resize", () => {
    clearTimeout(resizeTimer);
    resizeTimer = setTimeout(() => document.querySelectorAll(".race").forEach(layoutRace), 150);
  });

  function tickRaces() {
    const t = now();
    document.querySelectorAll(".race[data-live='1']").forEach((r) => {
      const t0 = Number(r.dataset.t0), span = Number(r.dataset.span);
      const x = Math.max(0, Math.min(100, ((t - t0) / span) * 100));
      const run = r.querySelector(".run"), mark = r.querySelector(".now"), ahead = r.querySelector(".ahead");
      if (run) run.style.setProperty("--p", `${x.toFixed(2)}%`);
      if (mark) mark.style.left = `${x.toFixed(2)}%`;
      if (ahead) {
        const end = Number(ahead.style.left.replace("%", "")) + Number(ahead.style.width.replace("%", ""));
        ahead.style.left = `${x.toFixed(2)}%`;
        ahead.style.width = `${Math.max(0, end - x).toFixed(2)}%`;
      }
    });
    document.querySelectorAll(".countdown").forEach((c) => { c.textContent = fmtDur((Number(c.dataset.eta) - t) / 1000); });
  }

  // ------------------------------------------------------------------ instrument bar
  const shown = new Map();
  function setGauge(id, value, render) {
    const el = $(id);
    const prev = shown.get(id);
    shown.set(id, value);
    if (prev === value) return;
    const gauge = el.closest(".gauge");
    if (typeof value !== "number" || typeof prev !== "number" || reduceMotion || !state.booted) {
      el.textContent = render(value);
    } else {
      const start = performance.now(), from = prev;
      const step = (ts) => {
        const k = Math.min(1, (ts - start) / 650);
        const e = 1 - Math.pow(1 - k, 3);
        el.textContent = render(from + (value - from) * e);
        if (k < 1) requestAnimationFrame(step);
      };
      requestAnimationFrame(step);
    }
    if (gauge && prev !== undefined && state.booted && !reduceMotion) {
      gauge.classList.remove("bump");
      void gauge.offsetWidth;
      gauge.classList.add("bump");
    }
  }

  function tint(id, cls) {
    const g = $(id).closest(".gauge");
    for (const c of ["t-go", "t-amber", "t-brake"]) g.classList.toggle(c, c === cls);
  }

  function drawKpis(latency = state.latency, rate = state.rate) {
    state.latency = latency; state.rate = rate;
    const vs = [...state.vehicles.values()];
    const ev = vs.filter((v) => v.powertrain === "EV").length;
    setGauge("k-veh", vs.length, (x) => Math.round(x));
    $("k-veh-sub").textContent = `${vs.length - ev} diesel trucks and ${ev} EV vans`;
    const active = [...state.incidents.values()].filter(isLive);
    const crit = active.filter((i) => i.severity === "critical").length;
    setGauge("k-open", active.length, (x) => Math.round(x));
    $("k-crit").textContent = crit ? `${crit} critical` : "none critical";
    $("n-inc").textContent = active.length;
    $("n-fleet").textContent = vs.length;
    tint("k-open", crit ? "t-brake" : active.length ? "t-amber" : "t-go");
    const k = state.kpi || {};
    setGauge("k-comp", k.compression_ratio ? Number(k.compression_ratio) : "–", (x) => (typeof x === "number" ? `${x.toFixed(1)}×` : x));
    $("k-comp-sub").textContent = `${num(k.raw_events)} detections became ${num(k.incidents_opened)} incidents`;
    setGauge("k-prev", num(k.failures_prevented), (x) => Math.round(x));
    $("k-prev-sub").textContent = `${num(k.failures_occurred)} fault code${k.failures_occurred === 1 ? "" : "s"} still occurred`;
    setGauge("k-warn", k.median_warning_s ? fmtDur(k.median_warning_s) : "–", (x) => x);
    $("k-lead").textContent = k.median_lead_time_s ? `${fmtDur(k.median_lead_time_s)} before the fault code` : "no fault codes yet";
    const avg = (f) => (vs.length ? vs.reduce((a, v) => a + num(v[f], 100), 0) / vs.length : null);
    const h = avg("health_score"), d = avg("driver_score");
    setGauge("k-health", h == null ? "–" : Math.round(h), (x) => (typeof x === "number" ? `${Math.round(x)}%` : x));
    tint("k-health", h == null ? "t-go" : h >= 90 ? "t-go" : h >= 75 ? "t-amber" : "t-brake");
    $("k-health-bar").style.width = h == null ? "0" : `${Math.max(0, Math.min(100, h))}%`;
    $("k-driver").textContent = d == null ? "–" : `average driver score ${d.toFixed(0)}`;
    $("p50").textContent = fmtMs(latency?.p50_ms);
    $("p95").textContent = fmtMs(latency?.p95_ms);
    $("rate").textContent = rate ?? 0;
    const cost = num($("cost").value), hrs = num($("downtime").value), prev = num(k.failures_prevented);
    $("i-cost").textContent = `₹${(prev * cost).toLocaleString("en-IN")}`;
    $("i-hours").textContent = `${prev * hrs} h`;
    $("i-alerts").textContent = Math.max(0, num(k.raw_events) - num(k.incidents_opened));
  }

  // ------------------------------------------------------------------ dispatch, drivers, acks
  const dispatchRows = new Map();
  const CHANNEL = { driver: "Driver", maintenance: "Workshop", ops: "Ops" };
  function drawDispatch() {
    const ul = $("dispatch");
    const rows = state.dispatch.slice(-50).reverse();
    const keep = new Set(rows.map((d) => d.dispatch_id));
    for (const [id, li] of dispatchRows) if (!keep.has(id)) { li.remove(); dispatchRows.delete(id); }
    rows.forEach((d, idx) => {
      let li = dispatchRows.get(d.dispatch_id);
      if (!li) {
        li = document.createElement("li");
        li.innerHTML = `<span class="ch ${esc(d.channel)}${d.kind ? " opsact" : ""}">${esc(d.kind ? "Ops action" : CHANNEL[d.channel] || d.channel)}</span>
          <div>${esc(d.text)}${d.work_order ? ` <span class="wo">${esc(d.work_order.wo_id)}</span> (${esc(d.work_order.priority)}, ${esc(d.work_order.component)})` : ""}
          <div class="meta">${esc(d.vehicle_id)} at ${esc(clock(d.ts))}</div></div>`;
        dispatchRows.set(d.dispatch_id, li);
        if (state.booted && !reduceMotion && li.animate) {
          requestAnimationFrame(() => li.animate([{ opacity: 0, transform: "translateX(-10px)" }, { opacity: 1, transform: "none" }], { duration: 420, easing: EASE }));
        }
      }
      const at = ul.children[idx];
      if (at !== li) ul.insertBefore(li, at || null);
    });
  }

  const driverRows = new Map();
  function drawDrivers() {
    const ol = $("drivers");
    const vs = [...state.vehicles.values()].sort((a, b) => num(a.driver_score, 100) - num(b.driver_score, 100)).slice(0, 8);
    const keep = new Set(vs.map((v) => v.vehicle_id));
    for (const [id, li] of driverRows) if (!keep.has(id)) { li.remove(); driverRows.delete(id); }
    vs.forEach((v, idx) => {
      let li = driverRows.get(v.vehicle_id);
      if (!li) {
        li = document.createElement("li");
        li.innerHTML = `<span class="who"></span><span class="bar"><i></i></span><span class="score"></span>`;
        driverRows.set(v.vehicle_id, li);
      }
      const score = num(v.driver_score, 100);
      li.querySelector(".who").innerHTML = `${esc(v.driver_id)}<small>${esc(v.vehicle_id)}</small>`;
      li.dataset.veh = v.vehicle_id;
      const bar = li.querySelector(".bar i");
      bar.style.width = `${Math.max(0, Math.min(100, score))}%`;
      bar.classList.toggle("low", score < 85 && score >= 70);
      bar.classList.toggle("poor", score < 70);
      li.querySelector(".score").textContent = score.toFixed(0);
      const at = ol.children[idx];
      if (at !== li) ol.insertBefore(li, at || null);
    });
  }

  function addAck(a) {
    const li = document.createElement("li");
    li.className = a.ok === false ? "err" : "ok";
    li.textContent = a.ok === false ? `Not sent: ${a.error}` : a.action === "reel" ? `Demo reel ${a.on ? "started" : "stopped"}`
      : a.action === "clear" ? "Scenarios cleared" : `${SCEN[a.scenario] || a.scenario} started on ${a.vehicle_id} at ${clock(a.ts)}${a.note ? ` (${a.note})` : ""}`;
    $("acks").prepend(li);
    if (!reduceMotion && li.animate) li.animate([{ opacity: 0, transform: "translateY(-6px)" }, { opacity: 1, transform: "none" }], { duration: 360, easing: EASE });
    while ($("acks").children.length > 6) $("acks").lastChild.remove();
    if (a.action === "reel") setReel(!!a.on);
    const mine = pending.findIndex((p) => p.scenario === a.scenario && Math.abs((a.ts || 0) - p.at) < 15_000);
    if (mine >= 0) {
      pending.splice(mine, 1);
      if (a.vehicle_id && a.ok) setTimeout(() => focusVehicle(a.vehicle_id), 300);
    }
  }

  // ------------------------------------------------------------------ stream
  function apply(msg, full) {
    state.skew = (msg.server_ts || Date.now()) - Date.now();
    for (const v of msg.vehicles || []) state.vehicles.set(v.vehicle_id, v);
    for (const i of msg.incidents || []) {
      const prev = state.incidents.get(i.incident_id);
      if (!prev || (prev.version || 0) <= (i.version || 0)) state.incidents.set(i.incident_id, i);
    }
    for (const d of msg.dispatch || []) if (!state.dispatch.some((x) => x.dispatch_id === d.dispatch_id)) state.dispatch.push(d);
    state.dispatch.sort((a, b) => (a.ts || 0) - (b.ts || 0));
    if (state.dispatch.length > 300) state.dispatch.splice(0, state.dispatch.length - 300);
    if (msg.kpi && msg.kpi.record) state.kpi = msg.kpi;
    if (!full) for (const a of msg.acks || []) addAck(a);
    if (msg.pipeline) state.pipeline = msg.pipeline;
    mergeTrend(msg.trend, full);
    drawVehicles(); drawIncidents(); drawDispatch(); drawDrivers(); drawKpis(msg.latency, msg.rate);
    drawFleet(); drawPipeline(); liveProfile(); drawOrders(); drawTrends(); drawZones(); drawEV(); drawHeat();
    if (!state.booted) { state.booted = true; routeFromHash(); }
  }

  function setConn(on) {
    $("conn").className = `conn ${on ? "on" : "off"}`;
    $("conn").lastElementChild.textContent = on ? "Live" : "Reconnecting";
  }
  let retryDelay = 500;
  function connect() {
    const es = new EventSource("api/stream");
    es.addEventListener("snapshot", (e) => { setConn(true); apply(JSON.parse(e.data), true); });
    es.addEventListener("delta", (e) => apply(JSON.parse(e.data), false));
    es.addEventListener("open", () => { retryDelay = 500; });
    es.onerror = () => {
      setConn(false);
      if (es.readyState === EventSource.CLOSED) {
        es.close();
        retryDelay = Math.min(10_000, retryDelay * 2);
        setTimeout(connect, retryDelay);
      }
    };
  }
  function setReel(on) {
    reelOn = on;
    $("reel").textContent = on ? "Stop demo reel" : "Play demo reel";
    $("reel").classList.toggle("on", on);
  }

  async function send(body, btn) {
    if (btn) { btn.disabled = true; btn.classList.remove("sent"); void btn.offsetWidth; btn.classList.add("sent"); }
    try {
      const headers = { "Content-Type": "application/json" };
      if (state.token) headers["X-Control-Token"] = state.token;
      if (body.cmd === "scenario") {
        pending.push({ scenario: body.scenario, at: now() });
        if (pending.length > 10) pending.shift();
      }
      let r = await fetch("api/scenario", { method: "POST", headers, body: JSON.stringify(body) });
      if (r.status === 401) {
        const t = prompt("Passphrase for the scenario buttons (CONTROL_TOKEN on fr-dash):");
        if (t) {
          state.token = t;
          headers["X-Control-Token"] = t;
          r = await fetch("api/scenario", { method: "POST", headers, body: JSON.stringify(body) });
        }
      }
      if (!r.ok) {
        addAck({ ok: false, error: (await r.json().catch(() => ({}))).detail || `HTTP ${r.status}` });
        if (body.cmd === "reel") setReel(!body.on);
      }
    } catch (err) {
      addAck({ ok: false, error: String(err) });
    } finally {
      if (btn) setTimeout(() => { btn.disabled = false; }, 1500);
    }
  }

  // ------------------------------------------------------------------ zones on the client
  const distM = (a, b, c, d) => {
    const R = 6371000, r = Math.PI / 180, dl = (c - a) * r, dn = (d - b) * r;
    const h = Math.sin(dl / 2) ** 2 + Math.cos(a * r) * Math.cos(c * r) * Math.sin(dn / 2) ** 2;
    return 2 * R * Math.asin(Math.sqrt(h));
  };
  const inPoly = (lat, lon, poly) => {
    let inside = false;
    for (let i = 0, j = poly.length - 1; i < poly.length; j = i++) {
      const [ai, bi] = poly[i], [aj, bj] = poly[j];
      if ((bi > lon) !== (bj > lon) && lat < ((aj - ai) * (lon - bi)) / (bj - bi) + ai) inside = !inside;
    }
    return inside;
  };
  function zonesOf(v) {
    if (v.lat == null) return [];
    return state.zones.filter((z) => (z.polygon && z.polygon.length ? inPoly(v.lat, v.lon, z.polygon)
      : z.center && z.radius_m ? distM(v.lat, v.lon, z.center[0], z.center[1]) <= z.radius_m : false));
  }

  // ------------------------------------------------------------------ filters, tabs
  function syncFilterUI() {
    document.querySelectorAll("[data-key]").forEach((g) => {
      g.querySelectorAll("[data-val]").forEach((b) => {
        const on = b.dataset.val === String(filters[g.dataset.key]);
        b.classList.toggle("active", on);
        b.setAttribute("aria-pressed", on ? "true" : "false");
      });
    });
    $("fsort").value = filters.fsort;
    const vf = $("veh-filter");
    vf.hidden = !filters.vehicle;
    vf.textContent = filters.vehicle ? `Only ${filters.vehicle}` : "";
    vf.setAttribute("aria-label", filters.vehicle ? `Remove the ${filters.vehicle} filter` : "");
    document.querySelectorAll(".tab").forEach((t) => {
      const on = t.dataset.tab === filters.tab;
      t.classList.toggle("active", on);
      t.setAttribute("aria-selected", on ? "true" : "false");
      $(`tab-${t.dataset.tab}`).hidden = !on;
    });
  }
  function setFilter(key, val) {
    filters[key] = val;
    saveFilters(); syncFilterUI();
    drawIncidents(); drawFleet(); drawVehicles(true);
  }
  document.querySelectorAll("[data-key]").forEach((g) => g.addEventListener("click", (e) => {
    const b = e.target.closest("[data-val]");
    if (b) setFilter(g.dataset.key, b.dataset.val);
  }));
  $("fsort").addEventListener("change", (e) => setFilter("fsort", e.target.value));
  $("veh-filter").onclick = () => setFilter("vehicle", null);
  document.querySelectorAll(".tab").forEach((t) => { t.onclick = () => setFilter("tab", t.dataset.tab); });

  // ------------------------------------------------------------------ fleet list
  const fleetDims = () => filters.tab === "fleet" && (filters.fstatus !== "all" || filters.ftype !== "all" || filters.fzone !== "all");
  function fleetMatch(v) {
    if (filters.fstatus !== "all" && vehicleStatus(v) !== filters.fstatus) return false;
    if (filters.ftype !== "all" && (v.powertrain || "ICE") !== filters.ftype) return false;
    if (filters.fzone === "stopped") return num(v.speed_kmh) < 2;
    if (filters.fzone !== "all") return zonesOf(v).some((z) => z.type === filters.fzone);
    return true;
  }
  const RANK_ST = { crit: 0, warn: 1, ok: 2 };
  const reading = (v) => (v.powertrain === "EV" ? `${num(v.energy_pct).toFixed(0)}% charge, ${num(v.pack_c).toFixed(0)} °C` : `${num(v.coolant_c).toFixed(0)} °C, ${num(v.oil_bar).toFixed(1)} bar`);
  const fleetRows = new Map();
  function drawFleet() {
    if (filters.tab !== "fleet") return;
    const ul = $("fleet");
    const all = [...state.vehicles.values()];
    let vs = all.filter(fleetMatch);
    const by = {
      status: (a, b) => RANK_ST[vehicleStatus(a)] - RANK_ST[vehicleStatus(b)] || num(a.health_score, 100) - num(b.health_score, 100),
      health: (a, b) => num(a.health_score, 100) - num(b.health_score, 100),
      driver: (a, b) => num(a.driver_score, 100) - num(b.driver_score, 100),
      speed: (a, b) => num(b.speed_kmh) - num(a.speed_kmh),
      id: (a, b) => a.vehicle_id.localeCompare(b.vehicle_id),
    }[filters.fsort] || (() => 0);
    vs = vs.sort((a, b) => by(a, b) || a.vehicle_id.localeCompare(b.vehicle_id));
    $("fleet-note").textContent = `${vs.length} of ${all.length} vehicles${fleetDims() ? ". Others are dimmed on the map." : ""}`;
    $("fleet-empty").hidden = vs.length > 0;
    const keep = new Set(vs.map((v) => v.vehicle_id));
    for (const [id, li] of fleetRows) if (!keep.has(id)) { li.remove(); fleetRows.delete(id); }
    vs.forEach((v, idx) => {
      let li = fleetRows.get(v.vehicle_id);
      if (!li) {
        li = document.createElement("li");
        li.innerHTML = `<button type="button" class="frow" data-veh="${esc(v.vehicle_id)}"><i class="dot"></i>
          <span class="fid"><b></b><small></small></span><span class="fread"></span>
          <span class="fhealth"><span class="bar"><i></i></span><em></em></span><span class="fspeed"></span></button>`;
        fleetRows.set(v.vehicle_id, li);
      }
      const st = vehicleStatus(v), h = num(v.health_score, 100);
      const btn = li.firstElementChild;
      btn.className = `frow st-${st}${selId === v.vehicle_id ? " sel" : ""}`;
      btn.querySelector(".fid b").textContent = v.vehicle_id;
      btn.querySelector(".fid small").textContent = `${v.powertrain === "EV" ? "EV van" : "Diesel truck"}, ${v.driver_id || ""}`;
      btn.querySelector(".fread").textContent = reading(v);
      const bar = btn.querySelector(".bar i");
      bar.style.width = `${Math.max(0, Math.min(100, h))}%`;
      bar.className = h < 70 ? "poor" : h < 85 ? "low" : "";
      btn.querySelector(".fhealth em").textContent = h.toFixed(0);
      btn.querySelector(".fspeed").textContent = `${num(v.speed_kmh).toFixed(0)} km/h`;
      const at = ul.children[idx];
      if (at !== li) ul.insertBefore(li, at || null);
    });
  }
  $("fleet").addEventListener("click", (e) => { const b = e.target.closest("[data-veh]"); if (b) openProfile(b.dataset.veh); });

  // ------------------------------------------------------------------ search
  let qSel = 0, qHits = [];
  function searchHits(q) {
    q = q.trim().toLowerCase();
    if (!q) return [];
    const hits = [];
    for (const v of state.vehicles.values()) {
      const id = v.vehicle_id.toLowerCase(), drv = String(v.driver_id || "").toLowerCase();
      const score = id === q ? 0 : id.includes(q) ? 1 : drv.includes(q) ? 2 : id.replace(/[^a-z0-9]/g, "").includes(q.replace(/[^a-z0-9]/g, "")) ? 3 : -1;
      if (score >= 0) hits.push({ score, v, why: score === 2 ? `driver ${v.driver_id}` : "", driver: score === 2 });
    }
    for (const z of state.zones) {
      if (!z.name.toLowerCase().includes(q)) continue;
      for (const v of state.vehicles.values()) if (zonesOf(v).some((x) => x.id === z.id)) hits.push({ score: 4, v, why: `in ${z.name}` });
    }
    hits.sort((a, b) => a.score - b.score || a.v.vehicle_id.localeCompare(b.v.vehicle_id));
    const seen = new Set();
    return hits.filter((h) => !seen.has(h.v.vehicle_id) && seen.add(h.v.vehicle_id)).slice(0, 8);
  }
  function drawSearch() {
    const ul = $("q-results"), q = $("q").value;
    qHits = searchHits(q);
    qSel = Math.min(qSel, Math.max(0, qHits.length - 1));
    ul.innerHTML = qHits.length ? qHits.map((h, k) => `<li role="option" id="q-${k}" aria-selected="${k === qSel}" data-veh="${esc(h.v.vehicle_id)}"${h.driver ? ` data-drv="${esc(h.v.driver_id)}"` : ""}>
      <i class="dot st-${vehicleStatus(h.v)}"></i><b>${esc(h.v.vehicle_id)}</b>
      <span>${esc(h.why || (h.v.powertrain === "EV" ? "EV van" : "Diesel truck"))}</span><em>health ${num(h.v.health_score, 100).toFixed(0)}</em></li>`).join("")
      : q.trim() ? `<li class="none">No vehicle, driver or zone matches “${esc(q)}”.</li>` : "";
    ul.hidden = !q.trim();
    $("q").setAttribute("aria-expanded", ul.hidden ? "false" : "true");
    if (qHits.length) $("q").setAttribute("aria-activedescendant", `q-${qSel}`);
  }
  function pickSearch(id, drv) {
    $("q").value = ""; drawSearch(); $("q").blur();
    if (drv) openDriver(drv); else openProfile(id);
  }
  $("q").addEventListener("input", () => { qSel = 0; drawSearch(); });
  $("q").addEventListener("keydown", (e) => {
    if (e.key === "ArrowDown" || e.key === "ArrowUp") { e.preventDefault(); qSel = (qSel + (e.key === "ArrowDown" ? 1 : qHits.length - 1)) % Math.max(1, qHits.length); drawSearch(); }
    else if (e.key === "Enter" && qHits[qSel]) { e.preventDefault(); const h = qHits[qSel]; pickSearch(h.v.vehicle_id, h.driver ? h.v.driver_id : null); }
    else if (e.key === "Escape") { $("q").value = ""; drawSearch(); $("q").blur(); }
  });
  $("q").addEventListener("blur", () => setTimeout(() => { $("q-results").hidden = true; }, 150));
  $("q").addEventListener("focus", drawSearch);
  $("q-results").addEventListener("mousedown", (e) => { const li = e.target.closest("[data-veh]"); if (li) { e.preventDefault(); pickSearch(li.dataset.veh, li.dataset.drv); } });
  document.addEventListener("keydown", (e) => {
    const typing = /^(INPUT|SELECT|TEXTAREA)$/.test(document.activeElement?.tagName || "");
    if ((e.key === "/" && !typing) || (e.key.toLowerCase() === "k" && (e.metaKey || e.ctrlKey))) { e.preventDefault(); $("q").focus(); $("q").select(); }
    else if (e.key === "Escape" && !$("drawer").hidden && !typing) closeProfile();
  });

  // ------------------------------------------------------------------ vehicle and driver profiles
  const prof = { mode: "vehicle", id: null, data: null, timer: null, fam: "all", opener: null, follow: false };
  const LIMITS = { coolant_c: [96, 110], pack_c: [44, 58], oil_bar: [2.0, 1.0], energy_pct: [30, 20] };
  function spark(rows, field, lo, hi, limit) {
    const pts = rows.map((r) => [r.ts, r[field]]).filter((p) => p[1] != null && Number.isFinite(Number(p[1])));
    if (pts.length < 2) return `<svg class="spark" viewBox="0 0 120 34" aria-hidden="true"><text x="0" y="22">collecting…</text></svg>`;
    const t0 = pts[0][0], t1 = pts[pts.length - 1][0] || t0 + 1;
    const vals = pts.map((p) => Number(p[1]));
    let min = Math.min(lo ?? Infinity, ...vals, limit ?? Infinity), max = Math.max(hi ?? -Infinity, ...vals, limit ?? -Infinity);
    if (max - min < 1e-6) { max += 1; min -= 1; }
    const x = (t) => ((t - t0) / Math.max(1, t1 - t0)) * 118 + 1, y = (v) => 31 - ((v - min) / (max - min)) * 28;
    const d = pts.map((p, k) => `${k ? "L" : "M"}${x(p[0]).toFixed(1)} ${y(Number(p[1])).toFixed(1)}`).join(" ");
    const area = `${d} L${x(t1).toFixed(1)} 33 L${x(t0).toFixed(1)} 33 Z`;
    const lim = limit != null ? `<line class="lim" x1="0" x2="120" y1="${y(limit).toFixed(1)}" y2="${y(limit).toFixed(1)}"/>` : "";
    const last = pts[pts.length - 1];
    return `<svg class="spark" viewBox="0 0 120 34" preserveAspectRatio="none" aria-hidden="true">${lim}<path class="area" d="${area}"/><path class="line" d="${d}"/>
      <circle cx="${x(last[0]).toFixed(1)}" cy="${y(Number(last[1])).toFixed(1)}" r="2.2"/></svg>`;
  }
  function statTone(field, v) {
    const l = LIMITS[field];
    if (!l || !Number.isFinite(Number(v))) return "";
    const falling = l[1] < l[0];
    if (falling ? v <= l[1] : v >= l[1]) return "crit";
    if (falling ? v <= l[0] : v >= l[0]) return "warn";
    return "ok";
  }
  const scoreTone = (x) => (x < 70 ? "crit" : x < 85 ? "warn" : "ok");
  function statCard(f, label, val, note, rows, lo, hi, lim, tone) {
    return `<div class="stat ${tone}"><span class="s-label">${esc(label)}</span><span class="s-val">${esc(val)}</span>
      <span class="s-note">${esc(note)}</span>${spark(rows, f, lo, hi, lim)}</div>`;
  }
  function statsHtml(v, hist, mode = prof.mode) {
    const ev = v.powertrain === "EV";
    const rows = [...hist, { ...v, ts: v.ts || now() }];
    const speed = statCard("speed_kmh", "Speed", `${num(v.speed_kmh).toFixed(0)} km/h`, num(v.speed_kmh) < 2 ? "stopped" : "moving", rows, 0, null, null, "");
    const drv = statCard("driver_score", "Driver score", num(v.driver_score, 100).toFixed(0), "of 100", rows, 0, 100, null, scoreTone(num(v.driver_score, 100)));
    if (mode === "driver") return drv + speed;
    const out = ev ? [
      statCard("pack_c", "Battery pack", `${num(v.pack_c).toFixed(1)} °C`, `limit ${LIMITS.pack_c[1]} °C`, rows, null, null, LIMITS.pack_c[1], statTone("pack_c", num(v.pack_c))),
      statCard("energy_pct", "Charge", `${num(v.energy_pct).toFixed(0)}%`, `about ${num(v.range_km).toFixed(0)} km left`, rows, 0, 100, LIMITS.energy_pct[1], statTone("energy_pct", num(v.energy_pct))),
    ] : [
      statCard("coolant_c", "Engine coolant", `${num(v.coolant_c).toFixed(1)} °C`, `limit ${LIMITS.coolant_c[1]} °C`, rows, null, null, LIMITS.coolant_c[1], statTone("coolant_c", num(v.coolant_c))),
      statCard("oil_bar", "Oil pressure", `${num(v.oil_bar).toFixed(2)} bar`, `low below ${LIMITS.oil_bar[1].toFixed(1)} bar`, rows, 0, null, LIMITS.oil_bar[1], statTone("oil_bar", num(v.oil_bar))),
    ];
    out.push(speed, statCard("health_score", "Health", num(v.health_score, 100).toFixed(0), "of 100", rows, 0, 100, null, scoreTone(num(v.health_score, 100))), drv);
    return out.join("");
  }
  const SCEN_FOR = (v) => (v.powertrain === "EV" ? ["ev_thermal", "low_energy", "harsh_driver", "school_speeding"]
    : ["overheat", "compound", "oil_leak", "harsh_driver", v.vehicle_class === "HGV" ? "no_entry_breach" : "school_speeding"]);
  const GROUP_LABEL = { health: "Vehicle health", energy: "Charge", driving: "Driving", rules: "Zone rules" };
  function outcomeOf(i) {
    const fault = (i.evidence || []).some((e) => e.type === "dtc_raised");
    if (isLive(i)) return ["live", i.status === "escalated" ? "Escalated, still open" : "Open now"];
    if (isOpen(i)) return ["stale", "Stale"];
    if (fault) return ["bad", "Fault code occurred"];
    if (i.status === "resolved" && HEALTH.includes(i.family)) return ["good", "Failure prevented"];
    return ["good", human(i.status)];
  }
  function histHtml(incs, emptyText) {
    const fams = [...new Set(incs.map((i) => FAMILY_GROUP[i.family] || "other"))];
    const shown = incs.filter((i) => prof.fam === "all" || FAMILY_GROUP[i.family] === prof.fam);
    const list = shown.length ? shown.map((i) => {
      const [tone, text] = outcomeOf(i);
      const dur = (i.resolved_ts || i.updated_ts || now()) - (i.opened_ts || now());
      const owner = ownerOf(i.incident_id);
      return `<li class="h-inc g-${FAMILY_GROUP[i.family] || "other"}"><button type="button" data-inc="${esc(i.incident_id)}" title="Show this incident in the feed">
        <span class="h-top"><b>${esc(i.title)}</b><span class="h-out ${tone}">${esc(text)}</span></span>
        <span class="h-meta">${esc(clock(i.opened_ts))}, lasted ${esc(fmtDur(dur / 1000))}, ${esc(i.severity)}${i.corroborated ? ", confirmed by the threshold rule" : ""}${owner ? `, taken by ${esc(owner.assignee)}` : ""}</span>
        <span class="h-detail">${esc(i.detail)}</span></button></li>`;
    }).join("") : `<li class="none">${incs.length ? "No incident of this type." : emptyText}</li>`;
    return `<div class="chips dr-fams">${["all", ...fams].map((f) => `<button type="button" class="chip${prof.fam === f ? " active" : ""}" data-fam="${f}">${f === "all" ? "All" : esc(GROUP_LABEL[f] || f)}</button>`).join("")}</div>
      <ul class="hist">${list}</ul>${incs.length ? `<button type="button" class="link" id="dr-feed">Show these in the incident feed</button>` : ""}`;
  }
  const msgsHtml = (list, empty) => list.slice().reverse().slice(0, 12).map((m) => `<li><span class="ch ${esc(m.channel)}">${esc(m.kind ? "Ops action" : CHANNEL[m.channel] || m.channel)}</span>
      <div>${esc(m.text)}${m.work_order ? ` <b>${esc(m.work_order.wo_id)}</b> (${esc(m.work_order.priority)})` : ""}<div class="meta">${esc(clock(m.ts))}</div></div></li>`).join("")
    || `<li class="none">${esc(empty)}</li>`;
  const drawerTools = () => `<div class="dr-tools">
      <label class="switch"><input type="checkbox" id="dr-follow"${prof.follow ? " checked" : ""}> Follow on map</label>
      <button type="button" class="mini" id="dr-print">Print report</button></div>`;
  function profileHtml(d) {
    const v = state.vehicles.get(d.vehicle.vehicle_id) || d.vehicle;
    const ev = v.powertrain === "EV", st = vehicleStatus(v);
    const zones = zonesOf(v);
    const s = d.summary || {};
    const incs = (d.incidents || []).map((i) => state.incidents.get(i.incident_id) || i);
    const age = v.ts ? Math.max(0, (now() - v.ts) / 1000) : null;
    const forecast = v.forecast_ttt_s > 0 ? `<p class="forecast"><b>${esc(sigLabel(v.forecast_signal))}</b> is predicted to reach its limit in <b>${esc(fmtDur(v.forecast_ttt_s))}</b>.</p>` : "";
    const dtc = v.dtc ? `<p class="forecast bad">Fault code <b>${esc(v.dtc)}</b> is active.</p>` : "";
    const bay = d.service_bay ? `<p class="bay"><i class="key bay"></i>Nearest ${ev ? "EV-capable " : ""}service bay: <span><b>${esc(d.service_bay.name)}</b>, ${esc(d.service_bay.km)} km away</span></p>` : "";
    const scen = SCEN_FOR(v).map((n) => `<option value="${n}">${esc(SCEN[n])}</option>`).join("");
    return `<header class="dr-head st-${st}">
        <p class="dr-kind">${ev ? "EV van" : "Diesel truck"}${v.vehicle_class ? `, ${esc(v.vehicle_class)}` : ""}</p>
        <h2 id="dr-title">${esc(v.vehicle_id)}</h2>
        <p class="dr-sub">Driver ${v.driver_id ? `<button type="button" class="idlink" data-drv="${esc(v.driver_id)}">${esc(v.driver_id)}</button>` : "unknown"}${age != null ? `, updated ${age < 3 ? "just now" : `${fmtDur(age)} ago`}` : ""}</p>
        <div class="dr-tags"><span class="tag st">${st === "crit" ? "Critical" : st === "warn" ? "Needs attention" : "Healthy"}</span>
          ${zones.map((z) => `<span class="tag z-${esc(z.type)}">In ${esc(z.name)}</span>`).join("")}
          <span class="tag">${s.incidents || 0} incident${s.incidents === 1 ? "" : "s"}, ${s.faults || 0} fault code${s.faults === 1 ? "" : "s"}</span></div>
        ${drawerTools()}
      </header>
      ${forecast}${dtc}
      <section class="dr-sec"><h3>Live readings <span>last 30 minutes</span></h3><div class="stats" id="dr-stats">${statsHtml(v, d.history || [], "vehicle")}</div></section>
      <section class="dr-sec"><h3>Incident history</h3>${histHtml(incs, "No incidents for this vehicle in the last 30 minutes.")}</section>
      <section class="dr-sec"><h3>Messages sent</h3><ul class="dlist dr-msgs">${msgsHtml(d.dispatch || [], "No messages sent about this vehicle yet.")}</ul>${bay}</section>
      <section class="dr-sec dr-run"><h3>Test this vehicle</h3>
        <div class="run-row"><select id="dr-scen" aria-label="Scenario to run on ${esc(v.vehicle_id)}">${scen}</select>
        <button type="button" class="run-btn fam-health" id="dr-go">Run on ${esc(v.vehicle_id)}</button></div></section>`;
  }
  function driverHtml(d) {
    const v = state.vehicles.get(d.vehicle.vehicle_id) || d.vehicle;
    const score = num(v.driver_score, 100), tone = scoreTone(score);
    const band = tone === "crit" ? "Unsafe, coach now" : tone === "warn" ? "Needs coaching" : "Good";
    const drive = (d.driving || []).map((i) => state.incidents.get(i.incident_id) || i);
    const events = drive.filter((i) => i.family === "driving").reduce((n, i) => n + num(i.raw_event_count), 0);
    const zoneHits = drive.filter((i) => i.family === "compliance").length;
    const hist = (d.history || []).map((h) => h.driver_score).filter((x) => x != null);
    const low = hist.length ? Math.min(...hist, score) : score;
    return `<header class="dr-head st-${tone === "ok" ? "ok" : tone}">
        <p class="dr-kind">Driver</p>
        <h2 id="dr-title">${esc(d.driver_id)}</h2>
        <p class="dr-sub">Drives <button type="button" class="idlink" data-veh="${esc(v.vehicle_id)}">${esc(v.vehicle_id)}</button>, ${v.powertrain === "EV" ? "an EV van" : "a diesel truck"}</p>
        <div class="dr-tags"><span class="tag st">${esc(band)}</span>
          <span class="tag">${events} harsh or overspeed event${events === 1 ? "" : "s"}</span>
          <span class="tag">${zoneHits} zone-rule violation${zoneHits === 1 ? "" : "s"}</span></div>
        ${drawerTools()}
      </header>
      <section class="dr-sec"><h3>Driving <span>last 30 minutes, lowest score ${low.toFixed(0)}</span></h3><div class="stats" id="dr-stats">${statsHtml(v, d.history || [], "driver")}</div></section>
      <section class="dr-sec"><h3>Driving and zone-rule incidents</h3>${histHtml(drive, "No driving or zone-rule incidents in the last 30 minutes.")}</section>
      <section class="dr-sec"><h3>Coaching and notices received</h3><ul class="dlist dr-msgs">${msgsHtml(d.coaching || [], "No notices sent to this driver yet.")}</ul></section>`;
  }
  function renderProfile() {
    if (!prof.data) return;
    const body = $("dr-body"), top = body.parentElement.scrollTop;
    const scen = $("dr-scen")?.value;
    body.innerHTML = prof.mode === "driver" ? driverHtml(prof.data) : profileHtml(prof.data);
    body.parentElement.scrollTop = top;
    if (scen && $("dr-scen")) $("dr-scen").value = scen;
  }
  async function loadProfile() {
    if (!prof.id) return;
    const id = prof.id, mode = prof.mode;
    try {
      const r = await fetch(`api/${mode}/${encodeURIComponent(id)}`);
      if (prof.id !== id || prof.mode !== mode) return;
      if (r.status === 404) {
        $("dr-body").innerHTML = `<header class="dr-head"><h2 id="dr-title">${esc(id)}</h2><p class="dr-sub">This ${mode} is not on the live feed. Check the ID, or wait for the simulator to start.</p></header>`;
        return;
      }
      prof.data = await r.json();
      renderProfile();
      if (mode === "driver" && prof.data.vehicle) selectVehicle(prof.data.vehicle.vehicle_id);
    } catch (_) { /* keep the last view; the next refresh retries */ }
  }
  const hashFor = (mode, id) => `#${mode === "driver" ? "d" : "v"}=${encodeURIComponent(id)}`;
  function openDrawer(mode, id, fromHash) {
    if (!id) return;
    if (view === "repo") showView("board", true);
    const first = $("drawer").hidden;
    if (first) prof.opener = document.activeElement;
    if (prof.id !== id || prof.mode !== mode) {
      prof.id = id; prof.mode = mode; prof.data = null; prof.fam = "all";
      $("dr-body").innerHTML = `<header class="dr-head"><h2 id="dr-title">${esc(id)}</h2><p class="dr-sub">Loading…</p></header>`;
    }
    $("drawer").hidden = false;
    requestAnimationFrame(() => $("drawer").classList.add("open"));
    document.body.classList.add("drawer-open");
    if (!fromHash && location.hash !== hashFor(mode, id)) history.pushState(null, "", hashFor(mode, id));
    if (mode === "vehicle") focusVehicle(id);
    else { const v = [...state.vehicles.values()].find((x) => x.driver_id === id); if (v) focusVehicle(v.vehicle_id); }
    loadProfile();
    clearInterval(prof.timer);
    prof.timer = setInterval(loadProfile, 10_000);
    if (first) setTimeout(() => $("drawer").querySelector(".dr-panel").focus({ preventScroll: true }), 60);
    drawFleet();
  }
  const openProfile = (id, fromHash) => openDrawer("vehicle", id, fromHash);
  const openDriver = (id, fromHash) => openDrawer("driver", id, fromHash);
  function closeProfile(fromHash, keepFocus) {
    if ($("drawer").hidden) return;
    clearInterval(prof.timer);
    prof.id = null; prof.data = null;
    $("drawer").classList.remove("open");
    document.body.classList.remove("drawer-open");
    setTimeout(() => { if (!prof.id) $("drawer").hidden = true; }, reduceMotion ? 0 : 320);
    selectVehicle(null);
    if (!fromHash && /^#[vd]=/.test(location.hash)) history.pushState(null, "", location.pathname + location.search);
    if (!keepFocus) prof.opener?.focus?.({ preventScroll: true });
    drawFleet();
  }
  let view = "board";
  function routeFromHash() {
    const h = location.hash;
    let m;
    if (h === "#repo") { closeProfile(true, true); showView("repo", true); return; }
    if (view === "repo") showView("board", true);
    if ((m = h.match(/^#v=([^&]+)/))) openProfile(decodeURIComponent(m[1]), true);
    else if ((m = h.match(/^#d=([^&]+)/))) openDriver(decodeURIComponent(m[1]), true);
    else closeProfile(true);
  }
  window.addEventListener("popstate", routeFromHash);
  window.addEventListener("hashchange", routeFromHash);
  let liveTick = 0;
  function liveProfile() {
    if (!prof.id || !prof.data) return;
    const vid = prof.data.vehicle?.vehicle_id;
    const v = vid && state.vehicles.get(vid);
    if (!v) return;
    if (prof.follow && !replay) { const mk = markers.get(vid); if (mk) map.panTo(mk.getLatLng(), { animate: !reduceMotion, duration: 0.8 }); }
    if (++liveTick % 2) return;
    const box = $("dr-stats");
    if (box) box.innerHTML = statsHtml(v, prof.data.history || []);
  }
  $("dr-close").onclick = () => closeProfile();
  $("drawer").addEventListener("change", (e) => {
    if (e.target.id === "dr-follow") prof.follow = e.target.checked;
  });
  $("drawer").addEventListener("click", (e) => {
    const t = e.target;
    const fam = t.closest("[data-fam]");
    if (fam) { prof.fam = fam.dataset.fam; renderProfile(); return; }
    const drv = t.closest("[data-drv]");
    if (drv) { openDriver(drv.dataset.drv); return; }
    const veh = t.closest("[data-veh]");
    if (veh) { openProfile(veh.dataset.veh); return; }
    const inc = t.closest("[data-inc]");
    if (inc) { showIncident(inc.dataset.inc); return; }
    if (t.closest("#dr-feed")) { showInFeed(); return; }
    if (t.closest("#dr-print")) { printReport(); return; }
    if (t.closest("#dr-go")) send({ cmd: "scenario", scenario: $("dr-scen").value, vehicle_id: prof.id }, t.closest("#dr-go"));
  });
  function spot(el) {
    el.classList.remove("spot"); void el.offsetWidth; el.classList.add("spot");
    setTimeout(() => el.classList.remove("spot"), 2200);
    flash(el);
  }
  function showInFeed() {
    const vid = prof.data?.vehicle?.vehicle_id;
    if (!vid) return;
    const fam = prof.fam === "all" ? (prof.mode === "driver" ? "all" : "all") : prof.fam;
    closeProfile(false, true);
    Object.assign(filters, { tab: "incidents", scope: "all", sev: "all", family: fam, vehicle: vid });
    saveFilters(); syncFilterUI(); drawIncidents();
    $("incidents").scrollTop = 0;
    const panel = document.querySelector(".incidents");
    panel.scrollIntoView({ behavior: reduceMotion ? "auto" : "smooth", block: "nearest" });
    const firstCard = $("incidents").firstElementChild;
    if (firstCard) spot(firstCard);
  }
  function showIncident(iid) {
    const i = state.incidents.get(iid);
    closeProfile(false, true);
    Object.assign(filters, { tab: "incidents", sev: "all", family: "all", vehicle: i ? i.vehicle_id : filters.vehicle });
    if (!i || !isLive(i)) filters.scope = "all";
    saveFilters(); syncFilterUI(); drawIncidents();
    const c = cards.get(iid);
    if (!c) return;
    requestAnimationFrame(() => {
      c.el.scrollIntoView({ behavior: reduceMotion ? "auto" : "smooth", block: "center" });
      spot(c.el);
      if (i) focusVehicle(i.vehicle_id);
    });
  }
  function printReport() {
    document.body.classList.add("print-profile");
    $("dr-body").dataset.printed = new Date().toLocaleString();
    const done = () => { document.body.classList.remove("print-profile"); window.removeEventListener("afterprint", done); };
    window.addEventListener("afterprint", done);
    window.print();
    setTimeout(done, 1500);
  }

  // ------------------------------------------------------------------ clock (IST)
  const IST_MS = 330 * 60_000;
  const DAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
  const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  let lastDigital = "";
  function tickClock() {
    const d = new Date(now() + IST_MS);
    const ms = d.getUTCMilliseconds(), sec = d.getUTCSeconds() + (reduceMotion ? 0 : ms / 1000);
    const min = d.getUTCMinutes() + sec / 60, hr = (d.getUTCHours() % 12) + min / 60;
    $("h-sec").setAttribute("transform", `rotate(${(sec * 6).toFixed(2)} 50 50)`);
    $("h-min").setAttribute("transform", `rotate(${(min * 6).toFixed(2)} 50 50)`);
    $("h-hour").setAttribute("transform", `rotate(${(hr * 30).toFixed(2)} 50 50)`);
    const pad = (x) => String(x).padStart(2, "0");
    const h24 = d.getUTCHours(), h12 = h24 % 12 || 12;
    const txt = `${h12}:${pad(d.getUTCMinutes())}|${pad(d.getUTCSeconds())}|${h24 < 12 ? "AM" : "PM"}`;
    if (txt !== lastDigital) {
      lastDigital = txt;
      const [hm, ss, ap] = txt.split("|");
      $("d-time").innerHTML = `${hm}<small>:${ss}</small><em>${ap}</em>`;
      $("d-date").textContent = `${DAYS[d.getUTCDay()]} ${d.getUTCDate()} ${MONTHS[d.getUTCMonth()]}`;
    }
    if (reduceMotion) setTimeout(tickClock, 1000 - ms); else requestAnimationFrame(tickClock);
  }
  tickClock();

  // ------------------------------------------------------------------ pipeline strip
  const STAGE_INFO = {
    "fr-sim": "Simulates 50 synthetic vehicles and publishes raw CAN-style telemetry every second.",
    "fr-normalise": "Validates raw messages and converts them to one schema.",
    "fr-enricher": "Adds health scores, driver scores, range and a trend forecast to every message.",
    "fr-router": "Splits enriched messages into safety, health and position streams.",
    "fr-thermal": "An independent threshold rule (for example pack above 52 °C for 30 s).",
    "fr-geofence": "Checks positions against school zones, the truck no-entry zone and service bays.",
    "fr-merge": "Pairs a prediction with the matching threshold rule to confirm it.",
    "fr-incidents": "Turns detections into incidents, decides who to tell, and tracks the outcome.",
    "fr-dash": "This page. Reads incidents, dispatch and positions from Kafka.",
  };
  const PIPE_PLACE = {
    "fr-sim": [1, 0], "fr-normalise": [2, 0], "fr-enricher": [3, 0], "fr-router": [4, 1], "fr-thermal": [4, 3],
    "fr-geofence": [4, 4], "fr-merge": [5, 2], "fr-incidents": [6, 0], "fr-dash": [7, 0],
  };
  const PIPE_EDGES = [
    { from: "fr-sim", to: "fr-normalise", t: ["vendor"], ms: true, b: "Raw CAN-style frames from the simulated vehicles, in the vendor's own field names." },
    { from: "fr-normalise", to: "fr-enricher", t: ["telemetry"], ms: true, b: "Validated readings in one schema." },
    { from: "fr-enricher", to: "fr-router", t: ["events"], ms: true, b: "Events the enricher detected: harsh driving, overspeed and health trends with a forecast." },
    { from: "fr-enricher", to: "fr-thermal", t: ["enriched"], ms: true, b: "Every enriched reading. The threshold rule watches coolant, battery pack and oil pressure." },
    { from: "fr-enricher", to: "fr-geofence", t: ["enriched"], ms: true, b: "Every enriched reading with its position, checked against the zones." },
    { from: "fr-router", to: "fr-merge", t: ["health"], b: "Health predictions. Merge holds each one until the threshold rule agrees, so the wait here is deliberate." },
    { from: "fr-router", to: "fr-incidents", t: ["safety", "health"], b: "Safety events go straight to the incident engine, and so do health predictions, so a warning never waits for Merge." },
    { from: "fr-thermal", to: "fr-merge", t: ["thermal"], b: "Threshold alerts, used to confirm a matching prediction." },
    { from: "fr-thermal", to: "fr-incidents", t: ["thermal"], b: "Threshold alerts also reach the incident engine on their own." },
    { from: "fr-geofence", to: "fr-incidents", t: ["geofence"], b: "Zone entries, exits and rule breaches." },
    { from: "fr-merge", to: "fr-incidents", t: ["context"], b: "A prediction confirmed by the threshold rule. The incident is marked as confirmed." },
    { from: "fr-incidents", to: "fr-dash", t: ["incidents"], b: "Incident versions, KPI records and the messages sent to drivers, workshops and ops." },
  ];
  const PIPE_LANES = {
    top: { t: ["enriched"], label: "enriched", h: "Live readings", b: "Every enriched reading also goes straight to the incident engine, for vehicle context, and to this page, for the map and the fleet list." },
    bottom: { t: ["dispatch", "control"], label: "ops, back to the simulator", h: "Feedback loop", b: "Driver notices from the incident engine go back to the simulator, so simulated drivers slow down, stop or head to a charger. Scenario commands from this page travel the same way." },
    dash: { t: ["control", "dispatch"], label: "commands, acks", h: "Two-way with the simulator", b: "This page sends scenario commands and ops actions (Take it, Release, notes) to the ops topic. The simulator answers each command with an acknowledgement, and ops actions are read back here so every viewer sees them." },
  };
  const PIPE_ROLE = { "fr-sim": "r-src", "fr-normalise": "r-prep", "fr-enricher": "r-prep", "fr-router": "r-det", "fr-thermal": "r-det",
    "fr-geofence": "r-det", "fr-merge": "r-dec", "fr-incidents": "r-dec", "fr-dash": "r-show" };
  let pipeTopics = {};
  const topicName = (k) => pipeTopics[k] || k;
  function stageNode(p) {
    const t = now();
    const age = p?.last_seen_ms ? Math.max(0, (t - p.last_seen_ms) / 1000) : null;
    const st = age == null ? "idle" : age < 15 ? "ok" : age < 90 ? "warn" : "idle";
    const busy = p && p.rate >= 1;
    const main = busy ? `${p.rate.toFixed(p.rate < 10 ? 1 : 0)} msg/s` : age != null ? `seen ${fmtDur(age)} ago` : "waiting for an alert";
    const proc = p?.p50_proc_ms != null ? (p.p50_proc_ms < 1 ? "under 1 ms in stage" : `${fmtMs(p.p50_proc_ms)} in stage`) : "";
    const status = st === "ok" ? (busy ? `Running, ${p.rate.toFixed(1)} messages a second` : `Active, last message ${fmtDur(age)} ago`)
      : st === "warn" ? `Quiet, last message ${fmtDur(age)} ago` : age != null ? `Idle, last message ${fmtDur(age)} ago` : "Not seen yet. It only handles alerts, so it wakes when one arrives.";
    const facts = [
      p?.p50_proc_ms != null ? `Median time inside the stage: ${p.p50_proc_ms < 1 ? "under 1 ms" : fmtMs(p.p50_proc_ms)}.` : "",
      p?.p50_transit_ms != null ? `Median hop from the previous stage over Kafka: ${fmtMs(p.p50_transit_ms)}.` : "",
    ].filter(Boolean).join(" ");
    const tip = [{ h: STAGE_LABEL[p?.stage] || p?.stage, t: status, b: `${STAGE_INFO[p?.stage] || ""}${facts ? ` ${facts}` : ""}` }];
    return `<div class="stage st-${st}" tabindex="0" data-stage="${esc(p?.stage)}" aria-describedby="pin-tip" data-tip="${esc(JSON.stringify(tip))}"><i></i><b>${esc(STAGE_LABEL[p?.stage] || p?.stage)}</b><span>${esc(main)}</span>${proc ? `<em>${esc(proc)}</em>` : ""}</div>`;
  }
  let pipeSig = "";
  const stageAge = (p) => (p?.last_seen_ms ? (now() - p.last_seen_ms) / 1000 : Infinity);
  function wireTip(h, from, to, topics, body, ms) {
    const names = [...new Set(topics.map(topicName))].join(" and ");
    return esc(JSON.stringify([{ h, t: `${from} to ${to}, on ${names}`, b: `${body}${ms != null ? ` Median hop: ${fmtMs(ms)}.` : ""}` }]));
  }
  function drawPipeline() {
    const by = Object.fromEntries((state.pipeline || []).map((p) => [p.stage, p]));
    if (!state.pipeline?.length) return;
    const nodes = Object.entries(PIPE_PLACE).map(([s, [c, r]]) =>
      stageNode(by[s] || { stage: s }).replace('<div class="stage', `<div role="listitem" style="grid-column:${c};${r ? `grid-row:${r}` : ""}" class="${PIPE_ROLE[s]} ${r ? "" : "span "}stage`)).join("");
    const labels = PIPE_EDGES.map((e, k) => {
      const ms = e.ms ? by[e.to]?.p50_transit_ms : null;
      const tip = wireTip("Kafka topic", STAGE_LABEL[e.from], STAGE_LABEL[e.to], e.t, e.b, ms);
      return `<span class="wire" tabindex="0" data-link="${k}" aria-describedby="pin-tip" data-tip="${tip}">${esc(e.t.join(", "))}${ms != null ? `<small>${esc(fmtMs(ms))}</small>` : ""}</span>`;
    }).join("") + Object.entries(PIPE_LANES).map(([k, l]) => {
      const tip = esc(JSON.stringify([{ h: l.h, t: `On ${[...new Set(l.t.map(topicName))].join(" and ")}`, b: l.b }]));
      return `<span class="wire lane-l" tabindex="0" data-link="${k}" aria-describedby="pin-tip" data-tip="${tip}">${esc(l.label)}</span>`;
    }).join("");
    const live = PIPE_EDGES.map((e) => (stageAge(by[e.from]) < 15 && stageAge(by[e.to]) < 15 ? 1 : 0)).join("");
    const html = `${nodes}${labels}`;
    const sig = html + live;
    if (sig === pipeSig) return;
    pipeSig = sig;
    const hover = tipFor && $("pipeline").contains(tipFor) ? (tipFor.dataset.stage ? `[data-stage="${tipFor.dataset.stage}"]` : `[data-link="${tipFor.dataset.link}"]`) : null;
    $("pipeline").innerHTML = `<svg class="pl-wires" aria-hidden="true"></svg>${html}`;
    pipeLive = { by, live };
    drawWires();
    if (hover) { const el = $("pipeline").querySelector(hover); if (el) showTip(el); else hideTip(); }
  }
  let pipeLive = { by: {}, live: "" };
  function roundPath(pts, r = 8) {
    let d = `M${pts[0][0]},${pts[0][1]}`;
    for (let i = 1; i < pts.length - 1; i++) {
      const [x0, y0] = pts[i - 1], [x1, y1] = pts[i], [x2, y2] = pts[i + 1];
      const r1 = Math.min(r, Math.hypot(x1 - x0, y1 - y0) / 2, Math.hypot(x2 - x1, y2 - y1) / 2);
      const ax = x1 - Math.sign(x1 - x0) * r1, ay = y1 - Math.sign(y1 - y0) * r1;
      const bx = x1 + Math.sign(x2 - x1) * r1, by = y1 + Math.sign(y2 - y1) * r1;
      d += ` L${ax},${ay} Q${x1},${y1} ${bx},${by}`;
    }
    const [lx, ly] = pts[pts.length - 1];
    return `${d} L${lx},${ly}`;
  }
  function drawWires() {
    const grid = $("pipeline"), svg = grid.querySelector(".pl-wires");
    if (!svg) return;
    const g = grid.getBoundingClientRect();
    if (!g.width) return;
    const box = {};
    grid.querySelectorAll(".stage").forEach((el) => {
      const r = el.getBoundingClientRect();
      box[el.dataset.stage] = { l: r.left - g.left, r: r.right - g.left, t: r.top - g.top, b: r.bottom - g.top, cx: (r.left + r.right) / 2 - g.left, cy: (r.top + r.bottom) / 2 - g.top };
    });
    const labels = grid.querySelectorAll(".wire");
    const place = (el, x, y) => { if (el) { el.style.left = `${x}px`; el.style.top = `${y}px`; } };
    const paths = [];
    const flowOn = (k) => pipeLive.live[k] === "1";
    const ARRIVE = { "fr-router>fr-incidents": -16, "fr-merge>fr-incidents": -6, "fr-thermal>fr-incidents": 6, "fr-geofence>fr-incidents": 16,
      "fr-router>fr-merge": -7, "fr-thermal>fr-merge": 7 };
    const mg = box["fr-merge"];
    PIPE_EDGES.forEach((e, k) => {
      const a = box[e.from], b = box[e.to];
      if (!a || !b) return;
      const off = ARRIVE[`${e.from}>${e.to}`] || 0;
      const x1 = a.r + 1, y1 = a.cy, x2 = b.l - 7, y2 = b.cy + off;
      const skip = mg && PIPE_PLACE[e.to][0] - PIPE_PLACE[e.from][0] > 1;
      const sx = skip ? mg.r + 12 : x1;
      const dx = Math.max(20, (x2 - sx) * 0.5);
      const curve = Math.abs(y2 - y1) < 1 ? ` L${x2},${y2}` : ` C${sx + dx},${y1} ${x2 - dx},${y2} ${x2},${y2}`;
      const d = `M${x1},${y1}${skip ? ` L${sx},${y1}` : ""}${curve}`;
      paths.push(`<path d="${d}" marker-end="url(#pl-arrow)"/>`);
      if (flowOn(k)) paths.push(`<path class="flow${e.to === "fr-merge" ? " hot" : ""}" d="${d}"/>`);
      if (skip) place(labels[k], mg.cx, y1);
      else place(labels[k], (x1 + x2) / 2, (y1 + y2) / 2);
    });
    const top = 12, bot = g.height - 13;
    const en = box["fr-enricher"], inc = box["fr-incidents"], da = box["fr-dash"], sim = box["fr-sim"];
    if (en && inc && da && sim) {
      const ex = en.cx, ix = inc.cx - 14, dx = da.cx;
      paths.push(`<path class="lane" d="${roundPath([[ex, en.t - 1], [ex, top], [ix, top], [ix, inc.t - 7]])}" marker-end="url(#pl-arrow)"/>`);
      paths.push(`<path class="lane" d="${roundPath([[ix - 10, top], [dx, top], [dx, da.t - 7]])}" marker-end="url(#pl-arrow)"/>`);
      const sx = sim.cx;
      paths.push(`<path class="lane" d="${roundPath([[ix, inc.b + 1], [ix, bot], [sx, bot], [sx, sim.b + 7]])}" marker-end="url(#pl-arrow)"/>`);
      paths.push(`<path class="lane" d="${roundPath([[dx, da.b + 7], [dx, bot], [ix + 9, bot]])}" marker-start="url(#pl-arrow)" marker-end="url(#pl-arrow)"/>`);
      paths.push(`<path class="lane" d="M${ix + 3},${bot} L${ix - 8},${bot}"/>`);
      const n = PIPE_EDGES.length;
      place(labels[n], (ex + ix) / 2, top);
      place(labels[n + 1], (sx + ix) / 2, bot);
      place(labels[n + 2], (ix + dx) / 2, bot);
    }
    svg.setAttribute("viewBox", `0 0 ${g.width} ${g.height}`);
    svg.innerHTML = `<defs><marker id="pl-arrow" viewBox="0 0 8 8" refX="1" refY="4" markerWidth="7" markerHeight="7" orient="auto-start-reverse" markerUnits="userSpaceOnUse"><path d="M0,0 L8,4 L0,8 z"/></marker></defs>${paths.join("")}`;
  }
  const bezierY = (y1, y2, t) => y1 + (y2 - y1) * (3 * t * t - 2 * t * t * t);
  if (window.ResizeObserver) new ResizeObserver(() => drawWires()).observe($("pipeline"));

  // ------------------------------------------------------------------ authenticated POST
  async function post(path, body) {
    const headers = { "Content-Type": "application/json" };
    if (state.token) headers["X-Control-Token"] = state.token;
    let r = await fetch(path, { method: "POST", headers, body: JSON.stringify(body) });
    if (r.status === 401) {
      const t = prompt("Passphrase for the control buttons (CONTROL_TOKEN on fr-dash):");
      if (!t) return r;
      state.token = t;
      headers["X-Control-Token"] = t;
      r = await fetch(path, { method: "POST", headers, body: JSON.stringify(body) });
    }
    return r;
  }

  // ------------------------------------------------------------------ take, release, note
  let opsName = "";
  try { opsName = localStorage.getItem("fr-ops-name") || ""; } catch (_) { /* storage blocked */ }
  function askName() {
    if (opsName) return opsName;
    const n = (prompt("Your name, shown to other dispatchers on this incident:") || "").trim().slice(0, 40);
    if (n) { opsName = n; try { localStorage.setItem("fr-ops-name", n); } catch (_) { /* storage blocked */ } }
    return opsName;
  }
  let assignQueue = Promise.resolve(), lastAssign = 0;
  function assign(iid, kind, note, btn) {
    const name = askName();
    if (!name) return Promise.resolve(false);
    if (btn) btn.disabled = true;
    const run = async () => {
      for (let tries = 0; tries < 3; tries++) {
        const gap = lastAssign + 1100 - Date.now();
        if (gap > 0) await new Promise((r) => setTimeout(r, gap));
        lastAssign = Date.now();
        try {
          const r = await post(`api/incident/${encodeURIComponent(iid)}/assign`, { kind, name, note: note || "" });
          if (r.ok) return true;
          if (r.status === 429) continue;
          addAck({ ok: false, error: (await r.json().catch(() => ({}))).detail || `HTTP ${r.status}` });
          return false;
        } catch (err) { addAck({ ok: false, error: String(err) }); return false; }
      }
      addAck({ ok: false, error: "Too many actions at once. Try again in a moment." });
      return false;
    };
    const job = assignQueue.then(run);
    assignQueue = job.catch(() => false);
    return job.finally(() => { if (btn) btn.disabled = false; });
  }
  function incidentAction(btn) {
    const card = btn.closest(".inc");
    const iid = card?.dataset.id;
    if (!iid) return;
    const act = btn.dataset.act;
    if (act === "take" || act === "release") { assign(iid, act, "", btn); return; }
    if (act === "note") {
      if (card.querySelector(".note-form")) return;
      const f = document.createElement("form");
      f.className = "note-form";
      f.innerHTML = `<textarea maxlength="280" rows="2" placeholder="What did you do or decide?" aria-label="Note for this incident"></textarea>
        <div><button type="submit" class="mini primary">Save note</button><button type="button" class="mini" data-act="cancel-note">Cancel</button></div>`;
      card.querySelector(".own")?.after(f);
      f.querySelector("textarea").focus();
      f.onsubmit = async (e) => {
        e.preventDefault();
        const ta = f.querySelector("textarea"), v = ta.value.trim();
        if (!v) { ta.focus(); return; }
        ta.readOnly = true;
        const ok = await assign(iid, "note", v, f.querySelector("[type=submit]"));
        if (ok) { f.remove(); return; }
        ta.readOnly = false;
        ta.focus();
      };
      return;
    }
    if (act === "cancel-note") btn.closest(".note-form")?.remove();
  }

  // ------------------------------------------------------------------ timeline tooltip
  const tipEl = $("pin-tip");
  let tipFor = null;
  function showTip(pin) {
    let tips = [];
    try { tips = JSON.parse(pin.dataset.tip || "[]"); } catch (_) { tips = []; }
    if (!tips.length) return;
    tipEl.innerHTML = tips.map((t) => `<div><b>${esc(t.h)}</b><time>${esc(t.t)}</time>${t.b ? `<p>${esc(t.b)}</p>` : ""}</div>`).join("");
    tipEl.hidden = false;
    const r = (pin.classList.contains("pin") ? pin.querySelector("i") : pin).getBoundingClientRect(), w = tipEl.offsetWidth, h = tipEl.offsetHeight;
    let x = r.left + r.width / 2 - w / 2, y = r.top - h - 10;
    x = Math.max(8, Math.min(innerWidth - w - 8, x));
    if (y < 8) y = r.bottom + 10;
    tipEl.style.transform = `translate(${Math.round(x)}px, ${Math.round(y)}px)`;
    tipFor = pin;
  }
  function hideTip() { tipEl.hidden = true; tipFor = null; }
  const TIP_SEL = ".pin, .stage[data-tip], .wire[data-tip]";
  document.addEventListener("pointerover", (e) => { const p = e.target.closest?.(TIP_SEL); if (p) { if (p !== tipFor) showTip(p); } else if (tipFor && !e.target.closest?.(".pin-tip")) hideTip(); });
  document.addEventListener("focusin", (e) => { const p = e.target.closest?.(TIP_SEL); if (p) showTip(p); else if (tipFor) hideTip(); });
  document.addEventListener("click", (e) => {
    const p = e.target.closest?.(TIP_SEL);
    if (p && e.pointerType === "touch") { if (tipFor === p) hideTip(); else showTip(p); }
  });
  window.addEventListener("scroll", hideTip, { passive: true, capture: true });

  // ------------------------------------------------------------------ keyboard
  let kbCard = null;
  function kbSelect(card) {
    if (kbCard) kbCard.classList.remove("kb");
    kbCard = card;
    if (card) card.classList.add("kb");
  }
  function kbMove(d) {
    const list = [...$("incidents").children];
    if (!list.length) return;
    if (filters.tab !== "incidents") setFilter("tab", "incidents");
    const k = kbCard ? list.indexOf(kbCard) : -1;
    const next = list[Math.max(0, Math.min(list.length - 1, k < 0 ? 0 : k + d))];
    kbSelect(next);
    next.scrollIntoView({ behavior: reduceMotion ? "auto" : "smooth", block: "nearest" });
    const i = state.incidents.get(next.dataset.id);
    if (i) focusVehicle(i.vehicle_id);
  }
  document.addEventListener("keydown", (e) => {
    const typing = /^(INPUT|SELECT|TEXTAREA)$/.test(document.activeElement?.tagName || "") || document.activeElement?.isContentEditable;
    if (typing || e.metaKey || e.ctrlKey || e.altKey) return;
    if ($("help").open && e.key !== "?") return;
    const k = e.key;
    if (k === "?") { e.preventDefault(); if ($("help").open) $("help").close(); else $("help").showModal(); }
    else if (k === "j") kbMove(1);
    else if (k === "k") kbMove(-1);
    else if (k === "Enter" && kbCard && document.activeElement === document.body) { const i = state.incidents.get(kbCard.dataset.id); if (i) openProfile(i.vehicle_id); }
    else if (k === "i") setFilter("tab", "incidents");
    else if (k === "f") setFilter("tab", "fleet");
    else if (k === "t") { const order = ["system", "light", "dark"]; setPref(order[(order.indexOf(themePref()) + 1) % 3]); }
    else if (k === "r") toggleReplay();
    else if (k === "h") setLayer("heat", !layers.heat);
    else if (k === "g") showView(view === "repo" ? "board" : "repo");
    else if (k === "Escape") { hideTip(); if (replay) stopReplay(); else if (view === "repo") showView("board"); }
  });

  // ------------------------------------------------------------------ work orders
  let woSig = "";
  function drawOrders() {
    const byWo = new Map();
    for (const d of state.dispatch) if (d.work_order?.wo_id) byWo.set(d.work_order.wo_id, d);
    const cols = { urgent: [], booked: [], closed: [] };
    for (const d of byWo.values()) {
      const i = state.incidents.get(d.incident_id);
      const closed = !i || i.status === "resolved" || (isOpen(i) && !isLive(i));
      const col = closed ? "closed" : d.work_order.priority === "P1" || i.status === "escalated" ? "urgent" : "booked";
      cols[col].push({ d, i });
    }
    for (const k of Object.keys(cols)) cols[k].sort((a, b) => (b.d.ts || 0) - (a.d.ts || 0));
    cols.closed = cols.closed.slice(0, 8);
    const card = ({ d, i }) => {
      const w = d.work_order;
      const age = fmtDur((now() - (d.ts || now())) / 1000);
      const bay = i?.nearest_service?.name;
      return `<li><button type="button" class="wocard" data-veh="${esc(d.vehicle_id)}">
        <span class="wo-top"><b>${esc(w.wo_id)}</b><span class="prio p-${esc(w.priority)}">${esc(w.priority)}</span></span>
        <span class="wo-comp">${esc(human(w.component))}</span>
        <span class="wo-meta">${esc(d.vehicle_id)}${bay ? `, ${esc(bay)}` : ""}, ${i?.status === "resolved" ? `closed ${esc(fmtDur((now() - (i.resolved_ts || now())) / 1000))} ago` : `${esc(age)} ago`}</span></button></li>`;
    };
    const sig = JSON.stringify(Object.values(cols).map((c) => c.map((x) => `${x.d.work_order.wo_id}${x.i?.status}`))) + Math.floor(now() / 30_000);
    if (sig === woSig) return;
    woSig = sig;
    for (const k of Object.keys(cols)) {
      $(`wo-${k}`).innerHTML = cols[k].map(card).join("") || `<li class="none">${k === "closed" ? "Nothing closed yet" : "None"}</li>`;
      $(`wo-n-${k}`).textContent = cols[k].length;
    }
  }
  document.querySelector(".wo-board").addEventListener("click", (e) => { const b = e.target.closest("[data-veh]"); if (b) openProfile(b.dataset.veh); });

  // ------------------------------------------------------------------ KPI trends
  function mergeTrend(points, full) {
    if (!Array.isArray(points)) return;
    if (full) state.trend = points.slice();
    else for (const p of points) if (!state.trend.length || p.ts > state.trend[state.trend.length - 1].ts) state.trend.push(p);
    if (state.trend.length > 120) state.trend.splice(0, state.trend.length - 120);
  }
  function trendPath(vals) {
    const v = vals.map(Number).filter(Number.isFinite);
    if (v.length < 2) return "";
    let min = Math.min(...v), max = Math.max(...v);
    if (max - min < 1e-6) { max += 0.5; min -= 0.5; }
    const step = 100 / (v.length - 1);
    const d = v.map((x, k) => `${k ? "L" : "M"}${(k * step).toFixed(1)} ${(22 - ((x - min) / (max - min)) * 20).toFixed(1)}`).join(" ");
    return `<path class="a" d="${d} L100 24 L0 24 Z"/><path class="l" d="${d}"/>`;
  }
  function drawTrends() {
    const t = state.trend || [];
    const map2 = { "t-open": "open", "t-comp": "compression", "t-prev": "prevented", "t-health": "avg_health" };
    for (const [id, f] of Object.entries(map2)) $(id).innerHTML = trendPath(t.map((p) => p[f]));
  }

  // ------------------------------------------------------------------ map layers
  const groups = { routes: L.layerGroup().addTo(map), zones: L.layerGroup().addTo(map), heat: L.layerGroup() };
  const layers = { routes: true, zones: true, heat: false, halos: true };
  try { Object.assign(layers, JSON.parse(localStorage.getItem("fr-layers") || "{}")); } catch (_) { /* storage blocked */ }
  function setLayer(name, on) {
    layers[name] = on;
    try { localStorage.setItem("fr-layers", JSON.stringify(layers)); } catch (_) { /* storage blocked */ }
    const box = document.querySelector(`[data-layer="${name}"]`);
    if (box) box.checked = on;
    if (groups[name]) { if (on) groups[name].addTo(map); else map.removeLayer(groups[name]); }
    if (name === "heat" && on) drawHeat(true);
    if (name === "halos") drawVehicles(true);
  }
  document.querySelectorAll("[data-layer]").forEach((b) => { b.checked = !!layers[b.dataset.layer]; b.onchange = () => setLayer(b.dataset.layer, b.checked); });
  for (const n of ["routes", "zones", "heat"]) if (!layers[n]) map.removeLayer(groups[n]); else groups[n].addTo(map);
  $("layers-btn").onclick = () => { const m = $("layers-menu"); m.hidden = !m.hidden; $("layers-btn").setAttribute("aria-expanded", String(!m.hidden)); };
  document.addEventListener("click", (e) => { if (!e.target.closest(".layers")) { $("layers-menu").hidden = true; $("layers-btn").setAttribute("aria-expanded", "false"); } });
  let heatSig = "";
  function drawHeat(force) {
    if (!layers.heat) return;
    const pts = [...state.incidents.values()].filter((i) => i.location?.lat != null);
    const sig = pts.map((i) => i.incident_id).join();
    if (sig === heatSig && !force) return;
    heatSig = sig;
    groups.heat.clearLayers();
    for (const i of pts) {
      const tone = css(FAMILY_TONE[FAMILY_GROUP[i.family]] || "--amber");
      for (const [r, o] of [[900, 0.05], [450, 0.09], [180, 0.16]]) {
        L.circle([i.location.lat, i.location.lon], { radius: r, stroke: false, fillColor: tone, fillOpacity: o, interactive: false }).addTo(groups.heat);
      }
    }
  }

  // ------------------------------------------------------------------ zones pane
  const inZone = (z, lat, lon) => (z.polygon && z.polygon.length ? inPoly(lat, lon, z.polygon)
    : z.center && z.radius_m ? distM(lat, lon, z.center[0], z.center[1]) <= z.radius_m : false);
  const ZONE_KIND = { school: "School zone", no_entry: "Truck no-entry", depot: "Depot", service_bay: "Service bay" };
  let zoneTick = 0;
  function drawZones() {
    if (zoneTick++ % 3) return;
    const t = now();
    const rows = state.zones.filter((z) => ZONE_KIND[z.type]).map((z) => {
      const inside = [...state.vehicles.values()].filter((v) => v.lat != null && inZone(z, v.lat, v.lon));
      const incs = [...state.incidents.values()].filter((i) => i.location?.lat != null && t - (i.opened_ts || 0) < STALE_MS && inZone(z, i.location.lat, i.location.lon));
      return { z, inside, incs };
    }).sort((a, b) => b.inside.length + b.incs.length * 2 - (a.inside.length + a.incs.length * 2) || a.z.name.localeCompare(b.z.name));
    $("zone-list").innerHTML = rows.map(({ z, inside, incs }) => `<li class="zrow z-${esc(z.type)}">
      <div class="z-head"><i class="key ${z.type === "school" ? "school" : z.type === "no_entry" ? "noentry" : z.type === "service_bay" ? "bay" : "depot"}"></i>
        <b>${esc(z.name)}</b><span>${esc(ZONE_KIND[z.type])}</span>
        <em>${inside.length} inside${incs.length ? `, <strong>${incs.length} incident${incs.length === 1 ? "" : "s"}</strong>` : ""}</em></div>
      ${inside.length ? `<div class="z-veh">${inside.slice(0, 8).map((v) => `<button type="button" class="vchip st-${vehicleStatus(v)}" data-veh="${esc(v.vehicle_id)}"><i class="dot"></i>${esc(v.vehicle_id)}</button>`).join("")}${inside.length > 8 ? `<span class="more">and ${inside.length - 8} more</span>` : ""}</div>` : ""}
    </li>`).join("");
  }
  $("zone-list").addEventListener("click", (e) => { const b = e.target.closest("[data-veh]"); if (b) openProfile(b.dataset.veh); });

  // ------------------------------------------------------------------ EV panel
  let evTick = 0;
  function drawEV() {
    if (evTick++ % 2) return;
    const evs = [...state.vehicles.values()].filter((v) => v.powertrain === "EV");
    if (!evs.length) { $("ev-body").innerHTML = `<p class="empty">No EV vans on the feed yet.</p>`; return; }
    const bins = [0, 0, 0, 0, 0];
    for (const v of evs) bins[Math.min(4, Math.floor(num(v.energy_pct) / 20))]++;
    const peak = Math.max(1, ...bins);
    const low = evs.filter((v) => num(v.energy_pct) < 30).length;
    const packs = evs.map((v) => num(v.pack_c));
    const hottest = evs.reduce((a, v) => (num(v.pack_c) > num(a.pack_c) ? v : a), evs[0]);
    const lowest = evs.slice().sort((a, b) => num(a.energy_pct) - num(b.energy_pct)).slice(0, 3);
    const bays = state.zones.filter((z) => z.type === "service_bay" && (!z.capabilities?.length || z.capabilities.includes("EV")));
    $("ev-sub").textContent = `${evs.length} vans, average charge ${(evs.reduce((a, v) => a + num(v.energy_pct), 0) / evs.length).toFixed(0)}%`;
    $("ev-body").innerHTML = `<div class="ev-hist" role="img" aria-label="Charge distribution">${bins.map((n, k) => `<div class="ev-bar${k === 0 ? " low" : k === 1 ? " mid" : ""}">
        <span class="n">${n}</span><i style="height:${Math.max(4, (n / peak) * 100)}%"></i><span class="k">${k * 20}–${k * 20 + 20}%</span></div>`).join("")}</div>
      <dl class="ev-facts">
        <div><dt>Below 30% charge</dt><dd class="${low ? "warn" : ""}">${low}</dd></div>
        <div><dt>Average battery pack</dt><dd>${(packs.reduce((a, b) => a + b, 0) / packs.length).toFixed(1)} °C</dd></div>
        <div><dt>Hottest pack</dt><dd class="${statTone("pack_c", num(hottest.pack_c))}"><button type="button" class="idlink" data-veh="${esc(hottest.vehicle_id)}">${esc(hottest.vehicle_id)}</button> ${num(hottest.pack_c).toFixed(1)} °C</dd></div>
      </dl>
      <h3 class="ev-h">Lowest charge</h3>
      <ul class="ev-low">${lowest.map((v) => `<li><button type="button" class="idlink" data-veh="${esc(v.vehicle_id)}">${esc(v.vehicle_id)}</button>
        <span class="bar"><i class="${num(v.energy_pct) < 20 ? "poor" : num(v.energy_pct) < 30 ? "low" : ""}" style="width:${Math.max(2, num(v.energy_pct))}%"></i></span>
        <span>${num(v.energy_pct).toFixed(0)}%, ${num(v.range_km).toFixed(0)} km</span></li>`).join("")}</ul>
      <p class="ev-bays">EV-capable service bays: ${bays.map((z) => esc(z.name)).join(", ") || "none configured"}</p>`;
  }
  $("ev-body").addEventListener("click", (e) => { const b = e.target.closest("[data-veh]"); if (b) openProfile(b.dataset.veh); });

  // ------------------------------------------------------------------ replay
  let replay = null;
  function nearest(rows, t) {
    let lo = 0, hi = rows.length - 1;
    if (hi < 0 || rows[0][0] > t) return null;
    while (lo < hi) { const mid = (lo + hi + 1) >> 1; if (rows[mid][0] <= t) lo = mid; else hi = mid - 1; }
    return rows[lo];
  }
  function renderReplay() {
    if (!replay) return;
    const t = replay.t;
    const open = replay.data.incidents.filter((i) => i.opened_ts <= t && (!i.resolved_ts || i.resolved_ts > t));
    const worst = new Map();
    for (const i of open) worst.set(i.vehicle_id, Math.max(worst.get(i.vehicle_id) || 0, i.severity === "critical" ? 3 : 2));
    for (const [vid, rows] of Object.entries(replay.data.vehicles)) {
      const m = markers.get(vid);
      const p = nearest(rows, t);
      if (!m) continue;
      if (!p) { m.setStyle({ opacity: 0, fillOpacity: 0 }); continue; }
      const w = worst.get(vid) || 0;
      const st = w >= 3 ? "crit" : w >= 2 || num(p[3], 100) < 70 ? "warn" : "ok";
      m.setLatLng([p[1], p[2]]);
      m.setStyle({ radius: st === "ok" ? 4.5 : 7.5, fillColor: palette[st], fillOpacity: 1, opacity: 1 });
      m._st = null;
    }
    $("rp-label").textContent = `Replaying ${clock(t)}, ${open.length} incident${open.length === 1 ? "" : "s"} open`;
    $("rp-range").value = String(t);
  }
  async function startReplay() {
    if (replay) return;
    $("replay-btn").classList.add("on");
    try {
      const data = await (await fetch("api/replay")).json();
      const all = Object.values(data.vehicles).flat().map((r) => r[0]);
      if (all.length < 2) { addAck({ ok: false, error: "Not enough history yet. Replay needs about a minute of data." }); $("replay-btn").classList.remove("on"); return; }
      const t0 = Math.min(...all), t1 = Math.max(...all);
      replay = { data, t0, t1, t: t0, timer: null };
      glides.clear();
      for (const h of halos.values()) map.removeLayer(h);
      halos.clear();
      $("rp-range").min = String(t0); $("rp-range").max = String(t1);
      $("replay").hidden = false;
      document.querySelector(".map-panel").classList.add("replaying");
      renderReplay();
      playReplay(true);
    } catch (err) { addAck({ ok: false, error: String(err) }); $("replay-btn").classList.remove("on"); }
  }
  function playReplay(on) {
    if (!replay) return;
    clearInterval(replay.timer);
    replay.timer = null;
    $("rp-play").classList.toggle("playing", on);
    $("rp-play").setAttribute("aria-label", on ? "Pause" : "Play");
    if (!on) return;
    replay.timer = setInterval(() => {
      replay.t = Math.min(replay.t1, replay.t + 1000);
      renderReplay();
      if (replay.t >= replay.t1) playReplay(false);
    }, 100);
  }
  function stopReplay() {
    if (!replay) return;
    clearInterval(replay.timer);
    replay = null;
    $("replay").hidden = true;
    $("replay-btn").classList.remove("on");
    document.querySelector(".map-panel").classList.remove("replaying");
    for (const v of state.vehicles.values()) { const m = markers.get(v.vehicle_id); if (m && v.lat != null) m.setLatLng([v.lat, v.lon]); }
    drawVehicles(true);
  }
  const toggleReplay = () => (replay ? stopReplay() : startReplay());
  $("replay-btn").onclick = toggleReplay;
  $("rp-live").onclick = stopReplay;
  $("rp-play").onclick = () => playReplay(!replay?.timer);
  $("rp-range").addEventListener("input", (e) => { if (!replay) return; playReplay(false); replay.t = Number(e.target.value); renderReplay(); });

  // ------------------------------------------------------------------ project view (GitHub)
  let repoSlug = "", repoLoaded = false;
  function showView(v, fromHash) {
    if (v === view) return;
    const swap = () => {
      view = v;
      document.body.classList.toggle("view-repo", v === "repo");
      $("project").hidden = v !== "repo";
      const tgl = $("view-toggle");
      const label = v === "repo" ? "Back to the live board" : "Show the project on GitHub";
      tgl.setAttribute("aria-label", label); tgl.title = label;
      tgl.setAttribute("aria-checked", v === "repo" ? "true" : "false");
      if (v === "repo") { closeProfile(true, true); if (!repoLoaded) loadRepo(); window.scrollTo(0, 0); }
      else setTimeout(() => map.invalidateSize(), 50);
    };
    if (document.startViewTransition && !reduceMotion) viewT(swap); else swap();
    if (!fromHash) {
      if (v === "repo") history.pushState(null, "", "#repo");
      else if (location.hash === "#repo") history.pushState(null, "", location.pathname + location.search);
    }
  }
  $("view-toggle").onclick = (e) => {
    const side = e.target.closest(".vs-home") ? "board" : e.target.closest(".vs-gh") ? "repo" : null;
    showView(side || (view === "repo" ? "board" : "repo"));
  };
  const LANG = { Python: "#3572A5", JavaScript: "#f1e05a", TypeScript: "#3178c6", HTML: "#e34c26", CSS: "#663399", Shell: "#89e051", Dockerfile: "#384d54", Makefile: "#427819", Jupyter: "#DA5B0B", Go: "#00ADD8", Rust: "#dea584", Java: "#b07219" };
  const langColor = (n) => LANG[n] || `hsl(${[...n].reduce((a, c) => a + c.charCodeAt(0), 0) % 360} 55% 55%)`;
  const ago = (iso) => { const s = (Date.now() - new Date(iso).getTime()) / 1000; if (s < 60) return "just now"; if (s < 3600) return `${Math.round(s / 60)} min ago`; const n = (v, u) => `${v} ${u}${v === 1 ? "" : "s"} ago`; if (s < 86400) return n(Math.round(s / 3600), "hour"); if (s < 604_800) return n(Math.round(s / 86400), "day"); if (s < 2_629_800) return n(Math.round(s / 604_800), "week"); if (s < 31_557_600) return n(Math.round(s / 2_629_800), "month"); return n(Math.round(s / 31_557_600), "year"); };
  const fmtN = (n) => (n >= 1000 ? `${(n / 1000).toFixed(1)}k` : String(n ?? 0));
  async function gh(path, html) {
    const key = `fr-gh:${repoSlug}:${path}`;
    try { const c = JSON.parse(sessionStorage.getItem(key) || "null"); if (c && Date.now() - c.at < 600_000) return c.v; } catch (_) { /* storage blocked */ }
    const r = await fetch(`https://api.github.com/repos/${repoSlug}${path}`, { headers: { Accept: html ? "application/vnd.github.html+json" : "application/vnd.github+json" } });
    if (!r.ok) { const e = new Error(`HTTP ${r.status}`); e.status = r.status; e.reset = r.headers.get("x-ratelimit-reset"); throw e; }
    const v = html ? await r.text() : await r.json();
    try { sessionStorage.setItem(key, JSON.stringify({ at: Date.now(), v })); } catch (_) { /* storage full or blocked */ }
    return v;
  }
  function cleanReadme(html, branch) {
    const doc = new DOMParser().parseFromString(html, "text/html");
    doc.querySelectorAll("script, iframe, style, object, embed, form, link, meta, base").forEach((n) => n.remove());
    const base = `https://github.com/${repoSlug}`;
    doc.querySelectorAll("*").forEach((el) => {
      for (const a of [...el.attributes]) {
        if (/^on/i.test(a.name)) el.removeAttribute(a.name);
        else if (["href", "src"].includes(a.name) && /^\s*javascript:/i.test(a.value)) el.removeAttribute(a.name);
      }
    });
    doc.querySelectorAll("a[href]").forEach((a) => {
      const h = a.getAttribute("href");
      if (h.startsWith("#")) { a.dataset.anchor = h.slice(1); a.removeAttribute("href"); a.setAttribute("role", "link"); a.tabIndex = 0; return; }
      if (h.startsWith("/")) a.href = `https://github.com${h}`;
      else if (!/^[a-z]+:/i.test(h)) a.href = `${base}/blob/${branch}/${h.replace(/^\.\//, "")}`;
      a.target = "_blank"; a.rel = "noopener noreferrer";
    });
    doc.querySelectorAll("img[src]").forEach((img) => {
      const s2 = img.getAttribute("src");
      if (s2.startsWith("/")) img.src = `https://github.com${s2}`;
      else if (!/^[a-z]+:/i.test(s2)) img.src = `https://raw.githubusercontent.com/${repoSlug}/${branch}/${s2.replace(/^\.\//, "")}`;
      img.loading = "lazy"; img.decoding = "async";
    });
    doc.querySelectorAll("pre").forEach((pre) => {
      const wrap = doc.createElement("div"); wrap.className = "code-wrap";
      const btn = doc.createElement("button"); btn.type = "button"; btn.className = "copy"; btn.textContent = "Copy";
      pre.replaceWith(wrap); wrap.append(btn, pre);
    });
    return doc.body.innerHTML;
  }
  const skel = (n, cls = "") => Array.from({ length: n }, () => `<span class="sk ${cls}"></span>`).join("");
  function repoError(e) {
    if (e.status === 404) return "This repository is private or does not exist yet, so GitHub will not show it to the page.";
    if (e.status === 403) return `GitHub's hourly limit for anonymous requests was reached. Try again${e.reset ? ` after ${new Date(e.reset * 1000).toLocaleTimeString()}` : " later"}.`;
    return `GitHub could not be reached (${esc(e.message)}). Check the connection and reload.`;
  }
  async function loadRepo() {
    repoLoaded = true;
    const p = $("project");
    p.innerHTML = `<div class="pj">
      <header class="pj-head reveal"><div class="pj-id">${skel(1, "avatar")}<div>${skel(1, "line w40")}${skel(1, "line w70")}</div></div></header>
      <div class="pj-grid"><div class="pj-main"><section class="pj-card reveal">${skel(5, "line")}</section><article class="pj-card readme reveal">${skel(9, "line")}</article></div>
      <aside class="pj-side"><section class="pj-card reveal">${skel(4, "line")}</section><section class="pj-card reveal">${skel(3, "line")}</section></aside></div></div>`;
    let repo;
    try { repo = await gh(""); } catch (e) {
      p.innerHTML = `<div class="pj"><div class="pj-card pj-err"><h2>Project on GitHub</h2><p>${repoError(e)}</p>
        <a class="pj-btn" href="https://github.com/${esc(repoSlug)}" target="_blank" rel="noopener noreferrer">Open ${esc(repoSlug)} on GitHub</a></div></div>`;
      repoLoaded = false;
      return;
    }
    const branch = repo.default_branch;
    const [langs, commits, contribs, releases, files, readme] = await Promise.allSettled([
      gh("/languages"), gh("/commits?per_page=100"), gh("/contributors?per_page=12"), gh("/releases?per_page=5"), gh("/contents/"), gh("/readme", true),
    ]);
    const ok = (r) => (r.status === "fulfilled" ? r.value : null);
    const L2 = ok(langs) || {}, C = ok(commits) || [], P = ok(contribs) || [], R = ok(releases) || [], F = ok(files) || [], M = ok(readme);
    const total = Object.values(L2).reduce((a, b) => a + b, 0) || 1;
    const langList = Object.entries(L2).sort((a, b) => b[1] - a[1]);
    const days = Array.from({ length: 30 }, (_, k) => { const d = new Date(); d.setHours(0, 0, 0, 0); d.setDate(d.getDate() - (29 - k)); return { d, n: 0 }; });
    for (const c of C) { const t = new Date(c.commit?.author?.date || c.commit?.committer?.date); t.setHours(0, 0, 0, 0); const k = days.findIndex((x) => x.d.getTime() === t.getTime()); if (k >= 0) days[k].n++; }
    const peak = Math.max(1, ...days.map((x) => x.n));
    const recent = days.reduce((a, x) => a + x.n, 0);
    const stat = (n, label, icon) => `<div class="pj-stat"><svg viewBox="0 0 24 24" aria-hidden="true">${icon}</svg><b data-count="${n}">${fmtN(n)}</b><span>${label}</span></div>`;
    p.innerHTML = `<div class="pj">
      <header class="pj-head reveal">
        <div class="pj-id"><img class="pj-avatar" src="${esc(repo.owner?.avatar_url)}&s=96" alt="" width="48" height="48">
          <div><p class="pj-owner"><a href="${esc(repo.owner?.html_url)}" target="_blank" rel="noopener noreferrer">${esc(repo.owner?.login)}</a> / </p>
          <h1 class="pj-name">${esc(repo.name)} <span class="pj-vis">${esc(repo.visibility || (repo.private ? "private" : "public"))}</span></h1></div></div>
        ${repo.description ? `<p class="pj-desc">${esc(repo.description)}</p>` : ""}
        ${repo.topics?.length ? `<div class="pj-topics">${repo.topics.map((t) => `<span>${esc(t)}</span>`).join("")}</div>` : ""}
        <div class="pj-actions">
          <a class="pj-btn primary" href="${esc(repo.html_url)}" target="_blank" rel="noopener noreferrer"><svg viewBox="0 0 16 16" aria-hidden="true"><path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38v-1.49c-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82a7.6 7.6 0 0 1 4 0c1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48v2.2c0 .21.15.46.55.38A8 8 0 0 0 16 8c0-4.42-3.58-8-8-8Z"/></svg>Open on GitHub</a>
          <button class="pj-btn" type="button" data-copy="${esc(repo.clone_url)}">Copy clone URL</button>
          ${repo.homepage ? `<a class="pj-btn" href="${esc(repo.homepage)}" target="_blank" rel="noopener noreferrer">Website</a>` : ""}
        </div>
        <div class="pj-stats">
          ${stat(repo.stargazers_count, "stars", '<path d="m12 3 2.7 5.6 6.1.9-4.4 4.3 1 6.1-5.4-2.9-5.4 2.9 1-6.1-4.4-4.3 6.1-.9Z"/>')}
          ${stat(repo.forks_count, "forks", '<circle cx="6" cy="5" r="2"/><circle cx="18" cy="5" r="2"/><circle cx="12" cy="19" r="2"/><path d="M6 7v2a3 3 0 0 0 3 3h6a3 3 0 0 0 3-3V7M12 12v5"/>')}
          ${stat(repo.subscribers_count ?? repo.watchers_count, "watching", '<path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7S2 12 2 12Z"/><circle cx="12" cy="12" r="3"/>')}
          ${stat(repo.open_issues_count, "open issues", '<circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="1.5"/>')}
          ${stat(C.length >= 100 ? 100 : C.length, C.length >= 100 ? "recent commits" : "commits", '<circle cx="12" cy="12" r="3.5"/><path d="M2 12h6.5M15.5 12H22"/>')}
        </div>
      </header>
      <div class="pj-grid">
        <div class="pj-main">
          <section class="pj-card reveal">
            <div class="pj-h"><h2>Activity</h2><span>${recent} commit${recent === 1 ? "" : "s"} in the last 30 days, last push ${esc(ago(repo.pushed_at))}</span></div>
            <div class="pj-activity" role="img" aria-label="Commits per day over the last 30 days">${days.map((x) => `<i style="--h:${(x.n / peak).toFixed(3)}" title="${x.d.toLocaleDateString()}: ${x.n} commit${x.n === 1 ? "" : "s"}" class="${x.n ? "" : "zero"}"></i>`).join("")}</div>
            <ol class="pj-commits">${C.slice(0, 12).map((c) => `<li>
              ${c.author?.avatar_url ? `<img src="${esc(c.author.avatar_url)}&s=48" alt="" width="24" height="24" loading="lazy">` : `<span class="noav"></span>`}
              <a class="msg" href="${esc(c.html_url)}" target="_blank" rel="noopener noreferrer">${esc((c.commit?.message || "").split("\n")[0])}</a>
              <span class="who">${esc(c.author?.login || c.commit?.author?.name || "")}, ${esc(ago(c.commit?.author?.date))}</span>
              <a class="sha" href="${esc(c.html_url)}" target="_blank" rel="noopener noreferrer">${esc(c.sha.slice(0, 7))}</a></li>`).join("") || `<li class="none">No commits returned.</li>`}</ol>
          </section>
          <article class="pj-card readme reveal">
            <div class="pj-h"><h2>README</h2>${M ? `<a href="${esc(repo.html_url)}#readme" target="_blank" rel="noopener noreferrer">View on GitHub</a>` : ""}</div>
            <div class="md">${M ? cleanReadme(M, branch) : `<p class="none">This repository has no README yet.</p>`}</div>
          </article>
        </div>
        <aside class="pj-side">
          <section class="pj-card reveal"><h2>About</h2><dl class="pj-about">
            ${repo.license?.name ? `<div><dt>Licence</dt><dd>${esc(repo.license.name)}</dd></div>` : ""}
            <div><dt>Default branch</dt><dd><code>${esc(branch)}</code></dd></div>
            <div><dt>Created</dt><dd>${esc(new Date(repo.created_at).toLocaleDateString())}</dd></div>
            <div><dt>Last push</dt><dd>${esc(ago(repo.pushed_at))}</dd></div>
            <div><dt>Size</dt><dd>${(repo.size / 1024).toFixed(1)} MB</dd></div>
          </dl></section>
          ${langList.length ? `<section class="pj-card reveal"><h2>Languages</h2>
            <div class="pj-langbar">${langList.map(([n, b]) => `<i style="width:${((b / total) * 100).toFixed(2)}%;background:${langColor(n)}" title="${esc(n)}"></i>`).join("")}</div>
            <ul class="pj-langs">${langList.map(([n, b]) => `<li><i style="background:${langColor(n)}"></i>${esc(n)}<span>${((b / total) * 100).toFixed(1)}%</span></li>`).join("")}</ul></section>` : ""}
          ${P.length ? `<section class="pj-card reveal"><h2>Contributors</h2><ul class="pj-people">${P.map((u) => `<li><a href="${esc(u.html_url)}" target="_blank" rel="noopener noreferrer"><img src="${esc(u.avatar_url)}&s=64" alt="" width="32" height="32" loading="lazy">
            <span>${esc(u.login)}</span><em>${u.contributions} commit${u.contributions === 1 ? "" : "s"}</em></a></li>`).join("")}</ul></section>` : ""}
          ${R.length ? `<section class="pj-card reveal"><h2>Releases</h2><ul class="pj-rel">${R.map((r) => `<li><a href="${esc(r.html_url)}" target="_blank" rel="noopener noreferrer"><b>${esc(r.name || r.tag_name)}</b></a><span>${esc(r.tag_name)}, ${esc(ago(r.published_at || r.created_at))}</span></li>`).join("")}</ul></section>` : ""}
          ${Array.isArray(F) && F.length ? `<section class="pj-card reveal"><h2>Files</h2><ul class="pj-files">${F.slice().sort((a, b) => (a.type === b.type ? a.name.localeCompare(b.name) : a.type === "dir" ? -1 : 1)).map((f) => `<li><a href="${esc(f.html_url)}" target="_blank" rel="noopener noreferrer">
            <svg viewBox="0 0 24 24" aria-hidden="true">${f.type === "dir" ? '<path class="fill" d="M3 6.5A1.5 1.5 0 0 1 4.5 5h4.6l2 2h8.4A1.5 1.5 0 0 1 21 8.5v9a1.5 1.5 0 0 1-1.5 1.5h-15A1.5 1.5 0 0 1 3 17.5Z"/>' : '<path d="M6 3h8l4 4v14H6Z"/><path d="M14 3v4h4"/>'}</svg>${esc(f.name)}</a></li>`).join("")}</ul></section>` : ""}
        </aside>
      </div></div>`;
    if (!reduceMotion) {
      p.querySelectorAll(".reveal").forEach((el, k) => el.animate([{ opacity: 0, transform: "translateY(10px)" }, { opacity: 1, transform: "none" }], { duration: 460, delay: 60 * k, easing: EASE, fill: "backwards" }));
      p.querySelectorAll("[data-count]").forEach((b) => {
        const to = Number(b.dataset.count), t0 = performance.now();
        if (!(to > 1)) return;
        const step = (ts) => { const k = Math.min(1, (ts - t0) / 700); b.textContent = fmtN(Math.round(to * (1 - Math.pow(1 - k, 3)))); if (k < 1) requestAnimationFrame(step); };
        requestAnimationFrame(step);
      });
    }
  }
  $("project").addEventListener("click", async (e) => {
    const cp = e.target.closest("[data-copy], .copy");
    if (cp) {
      const text = cp.dataset.copy || cp.parentElement.querySelector("pre")?.innerText || "";
      try { await navigator.clipboard.writeText(text); const old = cp.textContent; cp.textContent = "Copied"; setTimeout(() => { cp.textContent = old; }, 1400); } catch (_) { /* clipboard blocked */ }
      return;
    }
    const a = e.target.closest("[data-anchor]");
    if (a) {
      const id = a.dataset.anchor;
      const target = document.getElementById(`user-content-${id}`) || document.getElementById(id) || [...$("project").querySelectorAll(".md h1, .md h2, .md h3, .md h4")].find((h) => h.textContent.trim().toLowerCase().replace(/[^\w]+/g, "-").replace(/^-|-$/g, "") === id);
      target?.scrollIntoView({ behavior: reduceMotion ? "auto" : "smooth", block: "start" });
    }
  });

  // ------------------------------------------------------------------ boot
  fetch("api/config").then((r) => r.json()).then((cfg) => {
    $("ctl-topic").textContent = cfg.control_topic;
    $("attrib").textContent = cfg.attribution;
    state.zones = cfg.zones || [];
    repoSlug = cfg.github_repo || "";
    pipeTopics = cfg.topics || {};
    pipeSig = "";
    drawPipeline();
    if (!repoSlug) $("view-toggle").hidden = true;
    if (location.hash === "#repo") showView("repo", true);
    const bounds = L.latLngBounds([]);
    const ROUTE_TONES = ["coolant", "ev", "sky", "rose"];
    cfg.routes.forEach((r, n) => {
      const tone = () => palette[ROUTE_TONES[n % ROUTE_TONES.length]];
      const glow = () => ({ color: tone(), weight: 9, opacity: theme() === "dark" ? 0.22 : 0.16, lineCap: "round", lineJoin: "round" });
      const core = () => ({ color: tone(), weight: 2.6, opacity: theme() === "dark" ? 0.9 : 0.85, lineCap: "round", lineJoin: "round" });
      overlays.push({ layer: L.polyline(r.points, glow()).addTo(groups.routes), style: glow });
      const line = L.polyline(r.points, core()).addTo(groups.routes);
      overlays.push({ layer: line, style: core });
      bounds.extend(line.getBounds());
    });
    if (bounds.isValid()) map.fitBounds(bounds, { padding: [24, 24] });
    for (const z of cfg.zones) {
      const extra = z.rule?.speed_cap_kmh ? `, limit ${z.rule.speed_cap_kmh} km/h` : z.rule?.vehicle_classes ? ", closed to trucks" : "";
      let style = null, make = null;
      if (z.type === "school") { style = () => ({ color: palette.school, weight: 1.2, opacity: 0.85, fillColor: palette.school, fillOpacity: 0.16 }); make = (s) => L.circle(z.center, { radius: z.radius_m, ...s }); }
      else if (z.type === "no_entry") { style = () => ({ color: palette.crit, weight: 1.6, dashArray: "7 5", fillColor: palette.crit, fillOpacity: 0.08 }); make = (s) => L.polygon(z.polygon, s); }
      else if (z.type === "service_bay") { style = () => ({ radius: 6, color: "#4e8cff", weight: 2, fillColor: palette.panel, fillOpacity: 1 }); make = (s) => L.circleMarker(z.center, s); }
      else if (z.type === "depot") { style = () => ({ color: palette.haze, weight: 1, fillOpacity: 0.06 }); make = (s) => L.circle(z.center, { radius: z.radius_m, ...s }); }
      if (!make) continue;
      const layer = make(style()).bindTooltip(esc(`${z.name}${extra}`)).addTo(groups.zones);
      overlays.push({ layer, style });
    }
    const box = $("scenarios");
    const offered = new Set(cfg.scenarios);
    for (const [title, fam, names] of GROUPS) {
      const list = names.filter((n) => offered.has(n));
      if (!list.length) continue;
      const g = document.createElement("div");
      g.className = "group";
      g.innerHTML = `<h3>${esc(title)}</h3><div></div>`;
      for (const s of list) {
        const b = document.createElement("button");
        b.type = "button";
        b.className = `run-btn fam-${fam}`;
        b.textContent = SCEN[s] || s;
        b.onclick = () => send({ cmd: "scenario", scenario: s }, b);
        g.lastElementChild.appendChild(b);
      }
      box.appendChild(g);
    }
  }).catch(() => {});

  $("reel").onclick = (e) => { setReel(!reelOn); send({ cmd: "reel", on: reelOn }, e.currentTarget); };
  $("clear").onclick = (e) => send({ cmd: "clear" }, e.currentTarget);
  $("incidents").addEventListener("click", (e) => {
    const t = e.target;
    const drv = t.closest("[data-drv]"), veh = t.closest("[data-veh]"), act = t.closest("[data-act]");
    if (drv) { openDriver(drv.dataset.drv); return; }
    if (veh) { openProfile(veh.dataset.veh); return; }
    if (act) { incidentAction(act); return; }
    if (t.closest("button, a, summary, details, textarea, input, form, .pin")) return;
    const card = t.closest(".inc");
    const i = card && state.incidents.get(card.dataset.id);
    if (i) { focusVehicle(i.vehicle_id); kbSelect(card); }
  });
  $("drivers").addEventListener("click", (e) => {
    const li = e.target.closest("li[data-veh]");
    const v = li && state.vehicles.get(li.dataset.veh);
    if (v?.driver_id) openDriver(v.driver_id);
  });
  ["cost", "downtime"].forEach((id) => $(id).addEventListener("input", () => drawKpis()));
  syncFilterUI();
  setInterval(tickRaces, 1000);
  connect();
})();
