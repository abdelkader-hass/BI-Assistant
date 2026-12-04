"use strict";

const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const baseName = (p) => (p || "").split(/[\\/]/).filter(Boolean).pop() || "";

const ICONS = {
  bot: '<svg viewBox="0 0 24 24"><rect x="4" y="12" width="3.5" height="8" rx="1"/><rect x="10.25" y="7" width="3.5" height="13" rx="1"/><rect x="16.5" y="3" width="3.5" height="17" rx="1"/></svg>',
  chev: '<svg class="chev" viewBox="0 0 24 24"><path d="M6 9l6 6 6-6"/></svg>',
  agent: '<svg viewBox="0 0 24 24"><circle cx="12" cy="8" r="4"/><path d="M4 21c1.5-4 4.5-6 8-6s6.5 2 8 6"/></svg>',
  run: '<svg viewBox="0 0 24 24"><path d="M5 7l5 5-5 5M12 19h7"/></svg>',
  read: '<svg viewBox="0 0 24 24"><path d="M6 3h9l4 4v14H6z"/><path d="M14 3v5h5"/></svg>',
  edit: '<svg viewBox="0 0 24 24"><path d="M4 20h4L19 9l-4-4L4 16z"/></svg>',
  search: '<svg viewBox="0 0 24 24"><circle cx="11" cy="11" r="6"/><path d="M20 20l-4-4"/></svg>',
  plus: '<svg viewBox="0 0 24 24"><path d="M12 5v14M5 12h14"/></svg>',
  ask: '<svg viewBox="0 0 24 24"><path d="M4 5h16v11H9l-5 4z"/><path d="M10 9.5a2 2 0 113 1.7c-.6.4-1 .8-1 1.5M12 14.5h.01"/></svg>',
  check: '<svg viewBox="0 0 24 24"><path d="M12 3l8 3v6c0 4.5-3.4 8-8 9-4.6-1-8-4.5-8-9V6z"/><path d="M8.5 12l2.5 2.5 4.5-5"/></svg>',
  plan: '<svg viewBox="0 0 24 24"><path d="M9 6h11M9 12h11M9 18h11M4 6h.01M4 12h.01M4 18h.01"/></svg>',
  tool: '<svg viewBox="0 0 24 24"><path d="M14 7l3-3 3 3-3 3M17 4l-9 9M4 20l4-1 9-9-3-3-9 9z"/></svg>',
  ok: '<svg class="state-ok" viewBox="0 0 24 24"><path d="M5 12l5 5 9-10"/></svg>',
  err: '<svg class="state-err" viewBox="0 0 24 24"><path d="M6 6l12 12M18 6L6 18"/></svg>',
};


let bridge = null;
let state = { running: false, ready: false, commands: [], maxImages: 4 };
let images = [];
let turn = null;            // current assistant turn
const cards = {};           // tool id -> card info
let runTimer = null;

/* ---------------- helpers ---------------- */
const chat = $("chat");
function nearBottom() { return chat.scrollHeight - chat.scrollTop - chat.clientHeight < 140; }
function scrollDown(force) { if (force || nearBottom()) requestAnimationFrame(() => { chat.scrollTop = chat.scrollHeight; }); }
function el(tag, cls, html) { const e = document.createElement(tag); if (cls) e.className = cls; if (html != null) e.innerHTML = html; return e; }

let toastTimer = null;
function toast(text) {
  const t = $("toast");
  t.textContent = text; t.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { t.hidden = true; }, 3500);
}

function setStatus(text, busy) {
  $("status").textContent = text;
  $("spinner").hidden = !busy;
}

function fmtTime(sec) {
  sec = Math.round(sec);
  const m = Math.floor(sec / 60), s = sec % 60;
  return m ? `${m}m ${String(s).padStart(2, "0")}s` : `${s}s`;
}

/* ---------------- tokens and cost ---------------- */
function fmtTok(n) {
  n = Number(n) || 0;
  return n >= 1e6 ? `${(n / 1e6).toFixed(2)}M` : n >= 1000 ? `${(n / 1000).toFixed(1)}k` : String(n);
}
function fmtCost(c) {
  if (c == null) return "–";
  return c > 0 && c < 0.01 ? "<$0.01" : `$${Number(c).toFixed(2)}`;
}
const tokIn = (u) => (u.input || 0) + (u.cacheRead || 0) + (u.cacheWrite || 0);

// One line: cost · input · output (input includes cache tokens)
function usageLine(u) {
  const parts = [];
  if (u.cost != null) parts.push(fmtCost(u.cost) + (u.unpriced && u.unpriced.length ? "+" : ""));
  parts.push(`${fmtTok(tokIn(u))} in`, `${fmtTok(u.output)} out`);
  return parts.join(" · ");
}

