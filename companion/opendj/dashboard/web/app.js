"use strict";
// ROTORLINK dashboard — vanilla JS, polls the Companion's localhost API.

const $ = (sel) => document.querySelector(sel);
let lastSeq = 0;
let busy = false;

// Every value shown here can come from outside this page (device names and
// firmware strings, FFmpeg and goggles log text): escape before any innerHTML.
const ESC = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ESC[c]);

async function api(path, method = "GET", body = null) {
  // The server refuses a POST without this header (cross-site request guard).
  const headers = method === "GET" ? {} : { "X-ROTORLINK-Request": "1" };
  const opts = { method, headers };
  if (body !== null) {
    headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(body);
  }
  const r = await fetch(path, opts);
  if (!r.ok) {
    let msg = `${r.status} ${r.statusText}`;
    try { const j = await r.json(); msg = j.error ? j.error + (j.hint ? ` — ${j.hint}` : "") : msg; }
    catch (_) { /* not JSON */ }
    throw new Error(msg);
  }
  return r.headers.get("content-type")?.includes("json") ? r.json() : r.text();
}

function pill(text, kind) { return `<span class="pill pill-${esc(kind)}">${esc(text)}</span>`; }

function renderDevice(st) {
  const kind = !st.present ? "muted" : (st.supported ? (st.adb_ready ? "ok" : "warn") : "err");
  const label = !st.present ? "not connected" :
    (st.adb_ready ? "ready" : (st.supported ? "needs setup" : "unsupported"));
  $("#deviceState").outerHTML = `<span id="deviceState">${pill(label, kind)}</span>`;
  $("#deviceDetail").textContent = st.detail || "";
  const rows = [];
  if (st.model_name) rows.push(["Model", st.model_name]);
  if (st.firmware_version) rows.push(["Firmware", `${st.firmware_version} (${st.firmware_confidence})`]);
  if (st.selinux) rows.push(["SELinux", st.selinux]);
  if (st.transport) rows.push(["Link", st.transport.toUpperCase()]);
  $("#deviceKv").innerHTML = rows.map(([k, v]) => `<dt>${esc(k)}</dt><dd>${esc(v)}</dd>`).join("");
}

function thirdParty(p) {
  if (p.origin !== "third-party") return "";
  const by = p.author ? `by ${p.author}` : "author unknown";
  const tip = `Not part of ROTORLINK: ${by}${p.version ? ", version " + p.version : ""}. `
    + "It runs only after you trust it (rotorlink plugins trust).";
  return `<span class="tag third" title="${esc(tip)}">third-party</span>`;
}

function liveLine(p) {
  const live = Object.entries(p.live || {});
  if (!live.length) return "";
  return `<div class="live small muted">${live.map(([k, v]) => `${esc(k)} <b>${esc(String(v))}</b>`).join(" · ")}</div>`;
}

function renderStartup(su, st) {
  $("#autoRearm").checked = !!su.auto_rearm;
  $("#autoStream").checked = !!su.auto_stream;
  const r = su.rotorlink;
  let kind = "muted", label = "not connected";
  if (r) { kind = r.healthy ? "ok" : (r.session === "starting" ? "info" : "muted"); label = `mods ${r.session}`; }
  else if (st.adb_ready) { kind = "warn"; label = "not installed"; }
  $("#bootState").outerHTML = `<span id="bootState">${pill(label, kind)}</span>`;
  $("#bootDetail").textContent = r ? r.summary
    : (st.adb_ready ? "ROTORLINK is not installed on these goggles: install it in the ROTORLINK app."
      : "Connect the goggles to see the mods they run.");
  $("#appBtn").disabled = !su.web_app;
  $("#appBtn").title = su.web_app ? "Install, update and remove mods in the ROTORLINK app, served by this PC"
    : "The web app is not built: pnpm rl web --build --base=/ROTORLINK";
  const running = !!(r && r.session !== "stopped");
  $("#sessionStartBtn").classList.toggle("hidden", running);
  $("#sessionStopBtn").classList.toggle("hidden", !running);
  $("#sessionStartBtn").disabled = busy || !r;
  $("#sessionStopBtn").disabled = busy || !r;
  $("#bootMode").disabled = busy || !r;
  if (r && document.activeElement !== $("#bootMode")) $("#bootMode").value = su.boot;
}

