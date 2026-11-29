import { API_URL, TEAM_NAME, TIMEZONE } from "./config.js";

const DISCIPLINES = {
  mechanical: "Mechanical",
  firmware: "Firmware",
  electrical: "Electrical",
  intelligent_systems: "Intelligent Systems",
  science: "Science",
  mission_controls: "Mission Controls",
};
const STATUS = { in_progress: "In progress", inactive: "Inactive", completed: "Completed" };
const STATUS_ORDER = ["in_progress", "inactive", "completed"];

const state = {
  me: null,
  isLead: false,
  tab: localGet("tab") || "checkins",
  subsystems: [], projects: [], members: [], subMembers: [], projMembers: [], cycles: [],
  memberMap: {}, subMap: {}, projMap: {},
  cycleId: null, cycleData: {}, checkinSub: "",
  statusFilter: "all",
  memberSearch: "", memberDisc: "", memberSub: "",
  assigning: null,
};

const app = document.getElementById("app");
document.getElementById("team-name").textContent = TEAM_NAME;
document.title = `${TEAM_NAME} · Team Tracker`;

// =====================================================================
// Utilities
// =====================================================================
function esc(value) {
  return String(value ?? "").replace(/[&<>"']/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
}
function localGet(k) { try { return localStorage.getItem("tt:" + k); } catch { return null; } }
function localSet(k, v) { try { localStorage.setItem("tt:" + k, v); } catch { /* storage unavailable */ } }
function localRemove(k) { try { localStorage.removeItem("tt:" + k); } catch { /* storage unavailable */ } }

function fmtDate(iso, opts = { weekday: "long", month: "short", day: "numeric", hour: "numeric", minute: "2-digit" }) {
  return new Date(iso).toLocaleString("en-US", { ...opts, timeZone: TIMEZONE });
}
const fmtShort = (iso) => fmtDate(iso, { weekday: "short", month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });

let toastTimer;
function toast(msg, error = false) {
  const el = document.getElementById("toast");
  el.textContent = msg;
  el.className = "toast" + (error ? " error" : "");
  el.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => (el.hidden = true), error ? 6000 : 3500);
}

const byKey = (arr, key = "id") => Object.fromEntries(arr.map((x) => [x[key], x]));
const groupBy = (arr, fn) => arr.reduce((acc, x) => ((acc[fn(x)] ||= []).push(x), acc), {});
const k = (sid, pid) => `${sid}|${pid || ""}`;

function memberName(id) {
  const m = state.memberMap[id];
  return m ? m.display_name || m.username || id : "Unknown member";
}
function avatar(id, cls = "avatar") {
  const src = state.memberMap[id]?.avatar_url;
  return src
    ? `<img class="${cls}" src="${esc(src)}" alt="" referrerpolicy="no-referrer" loading="lazy">`
    : `<span class="${cls}"></span>`;
}
function projectLabel(sid, pid) {
  const s = state.subMap[sid]?.name || "Unknown";
  return pid ? `${s} › ${state.projMap[pid]?.name || "Unknown project"}` : `${s} (general)`;
}
function disciplineText(m) {
  return (m.disciplines || []).map((d) => DISCIPLINES[d]).filter(Boolean).join(", ");
}

// =====================================================================
// API
// =====================================================================
let token = localGet("token");

function signOut() {
  token = null;
  localRemove("token");
  location.reload();
}

// Resolves to { data, error, status } and never rejects.
async function api(path, { method = "GET", body } = {}) {
  const headers = { Authorization: `Bearer ${token}` };
  if (body) headers["Content-Type"] = "application/json";
  try {
    const res = await fetch(API_URL + path, { method, headers, body: body && JSON.stringify(body) });
    const data = res.status === 204 ? null : await res.json().catch(() => null);
    if (res.ok) return { data, error: null, status: res.status };
    if (res.status === 401) signOut(); // expired or invalid session
    return { data, error: { message: data?.error || `Request failed (${res.status})` }, status: res.status };
  } catch {
    return { data: null, error: { message: "Can't reach the server. Try again in a moment." }, status: 0 };
  }
}

const path = (...parts) => "/api/" + parts.map(encodeURIComponent).join("/");

// =====================================================================
// Data
// =====================================================================
async function loadAll() {
  const { data, error } = await api("/api/data");
  if (error) return toast(error.message, true); // keep whatever is already on screen
  const {
    subsystems: subs, projects: projs, members: mems,
    subsystem_members: sm, project_members: pm, cycles,
  } = data;

  state.subsystems = subs;
  state.projects = projs;
  state.memberMap = byKey(mems, "discord_id");           // includes people who left (for old updates)
  state.members = mems.filter((m) => m.in_guild)
    .sort((a, b) => memberName(a.discord_id).localeCompare(memberName(b.discord_id)));
  state.subMembers = sm.filter((r) => state.memberMap[r.member_id]?.in_guild);
  state.projMembers = pm.filter((r) => state.memberMap[r.member_id]?.in_guild);
  state.cycles = cycles;
  state.subMap = byKey(subs);
  state.projMap = byKey(projs);
  if (!state.cycles.some((c) => c.id === state.cycleId)) state.cycleId = state.cycles[0]?.id || null;
}

async function cycleData(id, force = false) {
  if (!force && state.cycleData[id]) return state.cycleData[id];
  const { data, error } = await api(path("cycles", id));
  if (error) {
    toast(error.message, true);
    return { updates: [], summaries: [], assignments: [] }; // not cached, so it is retried
  }
  return (state.cycleData[id] = data);
}

async function mutate(request, okMsg) {
  const { error } = await request;
  if (error) {
    toast(error.message, true);
    return false;
  }
  await loadAll();
  render();
  if (okMsg) toast(okMsg);
  return true;
}

// =====================================================================
// Auth + shell
// =====================================================================
// After Discord login the API sends us back here with #token=… (or #error=…).
function finishSignIn() {
  const params = new URLSearchParams(location.hash.slice(1));
  if (!params.has("token") && !params.has("error")) return null;
  history.replaceState(null, "", location.pathname + location.search);
  if (params.has("error")) return params.get("error");
  // Only accept a token for a login this tab started, not one pasted into a link.
  const nonce = sessionStorage.getItem("tt:nonce");
  sessionStorage.removeItem("tt:nonce");
  if (!nonce || params.get("nonce") !== nonce) return "Sign-in expired. Please try again.";
  token = params.get("token");
  localSet("token", token);
  return null;
}

async function boot() {
  const signInError = finishSignIn();
  if (signInError) toast(signInError, true);
  if (!token) return renderLogin();

  const { data: me, error, status } = await api("/api/me");
  if (status === 403) {
    return renderMessage(
      "You're not on the team roster yet",
      `Signed in as ${me?.name || "Discord user"}, but you weren't found in the Discord server. ` +
      "If you just joined, wait a couple of minutes for the bot to sync and refresh.",
      true,
    );
  }
  if (error) return renderMessage("Couldn't load your profile", error.message, true);
  state.me = me;
  state.isLead = me.is_lead || me.is_admin;
  renderUser();
  document.getElementById("tabs").hidden = false;
  await loadAll();
  render();
}

function renderLogin() {
  document.getElementById("user").innerHTML = "";
  app.innerHTML = `
    <div class="card login">
      <h1>${esc(TEAM_NAME)} Team Tracker</h1>
      <p class="muted">Weekly check-ins, subsystem summaries, and team assignments.</p>
      <button class="btn discord" data-action="sign-in">Log in with Discord</button>
      <p class="muted small" style="margin-top:16px">Only members of the team's Discord server can sign in.
      Leads and admins can edit.</p>
    </div>`;
}

function renderMessage(title, body, withSignOut = false) {
  app.innerHTML = `
    <div class="card login">
      <h1>${esc(title)}</h1>
      <p class="muted">${esc(body)}</p>
      ${withSignOut ? `<button class="btn" data-action="sign-out">Sign out</button>` : ""}
    </div>`;
}

function renderUser() {
  const id = state.me.discord_id;
  state.memberMap[id] ||= state.me; // avatar() reads memberMap, which loads after this
  document.getElementById("user").innerHTML = `
    ${avatar(id)}
    <span>${esc(state.me.display_name || state.me.username)}</span>
    ${state.me.is_admin ? `<span class="badge lead">Admin</span>` : state.me.is_lead ? `<span class="badge lead">Lead</span>` : ""}
    <button class="btn ghost sm" data-action="sign-out">Sign out</button>`;
}

function render() {
  document.querySelectorAll("#tabs button").forEach((b) => b.classList.toggle("active", b.dataset.tab === state.tab));
  if (state.tab === "subsystems") renderSubsystems();
  else if (state.tab === "members") renderMembers();
  else renderCheckins();
}

// =====================================================================
// Check-ins tab
// =====================================================================
async function renderCheckins() {
  if (!state.cycles.length) {
    app.innerHTML = `<div class="card empty">No check-ins yet. The first one goes out Friday at noon
      (or an admin can run <code>/checkin_start</code> in Discord).</div>`;
    return;
  }
  const cycle = state.cycles.find((c) => c.id === state.cycleId) || state.cycles[0];
  if (!state.cycleData[cycle.id]) app.innerHTML = `<p class="muted center">Loading check-ins…</p>`;
  const data = await cycleData(cycle.id);
  if (state.tab !== "checkins" || state.cycleId !== cycle.id) return; // user navigated away

  const isLatest = cycle.id === state.cycles[0].id;
  const updatesBy = groupBy(data.updates, (u) => k(u.subsystem_id, u.project_id));
  const summaryBy = Object.fromEntries(data.summaries.map((s) => [k(s.subsystem_id, s.project_id), s]));
  const done = new Set(data.updates.map((u) => `${u.member_id}|${k(u.subsystem_id, u.project_id)}`));
  // Missing is computed from current assignments, so it is only meaningful for the latest week.
  const missing = isLatest
    ? data.assignments.filter((a) => !done.has(`${a.member_id}|${k(a.subsystem_id, a.project_id)}`))
    : [];
  const submittedExpected = isLatest
    ? data.assignments.length - missing.length
    : null;
  const blockers = data.updates.filter((u) => (u.blockers || "").trim());
  const late = data.updates.filter((u) => u.is_late);
  const open = Date.now() < new Date(cycle.due_at).getTime();
  const ctx = { updates: data.updates, updatesBy, summaryBy, missing };

  const cycleOptions = state.cycles.map((c) =>
    `<option value="${c.id}" ${c.id === cycle.id ? "selected" : ""}>Week due ${esc(fmtShort(c.due_at))}</option>`).join("");
  const subOptions = state.subsystems.map((s) =>
    `<option value="${s.id}" ${s.id === state.checkinSub ? "selected" : ""}>${esc(s.name)}</option>`).join("");

  const missingByMember = groupBy(missing, (a) => a.member_id);
  const missingCard = state.isLead && isLatest ? `
    <div class="card">
      <div class="row"><h3>Missing check-ins</h3><span class="badge ${missing.length ? "danger" : "completed"}">${Object.keys(missingByMember).length} people</span></div>
      ${missing.length ? `<ul class="blocker-list" style="margin-top:8px">${Object.entries(missingByMember).map(([id, rows]) => `
        <li>${avatar(id)}<div><strong>${esc(memberName(id))}</strong>
          <div class="where">${rows.map((a) => esc(projectLabel(a.subsystem_id, a.project_id))).join(" · ")}</div></div></li>`).join("")}
      </ul>` : `<p class="muted">Everyone's in ✅</p>`}
    </div>` : "";

  const blockerCard = blockers.length ? `
    <div class="card">
      <div class="row"><h3>Blockers, conflicts &amp; dependencies</h3><span class="badge danger">${blockers.length}</span></div>
      <ul class="blocker-list" style="margin-top:8px">${blockers.map((u) => `
        <li>${avatar(u.member_id)}<div><strong>${esc(memberName(u.member_id))}</strong>
          <span class="where">· ${esc(projectLabel(u.subsystem_id, u.project_id))}</span>
          <div class="pre">${esc(u.blockers)}</div></div></li>`).join("")}
      </ul>
    </div>` : "";

  const subs = state.subsystems.filter((s) => !state.checkinSub || s.id === state.checkinSub);
  const sections = subs.map((s) => subsystemSection(s, ctx)).filter(Boolean).join("");

  app.innerHTML = `
    <div class="toolbar">
      <select data-change="cycle" aria-label="Week">${cycleOptions}</select>
      <select data-change="checkin-sub" aria-label="Subsystem"><option value="">All subsystems</option>${subOptions}</select>
      <span class="spacer"></span>
      <button class="btn" data-action="refresh">Refresh</button>
      ${state.isLead ? `<button class="btn primary" data-action="regenerate">Regenerate summaries</button>` : ""}
    </div>

    <div class="due-banner">📅 Due ${esc(fmtDate(cycle.due_at))}
      ${open ? `<span class="badge in_progress">Open</span>` : `<span class="badge">Closed</span>`}
      ${cycle.summarized_at ? `<span class="muted small">Summarized ${esc(fmtShort(cycle.summarized_at))}</span>` : ""}
    </div>

    <div class="stats">
      <div class="card stat ${submittedExpected !== null && missing.length === 0 ? "good" : ""}">
        <div class="num">${submittedExpected !== null ? `${submittedExpected}/${data.assignments.length}` : data.updates.length}</div>
        <div class="lbl">${submittedExpected !== null ? "Check-ins submitted" : "Updates submitted"}</div></div>
      <div class="card stat ${blockers.length ? "bad" : ""}"><div class="num">${blockers.length}</div><div class="lbl">Blockers reported</div></div>
      <div class="card stat ${late.length ? "warn" : ""}"><div class="num">${late.length}</div><div class="lbl">Late updates</div></div>
      ${state.isLead && isLatest ? `<div class="card stat ${missing.length ? "bad" : "good"}"><div class="num">${Object.keys(missingByMember).length}</div><div class="lbl">People missing</div></div>` : ""}
    </div>

    <div class="stack">
      ${missingCard}
      ${blockerCard}
      <div class="section-title">By subsystem &amp; project</div>
      ${sections || `<div class="card empty">No updates for this week yet.</div>`}
    </div>`;
}

function subsystemSection(s, ctx) {
  const projs = state.projects.filter((p) => p.subsystem_id === s.id);
  const subUpdates = ctx.updates.filter((u) => u.subsystem_id === s.id);
  const subMissing = ctx.missing.filter((a) => a.subsystem_id === s.id);
  const shown = projs.filter((p) => p.status === "in_progress" || ctx.updatesBy[k(s.id, p.id)]);
  const general = ctx.updatesBy[k(s.id, null)] || [];
  const generalMissing = subMissing.filter((a) => !a.project_id).map((a) => a.member_id);
  if (!subUpdates.length && !shown.length && !generalMissing.length) return "";

  const cards = shown.map((p) => projectCard(
    p.name, p.status, ctx.summaryBy[k(s.id, p.id)], ctx.updatesBy[k(s.id, p.id)] || [],
    subMissing.filter((a) => a.project_id === p.id).map((a) => a.member_id),
  ));
  if (general.length || generalMissing.length) {
    cards.push(projectCard("General", null, null, general, generalMissing));
  }
  const nBlock = subUpdates.filter((u) => (u.blockers || "").trim()).length;

  return `
    <section class="card stack">
      <div class="sub-head">
        <h2>${esc(s.name)}</h2>
        <span class="badge">${subUpdates.length} update${subUpdates.length === 1 ? "" : "s"}</span>
        ${nBlock ? `<span class="badge danger">${nBlock} blocker${nBlock === 1 ? "" : "s"}</span>` : ""}
      </div>
      ${summaryBlock(ctx.summaryBy[k(s.id, null)], "Subsystem summary")}
      <div class="projects-grid">${cards.join("")}</div>
    </section>`;
}

function projectCard(title, status, summary, updates, missingIds) {
  return `
    <div class="project stack">
      <div class="row"><h3>${esc(title)}</h3>${status ? `<span class="badge ${status}">${STATUS[status]}</span>` : ""}</div>
      ${summaryBlock(summary, "Auto summary")}
      ${updates.length
        ? `<details ${updates.length <= 3 ? "open" : ""}><summary>${updates.length} individual update${updates.length === 1 ? "" : "s"}</summary>
             ${updates.map(updateHtml).join("")}</details>`
        : `<p class="muted small">No updates yet.</p>`}
      ${state.isLead && missingIds.length
        ? `<div class="missing-line">Missing: ${missingIds.map((id) => esc(memberName(id))).join(", ")}</div>` : ""}
    </div>`;
}

function summaryBlock(s, label) {
  if (!s) return "";
  return `<div class="summary"><span class="lbl">${label}${s.generated_by === "llm" ? " · AI" : ""}</span>${esc(s.summary)}</div>`;
}

function updateHtml(u) {
  const blocker = (u.blockers || "").trim();
  return `
    <div class="update">
      <div class="who">${avatar(u.member_id)} ${esc(memberName(u.member_id))}
        ${u.is_late ? `<span class="badge late">Late</span>` : ""}
        <span class="spacer"></span><span class="muted small">${esc(fmtShort(u.submitted_at))}</span></div>
      <dl>
        <dt>Progress</dt><dd>${esc(u.progress)}</dd>
        <dt>Blockers</dt><dd class="${blocker ? "blocker" : "muted"}">${blocker ? esc(blocker) : "None"}</dd>
        <dt>Next steps</dt><dd>${esc(u.next_steps || "—")}</dd>
      </dl>
    </div>`;
}

// =====================================================================
// Subsystems & projects tab
// =====================================================================
function renderSubsystems() {
  const lead = state.isLead;
  const counts = Object.fromEntries(STATUS_ORDER.map((s) => [s, state.projects.filter((p) => p.status === s).length]));
  const filters = ["all", ...STATUS_ORDER].map((s) => `
    <button class="chip toggle ${state.statusFilter === s ? "on" : ""}" data-action="status-filter" data-status="${s}">
      ${s === "all" ? "All" : STATUS[s]} (${s === "all" ? state.projects.length : counts[s]})</button>`).join("");

  app.innerHTML = `
    <div class="toolbar">
      <div class="chips">${filters}</div>
      <span class="spacer"></span>
      ${lead ? `<input type="text" id="new-subsystem" placeholder="New subsystem name" aria-label="New subsystem name">
                <button class="btn primary" data-action="add-subsystem">Add subsystem</button>` : ""}
    </div>
    ${lead ? "" : `<p class="muted small">Only leads and admins can edit subsystems and assignments.</p>`}
    <div class="stack">${state.subsystems.map(subCard).join("") || `<div class="card empty">No subsystems yet.</div>`}</div>`;
}

function subCard(s) {
  const lead = state.isLead;
  const projs = state.projects.filter((p) => p.subsystem_id === s.id);
  const projIds = new Set(projs.map((p) => p.id));
  const direct = state.subMembers.filter((r) => r.subsystem_id === s.id).map((r) => r.member_id);
  const people = new Set([...direct, ...state.projMembers.filter((r) => projIds.has(r.project_id)).map((r) => r.member_id)]);

  const groups = STATUS_ORDER
    .filter((st) => state.statusFilter === "all" || state.statusFilter === st)
    .map((st) => {
      const list = projs.filter((p) => p.status === st);
      return list.length
        ? `<div class="status-group"><h4>${STATUS[st]} · ${list.length}</h4>${list.map(projRow).join("")}</div>`
        : "";
    }).join("");

  return `
    <section class="card sub-card">
      <div class="sub-head">
        <h2>${esc(s.name)}</h2>
        <span class="badge">${projs.length} project${projs.length === 1 ? "" : "s"}</span>
        <span class="badge">${people.size} ${people.size === 1 ? "person" : "people"}</span>
        <span class="spacer"></span>
        ${lead ? `<button class="btn sm" data-action="rename-subsystem" data-id="${s.id}">Rename</button>
                  <button class="btn sm danger" data-action="delete-subsystem" data-id="${s.id}">Delete</button>` : ""}
      </div>
      <div class="row" style="margin-top:10px">
        <span class="muted small">General members:</span>
        <div class="chips">
          ${direct.map((id) => memberChip(id, lead && { action: "remove-sub-member", target: s.id })).join("")
            || `<span class="muted small">none</span>`}
          ${lead ? memberSelect("add-sub-member", s.id, direct) : ""}
        </div>
      </div>
      <div class="projects">${groups || `<p class="muted small">No ${state.statusFilter === "all" ? "" : STATUS[state.statusFilter].toLowerCase() + " "}projects.</p>`}</div>
      ${lead ? `
        <div class="row add-row">
          <input type="text" id="new-project-${s.id}" placeholder="New project in ${esc(s.name)}" aria-label="New project name">
          <button class="btn" data-action="add-project" data-id="${s.id}">Add project</button>
        </div>` : ""}
    </section>`;
}

function projRow(p) {
  const lead = state.isLead;
  const ids = state.projMembers.filter((r) => r.project_id === p.id).map((r) => r.member_id);
  const statusControl = lead
    ? `<select data-change="project-status" data-id="${p.id}" aria-label="Status">
         ${STATUS_ORDER.map((s) => `<option value="${s}" ${p.status === s ? "selected" : ""}>${STATUS[s]}</option>`).join("")}
       </select>`
    : `<span class="badge ${p.status}">${STATUS[p.status]}</span>`;
  return `
    <div class="proj-row">
      <div class="row">
        <span class="name">${esc(p.name)}</span>
        ${statusControl}
        <span class="spacer"></span>
        ${lead ? `<button class="btn sm" data-action="rename-project" data-id="${p.id}">Rename</button>
                  <button class="btn sm danger" data-action="delete-project" data-id="${p.id}">Delete</button>` : ""}
      </div>
      <div class="chips">
        ${ids.map((id) => memberChip(id, lead && { action: "remove-proj-member", target: p.id })).join("")
          || `<span class="muted small">No members yet</span>`}
        ${lead ? memberSelect("add-proj-member", p.id, ids) : ""}
      </div>
    </div>`;
}

function memberChip(id, remove) {
  return `<span class="chip">${avatar(id)}${esc(memberName(id))}${remove
    ? `<button class="x" title="Remove" aria-label="Remove ${esc(memberName(id))}" data-action="${remove.action}" data-target="${remove.target}" data-member="${id}">×</button>`
    : ""}</span>`;
}

function memberSelect(change, target, exclude) {
  const skip = new Set(exclude);
  const options = state.members.filter((m) => !skip.has(m.discord_id)).map((m) => {
    const d = disciplineText(m);
    return `<option value="${m.discord_id}">${esc(memberName(m.discord_id))}${d ? ` — ${esc(d)}` : ""}</option>`;
  }).join("");
  return `<select data-change="${change}" data-target="${target}" aria-label="Add member"><option value="">+ Add member…</option>${options}</select>`;
}

// =====================================================================
// Members tab
// =====================================================================
function renderMembers() {
  const discOptions = Object.entries(DISCIPLINES).map(([v, l]) =>
    `<option value="${v}" ${state.memberDisc === v ? "selected" : ""}>${l}</option>`).join("");
  const subOptions = state.subsystems.map((s) =>
    `<option value="${s.id}" ${state.memberSub === s.id ? "selected" : ""}>${esc(s.name)}</option>`).join("");
  app.innerHTML = `
    <div class="toolbar">
      <input type="search" data-input="member-search" placeholder="Search members…" value="${esc(state.memberSearch)}" aria-label="Search members">
      <select data-change="member-disc" aria-label="Discipline"><option value="">All disciplines</option>${discOptions}</select>
      <select data-change="member-sub" aria-label="Subsystem"><option value="">All subsystems</option>
        <option value="__none" ${state.memberSub === "__none" ? "selected" : ""}>Unassigned</option>${subOptions}</select>
      <span class="spacer"></span>
      <span class="muted small" id="member-count"></span>
    </div>
    ${state.isLead ? "" : `<p class="muted small">Only leads and admins can edit. Set your own disciplines with <code>/disciplines</code> in Discord.</p>`}
    <div class="card table-wrap">
      <table>
        <thead><tr><th>Member</th><th>Disciplines</th><th>Subsystems &amp; projects</th>${state.isLead ? "<th></th>" : ""}</tr></thead>
        <tbody id="member-rows"></tbody>
      </table>
    </div>`;
  renderMemberRows();
}

function assignmentsOf(id) {
  const direct = state.subMembers.filter((r) => r.member_id === id).map((r) => ({ sid: r.subsystem_id, pid: null }));
  const projs = state.projMembers.filter((r) => r.member_id === id)
    .map((r) => ({ sid: state.projMap[r.project_id]?.subsystem_id, pid: r.project_id }))
    .filter((a) => a.sid);
  return [...direct, ...projs];
}

function renderMemberRows() {
  const q = state.memberSearch.trim().toLowerCase();
  const rows = state.members.filter((m) => {
    if (q && !`${m.display_name || ""} ${m.username || ""}`.toLowerCase().includes(q)) return false;
    if (state.memberDisc && !(m.disciplines || []).includes(state.memberDisc)) return false;
    const subs = new Set(assignmentsOf(m.discord_id).map((a) => a.sid));
    if (state.memberSub === "__none" && subs.size) return false;
    if (state.memberSub && state.memberSub !== "__none" && !subs.has(state.memberSub)) return false;
    return true;
  });

  const lead = state.isLead;
  document.getElementById("member-count").textContent = `${rows.length} of ${state.members.length} members`;
  document.getElementById("member-rows").innerHTML = rows.map((m) => {
    const id = m.discord_id;
    const discs = lead
      ? Object.entries(DISCIPLINES).map(([v, l]) =>
          `<button class="chip toggle ${(m.disciplines || []).includes(v) ? "on" : ""}" data-action="toggle-discipline" data-member="${id}" data-disc="${v}">${l}</button>`).join("")
      : (m.disciplines || []).map((d) => `<span class="chip plain">${esc(DISCIPLINES[d] || d)}</span>`).join("") || `<span class="muted small">—</span>`;
    const assigned = assignmentsOf(id).map((a) => {
      const st = a.pid ? state.projMap[a.pid]?.status : null;
      return `<span class="chip plain" ${st && st !== "in_progress" ? `title="${STATUS[st]}" style="opacity:.6"` : ""}>${esc(projectLabel(a.sid, a.pid))}</span>`;
    }).join("") || `<span class="muted small">Unassigned</span>`;
    return `
      <tr>
        <td><div class="person">${avatar(id, "avatar lg")}<div>
          <div><strong>${esc(memberName(id))}</strong>
            ${m.is_admin ? `<span class="badge lead">Admin</span>` : m.is_lead ? `<span class="badge lead">Lead</span>` : ""}</div>
          <div class="handle">@${esc(m.username || "")}</div></div></div></td>
        <td><div class="chips">${discs}</div></td>
        <td><div class="chips">${assigned}</div></td>
        ${lead ? `<td><button class="btn sm" data-action="open-assign" data-member="${id}">Assign</button></td>` : ""}
      </tr>`;
  }).join("") || `<tr><td colspan="4" class="empty">No members match.</td></tr>`;
}

function openAssign(id) {
  state.assigning = id;
  const direct = new Set(state.subMembers.filter((r) => r.member_id === id).map((r) => r.subsystem_id));
  const projs = new Set(state.projMembers.filter((r) => r.member_id === id).map((r) => r.project_id));
  document.getElementById("assign-title").textContent = `Assign ${memberName(id)}`;
  document.getElementById("assign-body").innerHTML = state.subsystems.map((s) => `
    <fieldset>
      <legend>${esc(s.name)}</legend>
      <label><input type="checkbox" data-kind="s" value="${s.id}" ${direct.has(s.id) ? "checked" : ""}> General (no specific project)</label>
      ${state.projects.filter((p) => p.subsystem_id === s.id).map((p) => `
        <label><input type="checkbox" data-kind="p" value="${p.id}" ${projs.has(p.id) ? "checked" : ""}> ${esc(p.name)}
          ${p.status !== "in_progress" ? `<span class="badge ${p.status}">${STATUS[p.status]}</span>` : ""}</label>`).join("")}
    </fieldset>`).join("");
  document.getElementById("assign-dialog").showModal();
}

async function saveAssign() {
  const id = state.assigning;
  const boxes = [...document.querySelectorAll("#assign-body input[type=checkbox]")];
  const want = (kind) => new Set(boxes.filter((b) => b.dataset.kind === kind && b.checked).map((b) => b.value));
  const wantS = want("s");
  const wantP = want("p");
  const haveS = new Set(state.subMembers.filter((r) => r.member_id === id).map((r) => r.subsystem_id));
  const haveP = new Set(state.projMembers.filter((r) => r.member_id === id).map((r) => r.project_id));
  const addS = [...wantS].filter((x) => !haveS.has(x));
  const delS = [...haveS].filter((x) => !wantS.has(x));
  const addP = [...wantP].filter((x) => !haveP.has(x));
  const delP = [...haveP].filter((x) => !wantP.has(x));

  const change = (kind, target, method) => api(path(kind, target, "members", id), { method });
  const ops = [
    ...addS.map((sid) => change("subsystems", sid, "PUT")),
    ...addP.map((pid) => change("projects", pid, "PUT")),
    ...delS.map((sid) => change("subsystems", sid, "DELETE")),
    ...delP.map((pid) => change("projects", pid, "DELETE")),
  ];
  const results = await Promise.all(ops);
  const failed = results.find((r) => r.error);
  if (failed) return toast(failed.error.message, true);

  document.getElementById("assign-dialog").close();
  await loadAll();
  render();
  toast(ops.length ? "Saved — Discord roles update within a couple of minutes." : "No changes.");
}

// =====================================================================
// Actions
// =====================================================================
const actions = {
  "sign-in": () => {
    const nonce = Array.from(crypto.getRandomValues(new Uint8Array(16)), (b) => b.toString(16).padStart(2, "0")).join("");
    sessionStorage.setItem("tt:nonce", nonce);
    location.assign(`${API_URL}/auth/login?nonce=${nonce}`);
  },
  "sign-out": () => signOut(),
  tab: (el) => { state.tab = el.dataset.tab; localSet("tab", state.tab); render(); },

  refresh: async () => {
    await loadAll();
    if (state.cycleId) await cycleData(state.cycleId, true);
    render();
  },
  regenerate: async () => {
    const id = state.cycleId;
    const { error } = await api(path("cycles", id, "request-summary"), { method: "POST" });
    if (error) return toast(error.message, true);
    toast("Requested — the bot will refresh summaries within about a minute.");
    setTimeout(async () => {
      await cycleData(id, true);
      if (state.tab === "checkins" && state.cycleId === id) renderCheckins();
    }, 75_000);
  },

  "status-filter": (el) => { state.statusFilter = el.dataset.status; renderSubsystems(); },

  "add-subsystem": () => {
    const name = document.getElementById("new-subsystem").value.trim();
    if (!name) return toast("Enter a subsystem name first.", true);
    const sort = Math.max(0, ...state.subsystems.map((s) => s.sort_order || 0)) + 1;
    return mutate(api("/api/subsystems", { method: "POST", body: { name, sort_order: sort } }), `Added ${name}. Its Discord role is created on the next sync.`);
  },
  "rename-subsystem": (el) => {
    const s = state.subMap[el.dataset.id];
    const name = prompt("Rename subsystem", s.name)?.trim();
    if (!name || name === s.name) return;
    return mutate(api(path("subsystems", s.id), { method: "PATCH", body: { name } }), "Renamed. The Discord role follows on the next sync.");
  },
  "delete-subsystem": (el) => {
    const s = state.subMap[el.dataset.id];
    if (!confirm(`Delete "${s.name}"? This also deletes its projects and all their check-in history.\n\nTip: to keep history, mark projects Inactive or Completed instead.`)) return;
    return mutate(api(path("subsystems", s.id), { method: "DELETE" }), `Deleted ${s.name}.`);
  },

  "add-project": (el) => {
    const input = document.getElementById(`new-project-${el.dataset.id}`);
    const name = input.value.trim();
    if (!name) return toast("Enter a project name first.", true);
    const sort = Math.max(0, ...state.projects.filter((p) => p.subsystem_id === el.dataset.id).map((p) => p.sort_order || 0)) + 1;
    const body = { subsystem_id: el.dataset.id, name, sort_order: sort };
    return mutate(api("/api/projects", { method: "POST", body }), `Added ${name}.`);
  },
  "rename-project": (el) => {
    const p = state.projMap[el.dataset.id];
    const name = prompt("Rename project", p.name)?.trim();
    if (!name || name === p.name) return;
    return mutate(api(path("projects", p.id), { method: "PATCH", body: { name } }), "Renamed.");
  },
  "delete-project": (el) => {
    const p = state.projMap[el.dataset.id];
    if (!confirm(`Delete "${p.name}" and all of its check-in history?\n\nTip: mark it Completed or Inactive to keep the history.`)) return;
    return mutate(api(path("projects", p.id), { method: "DELETE" }), `Deleted ${p.name}.`);
  },

  "remove-proj-member": (el) => mutate(
    api(path("projects", el.dataset.target, "members", el.dataset.member), { method: "DELETE" })),
  "remove-sub-member": (el) => mutate(
    api(path("subsystems", el.dataset.target, "members", el.dataset.member), { method: "DELETE" })),

  "toggle-discipline": async (el) => {
    const m = state.memberMap[el.dataset.member];
    const set = new Set(m.disciplines || []);
    set.has(el.dataset.disc) ? set.delete(el.dataset.disc) : set.add(el.dataset.disc);
    const disciplines = Object.keys(DISCIPLINES).filter((d) => set.has(d));
    const { error } = await api(path("members", m.discord_id), { method: "PATCH", body: { disciplines } });
    if (error) return toast(error.message, true);
    m.disciplines = disciplines;     // update in place so the search box keeps focus
    renderMemberRows();
  },
  "open-assign": (el) => openAssign(el.dataset.member),
  "save-assign": () => saveAssign(),
};

const changes = {
  cycle: (el) => { state.cycleId = el.value; renderCheckins(); },
  "checkin-sub": (el) => { state.checkinSub = el.value; renderCheckins(); },
  "project-status": (el) => mutate(
    api(path("projects", el.dataset.id), { method: "PATCH", body: { status: el.value } }),
    `Marked ${STATUS[el.value].toLowerCase()}.`),
  "add-proj-member": (el) => el.value && mutate(
    api(path("projects", el.dataset.target, "members", el.value), { method: "PUT" }),
    `Added ${memberName(el.value)}.`),
  "add-sub-member": (el) => el.value && mutate(
    api(path("subsystems", el.dataset.target, "members", el.value), { method: "PUT" }),
    `Added ${memberName(el.value)}.`),
  "member-disc": (el) => { state.memberDisc = el.value; renderMemberRows(); },
  "member-sub": (el) => { state.memberSub = el.value; renderMemberRows(); },
};

document.addEventListener("click", async (e) => {
  const el = e.target.closest("[data-action]");
  if (!el || !actions[el.dataset.action]) return;
  e.preventDefault();
  try { await actions[el.dataset.action](el); } catch (err) { console.error(err); toast(err.message || String(err), true); }
});
document.addEventListener("change", async (e) => {
  const el = e.target.closest("[data-change]");
  if (!el || !changes[el.dataset.change]) return;
  try { await changes[el.dataset.change](el); } catch (err) { console.error(err); toast(err.message || String(err), true); }
});
document.addEventListener("input", (e) => {
  if (e.target.dataset.input === "member-search") {
    state.memberSearch = e.target.value;
    renderMemberRows();
  }
});
document.addEventListener("keydown", (e) => {
  if (e.key !== "Enter") return;
  if (e.target.id === "new-subsystem") actions["add-subsystem"]();
  else if (e.target.id?.startsWith("new-project-")) actions["add-project"]({ dataset: { id: e.target.id.slice(12) } });
});

// Signing out in one tab signs out the others.
window.addEventListener("storage", (e) => {
  if (e.key === "tt:token" && !e.newValue) location.reload();
});

boot().catch((err) => {
  console.error(err);
  renderMessage("Something went wrong", err.message || String(err));
});