function renderUsage(u) {
  const chip = $("usageChip");
  if (!u || !u.runs) { chip.hidden = true; $("usagePop").hidden = true; return; }
  chip.hidden = false;
  chip.textContent = usageLine(u);
  const rows = (u.models || []).map((m) => `<tr>
      <td title="${esc(m.provider)}">${esc(m.model)}<div class="usage-sub">${esc(m.provider)}</div></td>
      <td>${fmtTok(m.input)}</td><td>${fmtTok((m.cacheRead || 0) + (m.cacheWrite || 0))}</td><td>${fmtTok(m.output)}</td>
      <td class="${m.cost == null ? "muted" : ""}" title="${m.priced === "user" ? "with your prices" : m.priced === "claude" ? "reported by Claude" : m.priced === "default" ? "Claude list prices (built in)" : "no price set"}">${m.cost == null ? "no price" : fmtCost(m.cost)}</td>
    </tr>`).join("");
  const note = u.unpriced && u.unpriced.length
    ? `<p class="usage-note">No price for ${u.unpriced.map(esc).join(", ")}. Set it in Settings › AI provider › Token prices.</p>` : "";
  $("usagePop").innerHTML = `<div class="usage-title">This chat · ${u.runs} request${u.runs > 1 ? "s" : ""}</div>
    <table class="usage-table"><thead><tr><th>Model</th><th>Input</th><th>Cache</th><th>Output</th><th>Cost</th></tr></thead>
    <tbody>${rows}</tbody>
    <tfoot><tr><td>Total</td><td>${fmtTok(u.input)}</td><td>${fmtTok((u.cacheRead || 0) + (u.cacheWrite || 0))}</td>
      <td>${fmtTok(u.output)}</td><td>${fmtCost(u.cost)}</td></tr></tfoot></table>${note}`;
}

/* ---------------- state ---------------- */
function applyState(s) {
  state = s;
  $("dotProject").classList.toggle("ok", s.projectOk);
  $("valProject").textContent = s.projectOk ? s.pbip.replace(/\.pbip$/i, "") : (s.project ? "no .pbip in this folder" : "select a folder");
  $("pickProject").title = s.project || "Select the Power BI project folder";

  // AI status chip: files + provider (sign-in for the Claude subscription, key and model for the others)
  const a = s.auth || {};
  const ai = s.ai || {};
  let label = "Ready", good = true;
  $("lblClaude").textContent = ai.label || "AI";
  if (!s.claudeExeOk) { label = "claude.exe missing"; good = false; }
  else if (!s.claudeDirOk) { label = "agents missing"; good = false; }
  else if (ai.provider === "claude_sub") {
    if (a.checking) { label = "checking sign-in…"; good = false; }
    else if (a.loggedIn === false) { label = "not signed in"; good = false; }
    else if (a.loggedIn === null) { label = "sign-in unknown"; good = false; }
    else label = (a.email ? `Signed in · ${a.email}` : "Signed in") + (ai.model ? ` · ${ai.model}` : "");
  } else if (ai.problem) { label = "setup needed"; good = false; }
  else label = ai.model || "default model";
  $("dotClaude").classList.toggle("ok", good);
  $("valClaude").textContent = label;
  renderSettings(s);
  // Tray-only mode: the window shows only the settings (no chat).
  document.body.classList.toggle("tray-only", !!s.trayOnly);
  if (s.trayOnly) $("settingsView").hidden = false;

  const run = s.running;
  ["pickExe", "pickProject", "pickProject2", "detectExe", "repairKit", "newChat", "addImage", "clearAttach",
   "modelInput", "fastInput"].forEach((id) => { $(id).disabled = run; });
  document.querySelectorAll(".prov-tab").forEach((b) => { b.disabled = run; });
  $("send").hidden = run;
  $("stop").hidden = !run;
  $("send").disabled = !s.ready;
  $("inputBox").classList.toggle("locked", run);
  $("sessionInfo").textContent = s.session ? `Conversation ${s.session.slice(0, 8)} · replies continue it` : "New conversation";
  renderUsage(s.usage);

  // welcome screen: a project that was never analysed gets Onboard only
  const needOnboard = s.projectOk && s.claudeDirOk && !s.onboarded;
  if ($("welcomeTitle")) {
    $("welcomeTitle").textContent = needOnboard ? "This project has not been analysed yet" : "What would you like to build?";
    $("welcomeText").textContent = needOnboard
      ? "Before anything else, Claude reads the model and the report once and writes the documentation it will rely on (a few minutes, docs folder only). Run Onboard; the other options appear when it is done."
      : "Pick a project, then describe the dashboard or change you want. Claude works on the project and you can follow every step below.";
  }
  // hints + command cards on the welcome screen
  $("hints").innerHTML = s.hints.map((h) => `<div class="hint">${esc(h)}</div>`).join("");
  $("cmdCards").innerHTML = s.commands.map((c) =>
    `<div class="cmd-card" data-cmd="${esc(c.name)}">
       <div class="cmd-top"><span class="cmd-icon">${ICONS[c.icon] || ICONS.tool}</span><span class="cmd-label">${esc(c.label)}</span></div>
       <p>${esc(c.explain)}</p>
       <div class="cmd-example"><span>Example</span>${esc(c.example)}</div>
       <span class="cmd-go">Start ${esc(c.label.toLowerCase())} →</span>
     </div>`).join("");
  $("chips").innerHTML = s.commands.map((c) =>
    `<button class="chip" data-cmd="${esc(c.name)}" title="${esc(c.explain)}" ${run ? "disabled" : ""}>${ICONS[c.icon] || ""}${esc(c.label)}</button>`).join("");
  markMode();
  renderImages();
  if (!run && $("status").textContent === "Ready" && !s.ready) setStatus("Setup needed (see above)", false);
  else if (!run && s.ready && $("status").textContent.startsWith("Setup")) setStatus("Ready", false);
}

/* ---------------- settings page ---------------- */
function fmtSize(n) {
  if (n < 1024) return `${n} B`;
  if (n < 1048576) return `${(n / 1024).toFixed(0)} KB`;
  return `${(n / 1048576).toFixed(1)} MB`;
}

function setPath(id, ok, path, missing) {
  const e = $(id);
  e.textContent = ok ? path : missing;
  e.title = path || "";
  e.classList.toggle("bad", !ok);
}