async function rldOp(path) {
  if (busy) return;
  try { await api(path, "POST"); }
  catch (e) { appendLog({ level: "error", source: "rotorlink", message: e.message, ts: Date.now() / 1000 }); }
  await refresh();
}

async function openApp() {
  // a window opened later than the click would be a blocked pop-up: open it now, point it after
  const win = window.open("about:blank", "_blank");
  try {
    const a = await api("/api/app", "POST");
    if (win) win.location.href = a.url; else window.location.href = a.url;
    $("#appNote").textContent = a.adb_warning || `Serving ${a.url}`;
    $("#appNote").classList.remove("hidden");
  } catch (e) {
    if (win) win.close();
    appendLog({ level: "error", source: "app", message: e.message, ts: Date.now() / 1000 });
  }
}

function renderPlugins(plugins) {
  const order = Object.values(plugins).sort((a, b) => a.order - b.order);
  $("#plugins").innerHTML = order.map((p) => {
    const st = p.installed ? pill(p.running ? "running" : "installed", "ok")
      : (p.available ? pill("not installed", "muted") : pill(p.maturity, "warn"));
    let actions = "";
    const id = esc(p.id);
    if (!p.available) {
      actions = `<button disabled title="${esc(p.detail)}">Unavailable</button>`;
    } else if (p.managed_by_app) {
      const runBtn = !p.installed ? "" : (p.running
        ? `<button data-op="stop" data-id="${id}">Stop</button>`
        : `<button class="primary" data-op="start" data-id="${id}">Start</button>`);
      actions = `${runBtn}<button data-app="1">${p.installed ? "Manage in the app" : "Install in the app"}</button>`;
    } else if (p.data && p.data.installable === false) {
      actions = "";
    } else if (p.installed) {
      const runBtn = p.running
        ? `<button data-op="stop" data-id="${id}">Stop</button>`
        : `<button class="primary" data-op="start" data-id="${id}">Start</button>`;
      actions = `${runBtn}<button class="danger" data-op="uninstall" data-id="${id}">Uninstall</button>`;
    } else {
      actions = `<button class="primary" data-op="install" data-id="${id}">Install</button>`;
    }
    return `<div class="plugin"><div>
        <h3>${esc(p.name)}<span class="tag">${esc(p.maturity)}</span>${thirdParty(p)}</h3>
        <div class="summary small muted">${esc(p.summary)}</div>
        <div class="detail">${st} ${esc(p.detail)}</div>${liveLine(p)}
      </div><div class="actions">${actions}</div></div>`;
  }).join("");
  document.querySelectorAll(".plugin button[data-op]").forEach((b) =>
    b.addEventListener("click", () => doOp(b.dataset.op, b.dataset.id)));
  document.querySelectorAll(".plugin button[data-app]").forEach((b) =>
    b.addEventListener("click", openApp));
}

async function doOp(op, id) {
  if (busy) return;
  try {
    await api(`/api/plugins/${encodeURIComponent(id)}/${encodeURIComponent(op)}`, "POST");
  } catch (e) {
    appendLog({ level: "error", source: "dashboard", message: e.message, ts: Date.now() / 1000 });
  }
  await refresh();
}

function fmtTime(ts) {
  return new Date(ts * 1000).toLocaleTimeString();
}

function appendLog(ev) {
  const el = $("#log");
  const atBottom = el.scrollHeight - el.scrollTop - el.clientHeight < 40;
  const div = document.createElement("div");
  div.className = "line";
  if (ev.kind === "ProgressEvent") {
    div.innerHTML = `<span class="t">${esc(fmtTime(ev.ts))}</span> <span class="status">`
      + `${ev.done ? (ev.ok ? "✓" : "✗") : "•"} ${esc(ev.operation)}</span> ${esc(ev.message)}`;
  } else if (ev.kind === "StatusEvent") {
    div.innerHTML = `<span class="t">${esc(fmtTime(ev.ts))}</span> <span class="status">`
      + `${esc(ev.scope)} → ${esc(ev.state)}</span> ${esc(ev.detail)}`;
  } else {
    const lvl = ["debug", "info", "warning", "error"].includes(ev.level) ? ev.level : "info";
    div.innerHTML = `<span class="t">${esc(fmtTime(ev.ts))}</span> `
      + `<span class="s">${esc(ev.source)}</span> <span class="${lvl}">${esc(ev.message)}</span>`;
  }
  el.appendChild(div);
  if (atBottom) el.scrollTop = el.scrollHeight;
}

