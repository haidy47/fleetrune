/* Fleetrune live operations UI. Plain JS, no build step. */
(() => {
  "use strict";

  const $ = (id) => document.getElementById(id);
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const fmtMs = (ms) => (ms == null ? "–" : ms < 1000 ? `${Math.round(ms)} ms` : `${(ms / 1000).toFixed(1)} s`);
  const fmtDur = (s) => {
    if (s == null) return "–";
    s = Math.max(0, Math.round(s));
    const m = Math.floor(s / 60), r = s % 60;
    return m ? `${m}m ${String(r).padStart(2, "0")}s` : `${r}s`;
  };
  const clock = (ts) => (ts ? new Date(ts).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" }) : "");
  const SCEN = {
    overheat: ["🌡️", "Engine overheat"], compound: ["⚠️", "Overheat + driver ignores"], oil_leak: ["🛢️", "Oil leak"],
    ev_thermal: ["🔋", "EV battery thermal"], low_energy: ["🪫", "EV low charge"], harsh_driver: ["🚨", "Harsh driver"],
    school_speeding: ["🏫", "School-zone speeding"], no_entry_breach: ["⛔", "HGV no-entry breach"],
  };
  const STAGE_LABEL = {
    "fr-sim": "Simulator", "fr-normalise": "Normalise", "fr-enricher": "Enricher", "fr-geofence": "Geofence",
    "fr-router": "Split/route", "fr-thermal": "Threshold alert", "fr-merge": "Merge", "fr-incidents": "Incident engine",
    "fr-dash": "Dashboard",
  };

  const state = { vehicles: new Map(), incidents: new Map(), dispatch: [], kpi: {}, skew: 0, filter: "active", token: null };
  try { state.token = localStorage.getItem("fr-token"); } catch (_) { /* storage blocked */ }

  // ------------------------------------------------------------------ map
  const map = L.map("map", { zoomControl: true, preferCanvas: true }).setView([12.97, 77.6], 11);
  L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
    maxZoom: 19, className: "dark-tiles",
    attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors',
  }).addTo(map);
  const markers = new Map();

  function vehicleStatus(v) {
    let worst = 0;
    for (const inc of state.incidents.values()) {
      if (inc.vehicle_id !== v.vehicle_id || !["open", "escalated"].includes(inc.status)) continue;
      worst = Math.max(worst, inc.severity_level || 2);
    }
    if (worst >= 3) return "crit";
    if (worst >= 2 || (v.health_score ?? 100) < 70) return "warn";
    return "ok";
  }
  const COLORS = { ok: "#2fbf71", warn: "#f2a93b", crit: "#ef4f4f" };

  function popupHtml(v) {
    const rows = [
      ["Vehicle", `${v.vehicle_id} · ${v.vehicle_class} ${v.powertrain}`], ["Driver", v.driver_id],
      ["Speed", `${(v.speed_kmh ?? 0).toFixed(0)} km/h`],
      v.powertrain === "EV" ? ["HV pack", `${(v.pack_c ?? 0).toFixed(1)} °C`] : ["Coolant", `${(v.coolant_c ?? 0).toFixed(1)} °C`],
      v.powertrain === "EV" ? ["Charge", `${(v.energy_pct ?? 0).toFixed(0)}% · ~${(v.range_km ?? 0).toFixed(0)} km`] : ["Oil", `${(v.oil_bar ?? 0).toFixed(2)} bar`],
      ["Health", `${(v.health_score ?? 0).toFixed(0)} / 100`], ["Driver score", `${(v.driver_score ?? 0).toFixed(0)}`],
    ];
    if (v.forecast_ttt_s > 0) rows.push(["Forecast", `${v.forecast_signal} limit in ${fmtDur(v.forecast_ttt_s)}`]);
    if (v.dtc) rows.push(["DTC", v.dtc]);
    return `<table class="vtip">${rows.map(([k, val]) => `<tr><td>${esc(k)}</td><td>${esc(val)}</td></tr>`).join("")}</table>`;
  }

  function drawVehicles() {
    for (const v of state.vehicles.values()) {
      if (v.lat == null) continue;
      const st = vehicleStatus(v);
      let m = markers.get(v.vehicle_id);
      const style = { radius: st === "ok" ? 5 : 8, color: v.powertrain === "EV" ? "#9b7bff" : "#0b1016", weight: v.powertrain === "EV" ? 2.5 : 1,
        fillColor: COLORS[st], fillOpacity: 0.95 };
      if (!m) {
        m = L.circleMarker([v.lat, v.lon], style).addTo(map);
        m.bindPopup(() => popupHtml(state.vehicles.get(v.vehicle_id) || v));
        markers.set(v.vehicle_id, m);
      } else {
        m.setLatLng([v.lat, v.lon]);
        m.setStyle(style);
        if (st !== "ok") m.bringToFront();
      }
    }
  }

  function focusVehicle(id) {
    const m = markers.get(id);
    if (!m) return;
    map.flyTo(m.getLatLng(), 15, { duration: 0.8 });
    setTimeout(() => m.openPopup(), 850);
  }

  // ------------------------------------------------------------------ incidents
  function waterfall(trace, receivedTs) {
    if (!Array.isArray(trace) || trace.length < 2) return "";
    const hops = trace.filter((h) => h && h.out);
    const rows = [];
    for (let i = 1; i < hops.length; i++) {
      const prev = hops[i - 1], h = hops[i];
      const transit = h.in != null ? Math.max(0, h.in - prev.out) : null;
      const proc = h.in != null ? Math.max(0, h.out - h.in) : Math.max(0, h.out - prev.out);
      if (transit != null) rows.push({ label: `→ ${STAGE_LABEL[h.s] || h.s}`, ms: transit, kind: "transit" });
      rows.push({ label: STAGE_LABEL[h.s] || h.s, ms: proc, kind: "proc" });
    }
    if (receivedTs) rows.push({ label: "→ Dashboard", ms: Math.max(0, receivedTs - hops[hops.length - 1].out), kind: "transit" });
    const total = Math.max(1, rows.reduce((a, r) => a + r.ms, 0));
    return `<div class="wf">${rows.map((r) => `<div class="wf-row"><span>${esc(r.label)}</span>
      <div class="wf-bar ${r.kind}" style="width:${Math.max(1, (r.ms / total) * 100)}%"></div><span>${fmtMs(r.ms)}</span></div>`).join("")}
      <div class="wf-row"><span><b>end-to-end</b></span><span></span><span><b>${fmtMs(total)}</b></span></div></div>`;
  }

  function incidentCard(i) {
    const now = Date.now() + state.skew;
    const active = ["open", "escalated"].includes(i.status);
    const eta = i.eta_failure_ts && active && i.eta_failure_ts > now ? i.eta_failure_ts - now : null;
    const disp = state.dispatch.filter((d) => d.incident_id === i.incident_id);
    const wo = disp.find((d) => d.work_order);
    const chips = [
      i.corroborated ? `<span class="chip good">✓ corroborated by threshold rule</span>` : "",
      disp.some((d) => d.channel === "driver") ? `<span class="chip">📟 driver notified</span>` : "",
      wo ? `<span class="chip">🔧 ${esc(wo.work_order.wo_id)} · ${esc(wo.work_order.priority)}</span>` : "",
      i.lead_time_s ? `<span class="chip good">predicted ${fmtDur(i.lead_time_s)} before fault code</span>` : "",
      `<span class="chip">${i.raw_event_count} raw event${i.raw_event_count === 1 ? "" : "s"}</span>`,
      i.nearest_service ? `<span class="chip">📍 ${esc(i.nearest_service.name)} · ${i.nearest_service.km} km</span>` : "",
    ].join("");
    const ev = (i.evidence || []).slice().reverse().map((e) => `<li><b>${esc(clock(e.ts))}</b> ${esc(e.type)} — ${esc(e.detail)}
      ${e.via && e.via.length ? `<div class="via">via ${e.via.map((s) => esc(STAGE_LABEL[s] || s)).join(" → ")}</div>` : ""}</li>`).join("");
    const fresh = !seenCards.has(i.incident_id);
    seenCards.add(i.incident_id);
    return `<article class="card ${esc(i.severity)} ${esc(i.status)}${fresh ? " fresh" : ""}" data-id="${esc(i.incident_id)}">
      <div class="c-top"><span class="c-title">${esc(i.title)}</span><span class="st ${esc(i.status)}">${esc(i.status)}</span></div>
      <div class="c-veh" data-veh="${esc(i.vehicle_id)}">${esc(i.vehicle_id)} · ${esc(i.driver_id || "")} · ${esc(clock(i.opened_ts))}
        ${eta ? ` · failure in <span class="countdown" data-eta="${i.eta_failure_ts}">${fmtDur(eta / 1000)}</span>` : ""}</div>
      <div class="c-detail">${esc(i.detail)}</div>
      <div class="c-action">${esc(i.action)}</div>
      <div class="chips">${chips}</div>
      <details><summary>Evidence chain &amp; latency</summary><ul class="evidence">${ev}</ul>
        ${waterfall(i._trace, i.dash_received_ts)}</details>
    </article>`;
  }

  const openDetails = new Set();
  const seenCards = new Set();
  function drawIncidents() {
    const box = $("incidents");
    box.querySelectorAll("details[open]").forEach((d) => openDetails.add(d.closest(".card").dataset.id));
    box.querySelectorAll("details:not([open])").forEach((d) => openDetails.delete(d.closest(".card").dataset.id));
    let list = [...state.incidents.values()];
    if (state.filter === "active") list = list.filter((i) => ["open", "escalated"].includes(i.status) || Date.now() - (i.updated_ts || 0) < 90_000);
    list.sort((a, b) => {
      const ra = ["open", "escalated"].includes(a.status) ? 0 : 1, rb = ["open", "escalated"].includes(b.status) ? 0 : 1;
      return ra - rb || (b.severity_level || 0) - (a.severity_level || 0) || (b.updated_ts || 0) - (a.updated_ts || 0);
    });
    box.innerHTML = list.length ? list.slice(0, 40).map(incidentCard).join("") : `<p class="empty">No ${state.filter === "active" ? "active " : ""}incidents. Inject a scenario below.</p>`;
    box.querySelectorAll(".card").forEach((c) => { if (openDetails.has(c.dataset.id)) c.querySelector("details").open = true; });
  }

  // ------------------------------------------------------------------ panels
  function drawKpis(latency = state.latency, rate = state.rate) {
    state.latency = latency; state.rate = rate;
    const vs = [...state.vehicles.values()];
    const ev = vs.filter((v) => v.powertrain === "EV").length;
    $("k-veh").textContent = vs.length;
    $("k-veh-sub").textContent = `${vs.length - ev} ICE trucks · ${ev} EV vans`;
    const active = [...state.incidents.values()].filter((i) => ["open", "escalated"].includes(i.status));
    $("k-open").textContent = active.length;
    $("k-crit").textContent = `${active.filter((i) => i.severity === "critical").length} critical`;
    const k = state.kpi || {};
    $("k-comp").textContent = k.compression_ratio ? `${k.compression_ratio}×` : "–";
    $("k-comp-sub").textContent = `${k.raw_events ?? 0} detections → ${k.incidents_opened ?? 0} incidents`;
    $("k-prev").textContent = k.failures_prevented ?? 0;
    $("k-prev-sub").textContent = `${k.failures_occurred ?? 0} fault codes occurred`;
    $("k-warn").textContent = k.median_warning_s ? fmtDur(k.median_warning_s) : "–";
    $("k-lead").textContent = `lead before fault code: ${k.median_lead_time_s ? fmtDur(k.median_lead_time_s) : "–"}`;
    const avg = (f) => (vs.length ? vs.reduce((a, v) => a + (v[f] ?? 0), 0) / vs.length : null);
    const h = avg("health_score"), d = avg("driver_score");
    $("k-health").textContent = h == null ? "–" : `${h.toFixed(0)}%`;
    $("k-driver").textContent = `avg driver score ${d == null ? "–" : d.toFixed(0)}`;
    $("p50").textContent = fmtMs(latency?.p50_ms);
    $("p95").textContent = fmtMs(latency?.p95_ms);
    $("rate").textContent = rate ?? 0;
    const cost = Number($("cost").value) || 0, hrs = Number($("downtime").value) || 0, prev = k.failures_prevented || 0;
    $("i-cost").textContent = `₹${(prev * cost).toLocaleString("en-IN")}`;
    $("i-hours").textContent = `${prev * hrs} h`;
    $("i-alerts").textContent = Math.max(0, (k.raw_events || 0) - (k.incidents_opened || 0));
  }

  function drawDispatch() {
    $("dispatch").innerHTML = state.dispatch.slice(-50).reverse().map((d) => `<li><span class="ch ${esc(d.channel)}">${esc(d.channel)}</span>
      <div>${esc(d.text)}${d.work_order ? ` <b>${esc(d.work_order.wo_id)}</b> (${esc(d.work_order.priority)}, ${esc(d.work_order.component)})` : ""}
      <div class="meta">${esc(d.vehicle_id)} · ${esc(clock(d.ts))}</div></div></li>`).join("");
  }

  function drawDrivers() {
    const vs = [...state.vehicles.values()].sort((a, b) => (a.driver_score ?? 100) - (b.driver_score ?? 100)).slice(0, 8);
    $("drivers").innerHTML = vs.map((v) => `<li><span>${esc(v.driver_id)} <small style="color:var(--muted)">${esc(v.vehicle_id)}</small></span>
      <span class="bar"><i style="width:${v.driver_score ?? 0}%;background:${(v.driver_score ?? 100) < 85 ? "var(--warn)" : "var(--ok)"}"></i></span>
      <span>${(v.driver_score ?? 0).toFixed(0)}</span></li>`).join("");
  }

  function addAck(a) {
    const li = document.createElement("li");
    if (a.ok === false) li.className = "err";
    li.textContent = a.ok === false ? `✗ ${a.error}` : a.action === "reel" ? `Demo reel ${a.on ? "on" : "off"}`
      : a.action === "clear" ? "Scenarios cleared" : `✓ ${SCEN[a.scenario]?.[1] || a.scenario} injected on ${a.vehicle_id} (${clock(a.ts)})`;
    $("acks").prepend(li);
    while ($("acks").children.length > 8) $("acks").lastChild.remove();
    if (a.vehicle_id && a.ok) setTimeout(() => focusVehicle(a.vehicle_id), 300);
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
    if (state.dispatch.length > 300) state.dispatch.splice(0, state.dispatch.length - 300);
    if (msg.kpi && msg.kpi.record) state.kpi = msg.kpi;
    if (!full) for (const a of msg.acks || []) addAck(a);
    drawVehicles(); drawIncidents(); drawDispatch(); drawDrivers(); drawKpis(msg.latency, msg.rate);
  }

  function connect() {
    const es = new EventSource("/api/stream");
    es.addEventListener("snapshot", (e) => { $("conn").className = "pill on"; $("conn").textContent = "LIVE"; apply(JSON.parse(e.data), true); });
    es.addEventListener("delta", (e) => apply(JSON.parse(e.data), false));
    es.onerror = () => { $("conn").className = "pill off"; $("conn").textContent = "reconnecting…"; };
  }

  async function send(body, btn) {
    if (btn) btn.disabled = true;
    try {
      const headers = { "Content-Type": "application/json" };
      if (state.token) headers["X-Control-Token"] = state.token;
      let r = await fetch("/api/scenario", { method: "POST", headers, body: JSON.stringify(body) });
      if (r.status === 401) {
        const t = prompt("Control token (set as CONTROL_TOKEN on fr-dash):");
        if (t) { state.token = t; try { localStorage.setItem("fr-token", t); } catch (_) { /* ignore */ }
          headers["X-Control-Token"] = t; r = await fetch("/api/scenario", { method: "POST", headers, body: JSON.stringify(body) }); }
      }
      if (!r.ok) addAck({ ok: false, error: (await r.json().catch(() => ({}))).detail || `HTTP ${r.status}` });
    } catch (err) {
      addAck({ ok: false, error: String(err) });
    } finally {
      if (btn) setTimeout(() => { btn.disabled = false; }, 1500);
    }
  }

  // ------------------------------------------------------------------ boot
  fetch("/api/config").then((r) => r.json()).then((cfg) => {
    $("ctl-topic").textContent = cfg.control_topic;
    $("attrib").textContent = cfg.attribution;
    for (const r of cfg.routes) L.polyline(r.points, { color: "#2a3b4f", weight: 3, opacity: 0.8 }).addTo(map);
    for (const z of cfg.zones) {
      const tip = `${z.name}${z.rule?.speed_cap_kmh ? ` · cap ${z.rule.speed_cap_kmh} km/h` : ""}${z.rule?.vehicle_classes ? ` · no ${z.rule.vehicle_classes.join("/")}` : ""}`;
      let layer = null;
      if (z.type === "school") layer = L.circle(z.center, { radius: z.radius_m, color: "#f2c94c", weight: 1, fillOpacity: 0.25 });
      else if (z.type === "no_entry") layer = L.polygon(z.polygon, { color: "#ef4f4f", weight: 1.5, dashArray: "6 4", fillOpacity: 0.12 });
      else if (z.type === "service_bay") layer = L.circleMarker(z.center, { radius: 6, color: "#4ea1ff", weight: 2, fillColor: "#0b1016", fillOpacity: 1 });
      else if (z.type === "depot") layer = L.circle(z.center, { radius: z.radius_m, color: "#5c6f86", weight: 1, fillOpacity: 0.08 });
      if (layer) layer.bindTooltip(tip).addTo(map);
    }
    const box = $("scenarios");
    for (const s of cfg.scenarios) {
      const b = document.createElement("button");
      const [ic, label] = SCEN[s] || ["•", s];
      b.innerHTML = `<span class="ic">${ic}</span>${esc(label)}`;
      b.onclick = () => send({ cmd: "scenario", scenario: s }, b);
      box.appendChild(b);
    }
  }).catch(() => {});

  let reelOn = false;
  $("reel").onclick = (e) => { reelOn = !reelOn; e.target.textContent = reelOn ? "■ Stop demo reel" : "▶ Demo reel"; send({ cmd: "reel", on: reelOn }, e.target); };
  $("clear").onclick = (e) => send({ cmd: "clear" }, e.target);
  document.querySelectorAll(".tab").forEach((t) => (t.onclick = () => {
    document.querySelectorAll(".tab").forEach((x) => x.classList.remove("active"));
    t.classList.add("active"); state.filter = t.dataset.filter; drawIncidents();
  }));
  $("incidents").addEventListener("click", (e) => { const v = e.target.closest("[data-veh]"); if (v) focusVehicle(v.dataset.veh); });
  ["cost", "downtime"].forEach((id) => $(id).addEventListener("input", () => drawKpis()));
  setInterval(() => {
    const now = Date.now() + state.skew;
    document.querySelectorAll(".countdown").forEach((c) => { c.textContent = fmtDur((Number(c.dataset.eta) - now) / 1000); });
  }, 1000);
  connect();
})();