function renderSettings(s) {
  const st = s.settings || {};
  const a = s.auth || {};
  const pill = $("authPill");
  pill.className = "auth-pill";
  if (a.checking) pill.innerHTML = '<span class="spinner"></span> checking…';
  else if (a.loggedIn) {
    pill.classList.add("ok");
    const how = a.withToken ? "with the saved token" : (a.method ? `(${a.method})` : "");
    pill.textContent = `Signed in${a.email ? " as " + a.email : ""} ${how}`.trim();
  } else if (a.loggedIn === false) { pill.classList.add("bad"); pill.textContent = "Not signed in"; }
  else { pill.classList.add("bad"); pill.textContent = a.error ? `Unknown: ${a.error}` : "Unknown"; }

  $("tokenSaved").hidden = !st.hasToken;
  $("tokenHint").textContent = st.tokenHint || "";

  setPath("setExe", s.claudeExeOk, s.claudeExe, "Not found. Put claude.exe next to PBI_Assistant.exe or browse to it.");
  $("setDir").textContent = s.claudeDirOk ? `Built-in agents · version ${s.kitVersion}` : `Not available: ${s.kitVersion}`;
  $("setDir").classList.toggle("state-err", !s.claudeDirOk);
  setPath("setProject", s.projectOk, s.project, s.project ? "This folder has no .pbip file." : "Not selected.");

  renderAi(s);
  if (document.activeElement !== $("setBudget")) $("setBudget").value = st.maxBudget || "";
  if (document.activeElement !== $("setClose")) $("setClose").value = st.closeMode || "ask";
  $("setNotify").checked = st.notify !== false;
  $("setBackup").checked = st.autoBackup !== false;
  $("setAttach").textContent = `${fmtSize(st.attachmentsSize || 0)} stored in ${st.attachmentsDir || ""}`;
  $("setVersion").textContent = `PBI Assistant ${st.version || ""}`;

  $("setTray").checked = !!s.trayOnly;
  $("setTray").disabled = !!s.trayOnlyLocked;
  $("setTrayHelp").textContent = "No chat window: the app starts in the system tray (report panels keep working). "
    + "The tray menu opens these settings or exits."
    + (s.trayOnlyLocked ? ` Set by ${s.settingsFile} next to the app.` : "");

  const srv = s.server || {};
  $("setServer").checked = !!srv.enabled;
  const srvEl = $("srvState");
  srvEl.classList.toggle("state-err", !!srv.error);
  srvEl.textContent = srv.error ? srv.error
    : srv.running ? `Listening on ${srv.url} (this PC only)${srv.busy ? " · a panel request is running" : ""}`
    : "Off: report panels cannot connect.";
  $("srvRefused").textContent = srv.refused || "None";
  setPath("srvVisual", !!srv.visual, srv.visual, "PBI_Assistant.pbiviz not found next to the app.");
}

/* ---------------- AI provider ---------------- */
function activeProvider(s) {
  const ai = (s || state).ai || {};
  return (ai.providers || []).find((p) => p.id === ai.provider) || {};
}

function fillModels(listId, models) {
  const key = JSON.stringify(models.map((m) => m.id));
  const list = $(listId);
  if (list.dataset.key === key) return;   // unchanged: keep the open dropdown stable
  list.dataset.key = key;
  list.innerHTML = models.map((m) => `<option value="${esc(m.id)}">${esc(m.label || m.id)}</option>`).join("");
}

function setInput(id, value) {
  if (document.activeElement !== $(id)) $(id).value = value || "";
}

function renderAi(s) {
  const ai = s.ai || {};
  const p = activeProvider(s);
  const a = s.auth || {};
  $("provTabs").innerHTML = (ai.providers || []).map((x) => {
    // green = usable, red = refused / not signed in, grey = not set up
    const dot = x.id === "claude_sub" ? (a.loggedIn === false ? "" : " ok")
      : !x.hasKey ? " off" : x.status.ok === false ? "" : " ok";
    return `<button class="prov-tab${x.id === ai.provider ? " active" : ""}" data-provider="${esc(x.id)}" ${s.running ? "disabled" : ""}>
      <span class="dot${dot}"></span>${esc(x.label)}</button>`;
  }).join("");
  $("provNote").hidden = !p.note;
  $("provNote").textContent = p.note || "";

  const isSub = p.id === "claude_sub";
  $("claudeCard").hidden = !isSub;
  $("provKey").hidden = isSub;
  if (!isSub) {
    $("keyLabel").textContent = p.keyLabel || "API key";
    $("keyHelp").textContent = p.keyHelp || "";
    $("keyInput").placeholder = p.keyPlaceholder || "";
    $("keySaved").hidden = !p.hasKey;
    $("keyHint").textContent = p.keyHint || "";
    const st = p.status || {};
    const pill = $("keyPill");
    pill.className = "auth-pill";
    if (st.checking) pill.innerHTML = '<span class="spinner"></span> testing…';
    else if (st.ok) { pill.classList.add("ok"); pill.textContent = st.detail || "Key accepted"; }
    else if (st.ok === false) { pill.classList.add("bad"); pill.textContent = st.error || "Refused"; }
    else pill.textContent = p.hasKey ? "Not tested yet" : "No key";
    $("keyTest").disabled = !p.hasKey || !!st.checking;
  }

  fillModels("modelList", p.models || []);
  setInput("modelInput", p.model);
  setInput("fastInput", p.fastModel);
  $("modelInput").placeholder = p.modelRequired ? "choose or type a model id" : "default";
  $("modelHelp").textContent = isSub ? "Empty = the model of the Claude account. The agents keep their own model (Opus, Sonnet or Haiku)."
    : p.claudeModels ? "Empty = Claude Code's default. The agents keep their own model (Opus, Sonnet or Haiku)."
    : `Pick from the list (${(p.models || []).length} models with tool support) or type an id.`;
  $("modelRefresh").hidden = isSub;
  $("modelRefresh").disabled = !p.hasKey;
  $("fastRow").hidden = p.claudeModels !== false;
  renderUsed(s);
  renderPrices(s, p);
}