function updateProgress(events) {
  const prog = events.filter((e) => e.kind === "ProgressEvent").pop();
  const wrap = $("#progressWrap"), bar = $("#progressBar"), msg = $("#progressMsg");
  if (!prog) return;
  if (prog.done) {
    wrap.classList.remove("indet");
    bar.style.width = "100%";
    setTimeout(() => wrap.classList.add("hidden"), 900);
  } else {
    wrap.classList.remove("hidden");
    msg.textContent = prog.message || "";
    if (prog.percent < 0) { wrap.classList.add("indet"); }
    else { wrap.classList.remove("indet"); bar.style.width = prog.percent + "%"; }
  }
}

async function pollLogs() {
  try {
    const d = await api(`/api/logs?after=${lastSeq}`);
    if (d.events?.length) { d.events.forEach(appendLog); updateProgress(d.events); }
    lastSeq = d.last_seq ?? lastSeq;
  } catch (_) { /* ignore transient */ }
}

async function refresh() {
  try {
    const [st, su, plugins, op] = await Promise.all([
      api("/api/state"), api("/api/startup"), api("/api/plugins"), api("/api/op")]);
    busy = !!op.current;
    renderDevice(st);
    renderStartup(su, st);
    renderPlugins(plugins);
    $("#conn").outerHTML = `<div id="conn">${pill("connected", "ok")}</div>`;
  } catch (e) {
    $("#conn").outerHTML = `<div id="conn">${pill("offline", "err")}</div>`;
  }
}

async function saveStartup(changes) {
  try { await api("/api/startup", "POST", changes); }
  catch (e) { appendLog({ level: "error", source: "startup", message: e.message, ts: Date.now() / 1000 }); }
  await refresh();
}

$("#autoRearm").addEventListener("change", (e) => {
  const on = e.target.checked;
  saveStartup(on ? { auto_rearm: true } : { auto_rearm: false, auto_stream: false });
});
$("#autoStream").addEventListener("change", (e) => {
  const on = e.target.checked;
  saveStartup(on ? { auto_rearm: true, auto_stream: true } : { auto_stream: false });
});
$("#appBtn").addEventListener("click", openApp);
$("#sessionStartBtn").addEventListener("click", () => rldOp("/api/rotorlink/start"));
$("#sessionStopBtn").addEventListener("click", () => rldOp("/api/rotorlink/stop"));
$("#bootMode").addEventListener("change", (e) => rldOp(`/api/boot/${encodeURIComponent(e.target.value)}`));

// -- the on-goggles menu ------------------------------------------------------
let menuOpen = false;

function renderMenu(m, fonts) {
  const state = !m.installed ? pill("not installed", "muted") : pill(m.open ? "open" : "closed", m.open ? "ok" : "muted");
  $("#menuState").innerHTML = state;
  menuOpen = !!m.open;
  $("#menuToggle").textContent = menuOpen ? "Close menu" : "Open menu";
  $("#menuToggle").disabled = !m.installed;
  document.querySelectorAll("#menuCard button[data-key]").forEach((b) => { b.disabled = !menuOpen; });
  const img = $("#menuImg");
  if (menuOpen) {
    img.src = `/api/menu/layer.png?ts=${Date.now()}`;
    img.classList.remove("hidden");
  } else {
    img.classList.add("hidden");
    img.removeAttribute("src");
  }
  const sel = $("#fontSelect");
  sel.innerHTML = fonts.packs.filter((p) => p.ok).map((p) =>
    `<option value="${esc(p.id)}"${p.id === fonts.current ? " selected" : ""}>${esc(p.name)}</option>`).join("");
  $("#fontNote").textContent = fonts.enabled ? "" :
    "Install the OSD / Font Engine to use font packs on the goggles.";
}

async function refreshMenu() {
  try {
    const [m, fonts] = await Promise.all([api("/api/menu"), api("/api/fonts")]);
    renderMenu(m, fonts);
  } catch (_) { /* offline: the main refresh shows it */ }
}

async function menuKey(key) {
  try { await api(`/api/menu/${encodeURIComponent(key)}`, "POST"); }
  catch (e) { appendLog({ level: "error", source: "menu", message: e.message, ts: Date.now() / 1000 }); }
  await refreshMenu();
}

$("#menuToggle").addEventListener("click", () => menuKey(menuOpen ? "close" : "open"));
document.querySelectorAll("#menuCard button[data-key]").forEach((b) =>
  b.addEventListener("click", () => menuKey(b.dataset.key)));