// "Models used": provider + model of each action (request type) and of each agent role.
function modelOptions(prov, current, placeholder) {
  const models = prov ? (prov.models || []).filter((m) => m.id || !prov.modelRequired) : [];
  const opts = [];
  if (!prov || !prov.modelRequired) opts.push(`<option value="" ${current ? "" : "selected"}>${esc(placeholder)}</option>`);
  if (current && !models.some((m) => m.id === current)) opts.push(`<option value="${esc(current)}" selected>${esc(current)}</option>`);
  for (const m of models) {
    if (!m.id) continue;
    opts.push(`<option value="${esc(m.id)}" ${m.id === current ? "selected" : ""}>${esc(m.label || m.id)}</option>`);
  }
  if (prov && prov.modelRequired && !models.length) opts.push(`<option value="" disabled selected>loading the model list…</option>`);
  return opts.join("");
}

function providerOptions(provs, current, firstLabel) {
  return [`<option value="" ${current ? "" : "selected"}>${esc(firstLabel)}</option>`]
    .concat(provs.map((x) => `<option value="${esc(x.id)}" ${x.id === current ? "selected" : ""}>${esc(x.label)}</option>`)).join("");
}

function renderUsed(s) {
  const ai = s.ai || {};
  const u = ai.used;
  if (!u) return;
  const provs = (ai.providers || []).filter((x) => u.configured.includes(x.id));
  const cmds = s.commandsAll || s.commands || [];
  const key = JSON.stringify([u, provs.map((x) => [x.id, (x.models || []).map((m) => m.id)]), cmds.map((c) => c.name), s.running]);
  const aTable = $("actionTable"), tTable = $("teamTable");
  if (aTable.dataset.key === key || aTable.contains(document.activeElement) || tTable.contains(document.activeElement)) return;
  aTable.dataset.key = key;
  const dis = s.running ? "disabled" : "";
  const appDefault = `App default (${u.main.label}${u.main.model ? " · " + u.main.model : ""})`;
  const mainProv = (ai.providers || []).find((x) => x.id === u.main.provider);
  aTable.innerHTML = `<div class="team-head"><span>Request type</span><span>Provider</span><span>Model</span><span>Runs on</span></div>`
    + cmds.map((c) => {
      const a = u.actions[c.name] || {};
      const prov = provs.find((x) => x.id === a.provider);
      const runs = a.provider ? `${prov ? prov.label : a.provider} · ${a.model || "default"}` : appDefault;
      return `<div class="team-line" data-mode="${esc(c.name)}">
        <span class="team-role">${ICONS[c.icon] || ""}${esc(c.label)}</span>
        <select data-side="provider" ${dis}>${providerOptions(provs, a.provider, "App default")}</select>
        <select data-side="model" ${dis}>${modelOptions(a.provider ? prov : mainProv, a.model, a.provider ? "Default model" : appDefault)}</select>
        <span class="team-effective">${esc(runs)}</span>
      </div>`;
    }).join("");
  tTable.innerHTML = `<div class="team-head"><span>Agent</span><span>Provider</span><span>Model</span><span>Runs on</span></div>`
    + u.roles.map((r) => {
      const prov = provs.find((x) => x.id === r.provider);
      const roleOpts = r.provider ? modelOptions(prov, r.model, "Default model")
        : [["", `Default (${r.default || "main model"})`], ["opus", "Opus"], ["sonnet", "Sonnet"], ["haiku", "Haiku"]]
          .map(([v, l]) => `<option value="${v}" ${v === (r.model || "") ? "selected" : ""}>${esc(l)}</option>`).join("");
      return `<div class="team-line" data-role="${esc(r.id)}">
        <span class="team-role">${esc(r.label)}</span>
        <select data-side="provider" ${dis}>${providerOptions(provs, r.provider, "Same as main model")}</select>
        <select data-side="model" ${dis}>${roleOpts}</select>
        <span class="team-effective" title="What this agent runs on with the current main model">${esc(r.effective)}</span>
      </div>`;
    }).join("");
}

function saveUsed(line) {
  if (!line) return;
  const get = (side) => line.querySelector(`[data-side="${side}"]`).value;
  let pid = get("provider"), model = get("model");
  if (line.dataset.mode && !pid && model) pid = (((state.ai || {}).used || {}).main || {}).provider || "";   // a model picked under "App default": that provider
  if (pid) bridge.ensureModels(pid);
  if (line.dataset.mode) bridge.setAction(line.dataset.mode, pid, model, (err) => toast(err || "Saved"));
  else bridge.setTeam(line.dataset.role, pid, model, (err) => toast(err || "Saved"));
}

// Model the next request will use, given the mode typed in the input (shown under the chat box).
function modeModelHint() {
  const m = $("input").value.match(/^\s*\/(\S+)/);
  const mode = m ? m[1] : "ask";
  const a = (((state.ai || {}).used || {}).actions || {})[mode];
  const hint = $("modeHint");
  if (!a || !a.provider) { hint.hidden = true; return; }
  const cmd = (state.commands || []).find((c) => c.name === mode);
  const prov = ((state.ai || {}).providers || []).find((x) => x.id === a.provider);
  hint.hidden = false;
  hint.textContent = `${cmd ? cmd.label : mode}: ${prov ? prov.label : a.provider}${a.model ? " · " + a.model : ""}`;
  hint.title = "Set in Settings > Models used";
}

// Prices (USD / 1M tokens) for providers whose cost claude.exe cannot know: the chosen models, the models of this
// chat, models already priced, and "any other model".
function renderPrices(s, p) {
  const row = $("priceRow");
  row.hidden = !p.id;
  if (row.hidden) return;
  const prices = p.prices || {};
  const used = ((s.usage || {}).models || []).filter((m) => m.pid === p.id).map((m) => m.model);
  const cfgUsed = (s.ai || {}).used || {};
  const byMode = Object.values(cfgUsed.actions || {}).filter((a) => a.provider === p.id).map((a) => a.model);
  const byTeam = (cfgUsed.roles || []).filter((r) => r.provider === p.id).map((r) => r.model);
  const models = [...new Set([p.model, p.fastModel, ...byMode, ...byTeam, ...used, ...Object.keys(prices)].filter((m) => m && m !== "*" && m !== "(default model)"))];
  models.push("*");
  const table = $("priceTable");
  const key = JSON.stringify([p.id, models, prices]);
  if (table.dataset.key === key || table.contains(document.activeElement)) return;   // keep what is being typed
  table.dataset.key = key;
  const val = (v) => (v == null ? "" : String(v));
  table.innerHTML = `<div class="price-head"><span>Model</span><span>Input $/1M</span><span>Output $/1M</span></div>`
    + models.map((m) => {
      const pr = prices[m] || {};
      return `<div class="price-line" data-model="${esc(m)}">
        <span class="price-model" title="${esc(m)}">${m === "*" ? "<em>Any other model</em>" : esc(m)}</span>
        <input type="text" class="small-input" data-side="in" inputmode="decimal" placeholder="e.g. 1.25" value="${esc(val(pr.in))}">
        <input type="text" class="small-input" data-side="out" inputmode="decimal" placeholder="e.g. 10" value="${esc(val(pr.out))}">
      </div>`;
    }).join("");
}

function savePrice(line) {
  const p = activeProvider();
  if (!p.id || !line) return;
  const get = (side) => line.querySelector(`[data-side="${side}"]`).value;
  bridge.setPrice(p.id, line.dataset.model, get("in"), get("out"), (err) => toast(err || "Price saved"));
}


function setModel(value, fast) {
  const p = activeProvider();
  if (!p.id) return;
  bridge.setProviderModel(p.id, value.trim(), !!fast, (err) => toast(err || "Model saved"));
}

function setProvider(id) {
  bridge.setProvider(id, (err) => { if (err) toast(err); });
}

function showSettings(show) {
  if (state && state.trayOnly) show = true;
  $("settingsView").hidden = !show;
  if (show) bridge.getState((x) => applyState(JSON.parse(x)));
}

function saveSetting(key, value) {
  bridge.setSetting(key, String(value), (err) => toast(err || "Saved"));
}

function insertCommand(name) {
  if (state.running) return;
  const cmd = state.commands.find((c) => c.name === name);
  const input = $("input");
  const rest = input.value.replace(/^\/\S+\s*/, "");
  input.value = name === "ask" ? rest : `/${name} ${rest}`;
  input.placeholder = cmd ? `${cmd.label} — e.g. ${cmd.example}` : "Describe what you want…";
  input.focus();
  input.setSelectionRange(input.value.length, input.value.length);
  autosize();
  markMode();
}

/* The chip of the mode the input is in: its /command, or Question for plain text. */
function markMode() {
  const m = $("input").value.match(/^\/(\S+)/);
  const name = m ? m[1] : "ask";
  document.querySelectorAll("#chips .chip").forEach((c) => c.classList.toggle("active", c.dataset.cmd === name));
  modeModelHint();
}

/* ---------------- images ---------------- */
function renderImages() {
  const box = $("images");
  box.innerHTML = "";
  images.forEach((im) => {
    const item = el("div", "img-item");
    item.innerHTML = `<img src="${im.thumb}" alt="" title="${esc(im.name)}"><button title="Remove" ${state.running ? "disabled" : ""}>✕</button>`;
    item.querySelector("button").onclick = () => bridge.removeImage(im.id);
    box.appendChild(item);
  });
  $("imgCount").textContent = images.length ? `${images.length}/${state.maxImages} images attached` : "";
}

function addFiles(files) {
  if (state.running) { toast("Wait for the current request to finish."); return; }
  const list = Array.from(files).filter((f) => /^image\/(png|jpeg|webp|gif)$/.test(f.type));
  if (!list.length) { toast("Only png, jpg, webp or gif images."); return; }
  const room = state.maxImages - images.length;
  if (room <= 0) { toast(`Maximum ${state.maxImages} images.`); return; }
  if (list.length > room) toast(`Only ${room} more image(s) can be added (max ${state.maxImages}).`);
  list.slice(0, room).forEach((f) => {
    const r = new FileReader();
    r.onload = () => bridge.addImageData(f.name || "pasted", r.result, (ok) => { if (!ok) toast(`Could not add ${f.name || "image"}.`); });
    r.readAsDataURL(f);
  });
}

/* ---------------- chat rendering ---------------- */
function hideWelcome() { const w = $("welcome"); if (w) w.hidden = true; }