$("#fontSelect").addEventListener("change", async (e) => {
  try { await api(`/api/fonts/${encodeURIComponent(e.target.value)}/select`, "POST"); }
  catch (err) { appendLog({ level: "error", source: "fonts", message: err.message, ts: Date.now() / 1000 }); }
  await refreshMenu();
});

// -- stream: live bitrate, key frame, picture-in-picture ----------------------
const CORNERS = ["top-left", "top-right", "bottom-left", "bottom-right"];
const PIP_SIZES = [20, 28, 36, 44];
let pipRunning = false;
let dragging = false;

function fmtStats(st) {
  if (!st.streaming) return "not streaming";
  const s = st.stats || {};
  const parts = [];
  if (s.fps != null) parts.push(`${Number(s.fps).toFixed(0)} fps`);
  if (s.mbit) parts.push(`${Number(s.mbit).toFixed(0)} Mbit/s`);
  if (s.keyframe_s) parts.push(`key ${s.keyframe_s} s`);
  if (s.handovers) parts.push(`${s.handovers} live change${s.handovers === 1 ? "" : "s"}`);
  return parts.join(" · ") || "streaming";
}

function renderStream(st) {
  const set = st.settings;
  $("#streamState").innerHTML = st.streaming ? pill(st.live_busy ? "applying…" : "streaming", "ok")
    : pill("idle", "muted");
  const r = $("#mbitRange");
  r.min = st.limits.mbit_min; r.max = st.limits.mbit_max;
  if (!dragging) { r.value = set.mbit; $("#mbitValue").textContent = `${Math.round(set.mbit)} Mbit/s`; }
  const kf = $("#keyframeSelect");
  if (!kf.options.length) {
    kf.innerHTML = Array.from({ length: 10 }, (_, i) => `<option value="${i + 1}">${i + 1} s</option>`).join("");
  }
  if (document.activeElement !== kf) kf.value = String(set.keyframe_s);
  $("#streamStats").textContent = fmtStats(st);
  const p = st.pip;
  pipRunning = !!p.running;
  const t = $("#pipToggle");
  t.textContent = pipRunning ? "Hide PiP" : "Show PiP";
  t.disabled = !p.installed;
  t.title = p.installed ? "" : "Install Picture-in-picture first";
  const c = $("#pipCorner");
  if (!c.options.length) c.innerHTML = CORNERS.map((v) => `<option value="${v}">${v.replace("-", " ")}</option>`).join("");
  const z = $("#pipSize");
  if (!z.options.length) z.innerHTML = PIP_SIZES.map((n) => `<option value="${n}">${n}% wide</option>`).join("");
  if (document.activeElement !== c) c.value = p.corner;
  if (document.activeElement !== z) z.value = String(p.size);
  c.disabled = z.disabled = !p.installed;
  if (st.note) $("#streamNote").textContent = st.note;
}

async function refreshStream() {
  try { renderStream(await api("/api/stream")); } catch (_) { /* offline */ }
}

async function streamPost(path) {
  try { renderStream(await api(path, "POST")); }
  catch (e) {
    $("#streamNote").textContent = e.message;
    appendLog({ level: "error", source: "stream", message: e.message, ts: Date.now() / 1000 });
  }
}

$("#mbitRange").addEventListener("input", (e) => {
  dragging = true;
  $("#mbitValue").textContent = `${e.target.value} Mbit/s`;
});
$("#mbitRange").addEventListener("change", async (e) => {
  dragging = false;
  await streamPost(`/api/stream/bitrate/${encodeURIComponent(e.target.value)}`);
});
$("#keyframeSelect").addEventListener("change", (e) =>
  streamPost(`/api/stream/keyframe/${encodeURIComponent(e.target.value)}`));
$("#pipToggle").addEventListener("click", () => streamPost(`/api/pip/${pipRunning ? "hide" : "show"}`));
$("#pipCorner").addEventListener("change", (e) =>
  streamPost(`/api/pip/corner/${encodeURIComponent(e.target.value)}`));
$("#pipSize").addEventListener("change", (e) =>
  streamPost(`/api/pip/size/${encodeURIComponent(e.target.value)}`));

refresh();
refreshMenu();
setInterval(refresh, 2000);
setInterval(refreshMenu, 2000);
refreshStream();
setInterval(refreshStream, 1500);
setInterval(pollLogs, 1000);
pollLogs();