function addUser(text, thumbs) {
  hideWelcome();
  const wrap = el("div", "msg-user");
  const b = el("div", "bubble-user");
  b.textContent = text;
  if (thumbs && thumbs.length) {
    const t = el("div", "thumbs");
    thumbs.forEach((src) => { const i = el("img"); i.src = src; t.appendChild(i); });
    b.appendChild(t);
  }
  wrap.appendChild(b);
  chat.appendChild(wrap);
  scrollDown(true);
}

function newTurn() {
  const t = el("div", "turn");
  t.innerHTML = `<div class="turn-head">${ICONS.chev}<div class="avatar">${ICONS.bot}</div>
      <span class="turn-title">Claude</span><span class="badge">Working…</span><span class="spacer"></span>
      <span class="turn-meta"></span></div><div class="turn-body"><div class="steps"></div><div class="answer"></div></div>`;
  t.querySelector(".turn-head").onclick = () => t.classList.toggle("folded");  // folds the steps, keeps the answer
  chat.appendChild(t);
  turn = { el: t, body: t.querySelector(".turn-body"), steps: t.querySelector(".steps"), answer: t.querySelector(".answer"),
           badge: t.querySelector(".badge"), meta: t.querySelector(".turn-meta"), segs: {}, lastSeg: null, lastStep: null,
           resultSeen: false, start: Date.now() };
  clearInterval(runTimer);
  runTimer = setInterval(() => { if (turn) turn.meta.textContent = fmtTime((Date.now() - turn.start) / 1000); }, 1000);
  scrollDown(true);
  return turn;
}

function ensureTurn() { return turn || newTurn(); }

// Text written by Claude while it works is kept hidden: only the final answer is shown when the run ends.
function textSeg(seg) {
  const t = ensureTurn();
  if (!t.segs[seg]) {
    const d = el("div", "md");
    d.hidden = true;
    t.answer.appendChild(d);
    t.segs[seg] = d;
    t.lastSeg = d;
  }
  return t.segs[seg];
}

function showFinalText() {
  if (!turn || !turn.lastSeg || !turn.lastSeg.innerHTML.trim()) return false;
  turn.lastSeg.hidden = false;
  return true;
}

// Steps show only a short name and a status. Agents form the pipeline; their inner steps are only counted.
function addStep(ev) {
  const t = ensureTurn();
  const parent = ev.parent && cards[ev.parent];
  if (parent) {
    parent.steps += 1;
    parent.count.textContent = `${parent.steps} step${parent.steps > 1 ? "s" : ""}`;
    cards[ev.id] = { child: true };
    return;
  }
  // same operation repeated in a row -> one line with a counter
  const last = t.lastStep;
  if (!ev.agent && last && !last.isAgent && last.label === ev.label) {
    last.times += 1;
    last.count.textContent = `×${last.times}`;
    last.open += 1;
    cards[ev.id] = last;
    setSpinner(last, true);
    return;
  }
  const c = el("div", `step${ev.agent ? " agent" : ""}`);
  c.innerHTML = `<span class="step-icon">${ev.agent ? ICONS.agent : ICONS.tool}</span><span class="step-label"></span>
    <span class="step-count"></span><span class="spacer"></span><span class="step-state"><span class="spinner"></span></span>`;
  c.querySelector(".step-label").textContent = ev.label;
  const info = { el: c, label: ev.label, isAgent: !!ev.agent, count: c.querySelector(".step-count"),
                 state: c.querySelector(".step-state"), steps: 0, times: 1, open: 1, failed: false };
  cards[ev.id] = info;
  t.lastStep = info;
  t.steps.appendChild(c);
  scrollDown();
}

function setSpinner(info, on) { info.state.innerHTML = on ? '<span class="spinner"></span>' : (info.failed ? ICONS.err : ICONS.ok); }

function finishStep(ev) {
  const c = cards[ev.id];
  if (!c || c.child) return;
  if (ev.error) {
    c.failed = true;
    if (ev.detail && !c.detailShown) {   // say why (a refused command, a script error), once per step line
      c.detailShown = true;
      const d = el("div", "step-detail");
      d.textContent = ev.detail.split("\n").slice(0, 3).join(" ");
      c.el.appendChild(d);
    }
  }
  c.open = Math.max(0, c.open - 1);
  if (!c.open) setSpinner(c, false);
}

function closeOpenCards(stopped) {
  Object.values(cards).forEach((c) => {
    if (c.child || !c.state || !c.state.querySelector(".spinner")) return;
    if (stopped) c.failed = true;
    c.open = 0;
    setSpinner(c, false);
  });
}

function notice(text, err) {
  const n = el("div", `notice${err ? " err" : ""}`);
  n.textContent = text;
  (turn ? turn.answer : chat).appendChild(n);
  scrollDown();
}

function clearChat() {
  chat.innerHTML = "";
  const w = el("div", "welcome");
  w.id = "welcome";
  w.innerHTML = `<h1 id="welcomeTitle">What would you like to build?</h1><p id="welcomeText">Pick a project, then describe the dashboard or change you want. Claude works on the project and you can follow every step below.</p><div class="hints" id="hints"></div><div class="cmd-cards" id="cmdCards"></div>`;
  chat.appendChild(w);
  turn = null;
  Object.keys(cards).forEach((k) => delete cards[k]);
  clearInterval(runTimer);
  setStatus("Ready", false);
  applyState(state);
}

/* ---------------- events from Python ---------------- */
function onEvent(ev) {
  switch (ev.kind) {
    case "clear": clearChat(); break;
    case "user": addUser(ev.text, ev.images); break;
    case "run_start": {
      hideWelcome();
      const t = newTurn();
      const title = t.el.querySelector(".turn-title");
      title.textContent = ev.model ? `${ev.provider} · ${ev.model}` : (ev.provider || "Assistant");
      if (ev.team) title.title = Object.entries(ev.team).map(([r, m]) => `${r}: ${m}`).join("\n");
      setStatus(`Starting ${ev.provider || "Claude"}…`, true);
      break;
    }
    case "init": setStatus(`Connected · ${ev.model || "Claude"}`, true); break;
    case "status": if (state.running) setStatus(ev.text, true); break;
    case "text_start": textSeg(ev.seg); break;
    case "text": textSeg(ev.seg).innerHTML = ev.html; if (state.running) setStatus("Writing…", true); break;
    case "tool": addStep(ev); break;
    case "tool_result": finishStep(ev); break;
    case "notice": toast(ev.text); break;
    case "error": notice(ev.text, true); setStatus("Error", false); break;
    case "result": {
      if (!turn) break;
      turn.resultSeen = true;
      if (ev.ok) {
        if (!showFinalText()) notice("Finished.");
      } else {
        notice(ev.text || "The request could not be completed.", true);
      }
      const parts = [];
      if (ev.duration_ms) parts.push(`Done in ${fmtTime(ev.duration_ms / 1000)}`);
      const u = ev.usage;
      if (u) {
        parts.push(usageLine(u));
        const ms = u.models || [];
        if (ms.length > 1) parts.push(ms.map((m) => `${m.model} ${m.cost == null ? fmtTok(tokIn(m) + m.output) + " tok" : fmtCost(m.cost)}`).join(", "));
      } else if (ev.tokens) parts.push(`${fmtTok(ev.tokens)} tokens`);
      if (turn.footer) turn.footer.remove();   // claude.exe sends several results per run: keep the last
      if (parts.length) { turn.footer = el("div", "footer-line", esc(parts.join(" · "))); turn.answer.appendChild(turn.footer); }
      if (ev.chat) renderUsage(ev.chat);
      scrollDown();
      break;
    }
    case "end": {
      clearInterval(runTimer);
      if (turn) {
        const b = turn.badge;
        if (ev.stopped) { b.textContent = "Stopped"; b.className = "badge stop"; notice("Stopped. You can send a new request or continue the conversation."); }
        else if (ev.code === 0) { b.textContent = "Done"; b.className = "badge ok"; if (!turn.resultSeen) showFinalText(); }
        else {
          b.textContent = "Error"; b.className = "badge err";
          if (!ev.hadResult) notice(ev.error ? `The request failed: ${ev.error}` : "The request failed. Please try again.", true);
        }
        turn.meta.textContent = fmtTime(ev.elapsed);
        closeOpenCards(ev.stopped);
      }
      turn = null;
      setStatus(ev.stopped ? "Stopped" : ev.code === 0 ? "Ready" : "Finished with an error", false);
      scrollDown();
      $("input").focus();
      break;
    }
  }
}

/* ---------------- input ---------------- */
function autosize() {
  const t = $("input");
  t.style.height = "auto";
  t.style.height = Math.min(t.scrollHeight, 200) + "px";
}

function send() {
  if (state.running) { toast("A request is already running. Stop it or wait."); return; }
  const input = $("input");
  const text = input.value.trim();
  if (!text) { input.focus(); return; }
  bridge.send(text, (err) => {
    if (err) { toast(err); return; }
    input.value = "";
    input.placeholder = "Describe what you want… (Ctrl+Enter to send)";
    autosize();
    markMode();
  });
}

function wireUi() {
  $("pickExe").onclick = () => bridge.pickClaudeExe();
  $("pickProject").onclick = () => bridge.pickProject();
  $("pickProject2").onclick = () => bridge.pickProject();

  // settings page
  $("openSettings").onclick = () => showSettings($("settingsView").hidden);
  $("claudeStatus").onclick = () => showSettings(true);
  $("closeSettings").onclick = () => showSettings(false);
  $("checkAuth").onclick = () => bridge.checkAuth();
  $("loginBrowser").onclick = () => bridge.loginBrowser();
  $("detectExe").onclick = () => bridge.detectClaudeExe();
  $("repairKit").onclick = () => bridge.repairKit();
  $("tokenShow").onclick = () => { const t = $("tokenInput"); t.type = t.type === "password" ? "text" : "password"; };
  $("tokenSave").onclick = () => {
    bridge.saveToken($("tokenInput").value, (err) => {
      if (err) { toast(err); return; }
      $("tokenInput").value = ""; $("tokenInput").type = "password";
      toast("Token saved. Checking sign-in…");
    });
  };
  $("tokenInput").addEventListener("keydown", (e) => { if (e.key === "Enter") $("tokenSave").click(); });
  $("tokenClear").onclick = () => { bridge.clearToken(); toast("Token removed"); };
  $("provTabs").addEventListener("click", (e) => {
    const b = e.target.closest("[data-provider]");
    if (b && !b.disabled) setProvider(b.dataset.provider);
  });
  $("modelInput").onchange = (e) => setModel(e.target.value);
  $("fastInput").onchange = (e) => setModel(e.target.value, true);
  $("modelRefresh").onclick = () => { const p = activeProvider(); if (p.id) { toast("Loading the models…"); bridge.refreshModels(p.id); } };
  $("keyShow").onclick = () => { const t = $("keyInput"); t.type = t.type === "password" ? "text" : "password"; };
  $("keySave").onclick = () => {
    const p = activeProvider();
    bridge.saveKey(p.id, $("keyInput").value, (err) => {
      if (err) { toast(err); return; }
      $("keyInput").value = ""; $("keyInput").type = "password";
      toast("Key saved. Testing it…");
    });
  };
  $("keyInput").addEventListener("keydown", (e) => { if (e.key === "Enter") $("keySave").click(); });
  $("keyClear").onclick = () => { bridge.clearKey(activeProvider().id); toast("Key removed"); };
  $("keyTest").onclick = () => bridge.testProvider(activeProvider().id);
  $("setBudget").onchange = (e) => saveSetting("max_budget", e.target.value);
  $("setClose").onchange = (e) => saveSetting("close_mode", e.target.value);
  $("setNotify").onchange = (e) => saveSetting("notify", e.target.checked ? "1" : "0");
  $("setBackup").onchange = (e) => saveSetting("auto_backup", e.target.checked ? "1" : "0");
  $("clearAttach").onclick = () => bridge.clearAttachments();
  $("setServer").onchange = (e) => bridge.setServerEnabled(e.target.checked);
  $("setTray").onchange = (e) => saveSetting("tray_only", e.target.checked ? "1" : "0");
  $("srvShowVisual").onclick = () => bridge.showVisualFile();
  $("newChat").onclick = () => bridge.newChat();
  $("addImage").onclick = () => bridge.addImagesDialog();
  $("send").onclick = send;
  $("stop").onclick = () => { setStatus("Stopping…", true); bridge.stop(); };
  $("input").addEventListener("input", () => { autosize(); markMode(); });
  $("input").addEventListener("keydown", (e) => {
    if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) { e.preventDefault(); send(); }
  });
  $("input").addEventListener("paste", (e) => {
    const files = Array.from(e.clipboardData?.items || []).filter((i) => i.kind === "file").map((i) => i.getAsFile()).filter(Boolean);
    if (files.length) { e.preventDefault(); addFiles(files); }
  });
  document.addEventListener("click", (e) => {
    const c = e.target.closest("[data-cmd]");
    if (c && !c.disabled) insertCommand(c.dataset.cmd);
    if (!e.target.closest(".usage-wrap")) $("usagePop").hidden = true;
  });

  // tokens and cost of the chat
  $("usageChip").onclick = () => { $("usagePop").hidden = !$("usagePop").hidden; };
  for (const id of ("actionTable teamTable").split(" ")) {
    $(id).addEventListener("change", (e) => {
      if (e.target.matches("select[data-side]")) saveUsed(e.target.closest(".team-line"));
    });
  }
  $("priceTable").addEventListener("change", (e) => {
    if (e.target.matches("input[data-side]")) savePrice(e.target.closest(".price-line"));
  });
  $("priceTable").addEventListener("keydown", (e) => {
    if (e.key === "Enter" && e.target.matches("input[data-side]")) e.target.blur();
  });

  $("collapseAll").onclick = () => document.querySelectorAll(".turn").forEach((x) => x.classList.add("folded"));
  $("expandAll").onclick = () => document.querySelectorAll(".turn").forEach((x) => x.classList.remove("folded"));

  // drag & drop images
  let depth = 0;
  const overlay = $("dropOverlay");
  const hasFiles = (e) => Array.from(e.dataTransfer?.types || []).includes("Files");
  window.addEventListener("dragenter", (e) => { if (!hasFiles(e)) return; e.preventDefault(); depth++; overlay.classList.add("show"); });
  window.addEventListener("dragleave", (e) => { if (!hasFiles(e)) return; depth = Math.max(0, depth - 1); if (!depth) overlay.classList.remove("show"); });
  window.addEventListener("dragover", (e) => { if (hasFiles(e)) e.preventDefault(); });
  window.addEventListener("drop", (e) => {
    e.preventDefault(); depth = 0; overlay.classList.remove("show");
    if (e.dataTransfer?.files?.length) addFiles(e.dataTransfer.files);
  });

  // close modal
  document.querySelectorAll("#closeModal [data-choice]").forEach((b) => {
    b.onclick = () => {
      $("closeModal").hidden = true;
      const remember = $("closeRemember").checked && b.dataset.choice !== "cancel";
      bridge.closeChoice(b.dataset.choice + (remember ? ":remember" : ""));
    };
  });
  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape") return;
    if (!$("usagePop").hidden) $("usagePop").hidden = true;
    else if (!$("closeModal").hidden) { $("closeModal").hidden = true; bridge.closeChoice("cancel"); }
    else if (!$("settingsView").hidden) showSettings(false);
  });
}

function showCloseModal(running) {
  const p = $("closeText");
  p.textContent = running
    ? "A request is still running. Quit stops it now. Keep in background lets it finish while the app stays in the system tray."
    : "You can quit, or keep the app running in the background (it stays in the system tray).";
  p.classList.toggle("warn", running);
  $("closeModal").hidden = false;
}

/* ---------------- boot ---------------- */
new QWebChannel(qt.webChannelTransport, (channel) => {
  bridge = channel.objects.bridge;
  bridge.stateChanged.connect((s) => applyState(JSON.parse(s)));
  bridge.uiEvent.connect((s) => onEvent(JSON.parse(s)));
  bridge.imagesChanged.connect((s) => { images = JSON.parse(s); renderImages(); });
  bridge.askClose.connect(showCloseModal);
  wireUi();
  bridge.getState((s) => { applyState(JSON.parse(s)); $("input").focus(); });
});
