"use strict";
/* Vexor dashboard front-end. All text is inserted with textContent (no innerHTML). */

const S = { me: null, csrf: "", guilds: [], sidebarGuild: null };
const app = document.getElementById("app");

/* ---------------- tiny DOM helpers ---------------- */
function h(tag, props, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(props || {})) {
    if (v == null || v === false) continue;
    if (k === "class") e.className = v;
    else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
    else if (k === "checked" || k === "disabled") e[k] = !!v;
    else e.setAttribute(k, v === true ? "" : v);
  }
  for (const kid of kids.flat(Infinity)) {
    if (kid == null || kid === false) continue;
    e.append(kid.nodeType ? kid : document.createTextNode(String(kid)));
  }
  return e;
}
const NS = "http://www.w3.org/2000/svg";
function sv(tag, props, ...kids) {
  const e = document.createElementNS(NS, tag);
  for (const [k, v] of Object.entries(props || {})) e.setAttribute(k, v);
  for (const kid of kids.flat()) if (kid) e.append(kid);
  return e;
}
const ICONS = {
  home: "M3 11l9-8 9 8v10a1 1 0 0 1-1 1h-5v-7H9v7H4a1 1 0 0 1-1-1z",
  server: "M4 4h16v6H4zM4 14h16v6H4zM8 7h.01M8 17h.01",
  mod: "M14 4l6 6-3 3-6-6zM3 21l8-8M9 7l-3 3",
  zap: "M13 2L4 14h7l-1 8 9-12h-7z",
  trophy: "M8 21h8M12 17v4M7 4h10v5a5 5 0 0 1-10 0zM17 5h3v2a3 3 0 0 1-3 3M7 5H4v2a3 3 0 0 0 3 3",
  list: "M4 6h16M4 12h16M4 18h10",
  db: "M12 3c4.4 0 8 1.3 8 3s-3.6 3-8 3-8-1.3-8-3 3.6-3 8-3zM4 6v12c0 1.7 3.6 3 8 3s8-1.3 8-3V6M4 12c0 1.7 3.6 3 8 3s8-1.3 8-3",
  term: "M4 17l6-6-6-6M12 19h8",
  lock: "M5 11h14v10H5zM8 11V7a4 4 0 0 1 8 0v4",
  menu: "M4 6h16M4 12h16M4 18h16",
  out: "M9 21H5V3h4M16 17l5-5-5-5M21 12H9",
  grid: "M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14h7v7h-7z",
  key: "M21 2l-2 2m-7.6 7.6a5.5 5.5 0 1 1-7.8 7.8 5.5 5.5 0 0 1 7.8-7.8zm0 0L15.5 7.5m0 0l3 3L22 7l-3-3m-3.5 3.5L19 4",
  check: "M5 12.5l4.5 4.5L19 7.5",
  x: "M6 6l12 12M18 6L6 18",
  smile: "M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18zM8 9h.01M16 9h.01M8 13c1 2 3 3 4 3s3-1 4-3",
  crown: "M3 19h18M4 19l-1-10 5 4 4-7 4 7 5-4-1 10",
  megaphone: "M3 11v2a2 2 0 0 0 2 2h1l3 5h2l-1-5h3l7 4V5l-7 4H9L6 4H4l1 5H4a2 2 0 0 0-1 2zM16 9v6",
  cpu: "M6 6h12v12H6zM9 2v4M15 2v4M9 18v4M15 18v4M2 9h4M2 15h4M18 9h4M18 15h4",
  refresh: "M4 12a8 8 0 0 1 14.1-5.1M20 4v5h-5M20 12a8 8 0 0 1-14.1 5.1M4 20v-5h5",
  coin: "M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18zM12 7v10M9.5 9.5c0-1.4 1.1-2.2 2.5-2.2s2.5.8 2.5 2c0 2.5-5 1.5-5 4 0 1.2 1.1 2.2 2.5 2.2s2.5-.8 2.5-2",
};
function icon(name) {
  return sv("svg", { viewBox: "0 0 24 24", fill: "none", stroke: "currentColor", "stroke-width": "2",
    "stroke-linecap": "round", "stroke-linejoin": "round" }, sv("path", { d: ICONS[name] }));
}
const fmt = (iso) => (iso ? new Date(iso).toLocaleString() : "Never");
const num = (n) => Number(n).toLocaleString();

/* ---------------- api / feedback ---------------- */
async function api(path, opts = {}) {
  const res = await fetch("/dashboard/api" + path, {
    method: opts.method || "GET", credentials: "same-origin",
    headers: { "Content-Type": "application/json", "X-CSRF-Token": S.csrf },
    body: opts.body ? JSON.stringify(opts.body) : undefined,
  });
  let data = null;
  try { data = await res.json(); } catch (e) { /* non-JSON */ }
  if (res.status === 401) { showLogin(); throw new Error("Please log in again."); }
  if (!res.ok) throw new Error((data && data.error) || "Request failed.");
  return data;
}
const REDUCED = window.matchMedia("(prefers-reduced-motion: reduce)");
function toast(msg, err) {
  const box = document.getElementById("toasts");
  while (box.children.length >= 4) box.firstElementChild.remove();
  const life = err ? 6000 : 3200;
  const t = h("div", { class: "toast" + (err ? " err" : ""), role: err ? "alert" : "status" },
    h("span", { class: "t-ic" }, icon(err ? "x" : "check")), h("span", { class: "t-msg" }, msg),
    h("i", { class: "t-bar", style: `animation-duration:${life}ms` }));
  const close = () => { if (t.dataset.c) return; t.dataset.c = 1; t.classList.add("out"); setTimeout(() => t.remove(), 260); };
  t.addEventListener("click", close);
  box.append(t);
  setTimeout(close, life);
}
async function run(btn, fn, ok) {
  if (btn) { btn.disabled = true; btn.classList.add("loading"); }
  try { const r = await fn(); if (ok) toast(ok); return r; }
  catch (e) { toast(e.message, true); return null; }
  finally { if (btn) { btn.disabled = false; btn.classList.remove("loading"); } }
}
function confirmBox(title, text, yes = "Confirm") {
  return new Promise((resolve) => {
    const done = (v) => {
      if (m.dataset.x) return; m.dataset.x = 1;
      document.removeEventListener("keydown", esc);
      m.classList.add("out"); setTimeout(() => m.remove(), 220); resolve(v);
    };
    const esc = (e) => { if (e.key === "Escape") done(false); };
    const m = h("div", { class: "modal", role: "dialog", "aria-modal": "true", onclick: (e) => e.target === m && done(false) },
      h("div", { class: "card" }, h("h3", null, title), h("p", { class: "muted" }, text),
        h("div", { class: "row", style: "justify-content:flex-end" },
          h("button", { class: "btn ghost", onclick: () => done(false) }, "Cancel"),
          h("button", { class: "btn red", onclick: () => done(true) }, yes))));
    document.addEventListener("keydown", esc);
    document.body.append(m);
  });
}
const tipEl = document.getElementById("tooltip");
function tip(el, text) {
  el.addEventListener("mousemove", (e) => {
    tipEl.textContent = text; tipEl.style.opacity = 1;
    tipEl.style.left = e.clientX + 14 + "px"; tipEl.style.top = e.clientY + 14 + "px";
  });
  el.addEventListener("mouseleave", () => (tipEl.style.opacity = 0));
}

/* ---------------- widgets ---------------- */
const sk = (c) => h("div", { class: "skel " + c });
const loading = () => h("div", { class: "skel-page", "aria-busy": "true", "aria-label": "Loading" },
  sk("sk-title"), sk("sk-sub"),
  h("div", { class: "grid g4", style: "margin-top:22px" }, [0, 1, 2, 3].map(() => h("div", { class: "card" }, sk("sk-line"), sk("sk-num")))),
  h("div", { class: "grid g2", style: "margin-top:16px" }, [0, 1].map(() => h("div", { class: "card" }, sk("sk-line"), sk("sk-block")))));
function avatar(url, name, cls = "") {
  if (url) return h("img", { class: "avatar " + cls, src: url, alt: "", loading: "lazy", referrerpolicy: "no-referrer" });
  return h("div", { class: "avatar " + cls }, (name || "?").trim().charAt(0).toUpperCase());
}
function person(p) { return h("div", { class: "person" }, avatar(p.avatar, p.name), h("span", null, p.name)); }
function toggle(checked, onchange) {
  return h("label", { class: "switch" }, h("input", { type: "checkbox", checked, onchange: (e) => onchange(e.target.checked, e.target) }), h("i"));
}
function opt(title, sub, control) {
  return h("div", { class: "opt" }, h("div", null, h("b", null, title), sub && h("small", null, sub)), control);
}
function chSelect(channels, value, onchange, none = "Disabled") {
  const s = h("select", { onchange: (e) => onchange(e.target.value || null, e.target) },
    h("option", { value: "" }, none), channels.map((c) => h("option", { value: c.id }, "#" + c.name)));
  s.value = value || "";
  return s;
}
function field(label, input, hint) { return h("div", { class: "field" }, h("label", null, label), input, hint && h("small", null, hint)); }
function numInput(value, min, max) { return h("input", { type: "number", value, min, max, step: 1 }); }
function head(title, sub, ...actions) {
  return h("div", { class: "head" }, h("div", null, h("h1", null, title), sub && h("p", null, sub)), h("div", { class: "row" }, actions));
}
function stat(label, value, sub) {
  const raw = typeof value === "number" ? String(value) : value;
  const counts = typeof raw === "string" && /^(\d{1,3}([,.\s\u00a0\u202f']\d{3})+|\d+)$/.test(raw);
  return h("div", { class: "card stat" }, h("small", null, label),
    h("b", counts ? { "data-count": Number(raw.replace(/\D/g, "")) } : null, value), sub && h("small", null, sub));
}
function animateCounts(root) {
  if (REDUCED.matches) return;
  const items = [...root.querySelectorAll("[data-count]")].map((el) => ({ el, end: Number(el.dataset.count), final: el.textContent }));
  if (!items.length) return;
  const t0 = performance.now(), DUR = 900;
  (function tick(now) {
    const p = Math.min(1, (now - t0) / DUR), e = 1 - Math.pow(1 - p, 3);
    for (const i of items) i.el.textContent = p < 1 ? num(Math.round(i.end * e)) : i.final;
    if (p < 1) requestAnimationFrame(tick);
  })(t0);
}
function reveal(box, out) {
  box.replaceChildren(out);
  if (!REDUCED.matches) {
    let i = 0;
    for (const el of box.querySelectorAll(".head,.tabs,.card")) {
      if (i >= 14) break;
      el.style.setProperty("--i", i++); el.classList.add("enter");
      el.addEventListener("animationend", () => el.classList.remove("enter"), { once: true });
    }
  }
  animateCounts(box);
}

let chartId = 0;
function chartFrame(w, hgt, max, pad) {
  const id = "c" + ++chartId;
  const svg = sv("svg", { class: "chart", viewBox: `0 0 ${w} ${hgt}` });
  svg.append(sv("defs", null,
    sv("linearGradient", { id: id + "g", x1: 0, y1: 0, x2: 0, y2: 1 }, sv("stop", { offset: "0", "stop-color": "#ff4d57" }), sv("stop", { offset: "1", "stop-color": "#8d0f18" })),
    sv("linearGradient", { id: id + "a", x1: 0, y1: 0, x2: 0, y2: 1 }, sv("stop", { offset: "0", "stop-color": "#e5252f", "stop-opacity": ".6" }), sv("stop", { offset: "1", "stop-color": "#e5252f", "stop-opacity": "0" }))));
  for (let i = 0; i <= 4; i++) {
    const y = pad.t + ((hgt - pad.t - pad.b) * i) / 4;
    svg.append(sv("line", { class: "grid", x1: pad.l, x2: w - pad.r, y1: y, y2: y }));
    const t = sv("text", { x: pad.l - 6, y: y + 3, "text-anchor": "end" }); t.textContent = Math.round(max - (max * i) / 4);
    svg.append(t);
  }
  return { svg, id };
}
function barChart(items, w = 600, hgt = 220) {
  if (!items.length) return h("div", { class: "empty" }, "No data yet.");
  const pad = { l: 38, r: 8, t: 10, b: 26 };
  const max = Math.max(1, ...items.map((i) => i.value));
  const { svg, id } = chartFrame(w, hgt, max, pad);
  const slot = (w - pad.l - pad.r) / items.length;
  items.forEach((it, i) => {
    const bh = ((hgt - pad.t - pad.b) * it.value) / max;
    const r = sv("rect", { class: "barr", style: `--i:${i}`, x: pad.l + i * slot + slot * 0.18, y: hgt - pad.b - bh, width: slot * 0.64, height: Math.max(bh, 1), rx: 4, fill: `url(#${id}g)` });
    tip(r, it.tip || `${it.label}: ${num(it.value)}`);
    svg.append(r);
    if (items.length <= 14 || i % 2 === 0) {
      const t = sv("text", { x: pad.l + i * slot + slot / 2, y: hgt - 8, "text-anchor": "middle" }); t.textContent = it.label.slice(0, 9);
      svg.append(t);
    }
  });
  return svg;
}
function lineChart(items, w = 600, hgt = 220) {
  const pad = { l: 38, r: 12, t: 12, b: 26 };
  const max = Math.max(4, ...items.map((i) => i.value));
  const { svg, id } = chartFrame(w, hgt, max, pad);
  const step = (w - pad.l - pad.r) / Math.max(1, items.length - 1);
  const pts = items.map((it, i) => [pad.l + i * step, hgt - pad.b - ((hgt - pad.t - pad.b) * it.value) / max]);
  const d = pts.map((p, i) => (i ? "L" : "M") + p[0] + " " + p[1]).join(" ");
  svg.append(sv("path", { class: "area", d: `${d} L${pts[pts.length - 1][0]} ${hgt - pad.b} L${pts[0][0]} ${hgt - pad.b}Z`, fill: `url(#${id}a)` }));
  svg.append(sv("path", { class: "line", d, pathLength: 1 }));
  pts.forEach((p, i) => {
    const c = sv("circle", { class: "pt", style: `--i:${i}`, cx: p[0], cy: p[1], r: 4 });
    tip(c, items[i].tip || `${items[i].label}: ${items[i].value}`);
    svg.append(c);
    if (i % 2 === 0) { const t = sv("text", { x: p[0], y: hgt - 8, "text-anchor": "middle" }); t.textContent = items[i].label; svg.append(t); }
  });
  return svg;
}

/* ---------------- login ---------------- */
function showLogin() {
  S.me = null;
  const errors = { denied: "Login was cancelled.", state: "Login expired. Please try again.", login_failed: "Discord login failed. Please try again." };
  const err = new URLSearchParams(location.search).get("error");
  app.replaceChildren(h("div", { class: "login" }, h("div", { class: "card" },
    h("div", { class: "logo" }, "V"), h("h1", null, "Vexor"),
    h("p", null, "Manage your servers with Discord. Only servers where you are an Administrator are shown."),
    err && h("div", { class: "note", style: "margin-bottom:16px" }, errors[err] || "Login failed."),
    h("a", { class: "btn red", href: "/dashboard/login" }, "Login with Discord"))));
}

/* ---------------- shell / routing ---------------- */
function nav(hash, label, ic, on) { return h("a", { href: hash, class: on ? "on" : "", onclick: closeNav }, icon(ic), label); }
const closeNav = () => document.body.classList.remove("nav-open");

const GUILD_PAGES = [
  ["server", "Server", "server", pageServer], ["moderation", "Moderation", "mod", pageModeration],
  ["automod", "Auto Moderation", "zap", pageAutomod], ["leveling", "Leveling", "trophy", pageLeveling],
  ["economy", "Economy", "coin", pageEconomy],
  ["reaction-roles", "Reaction Roles", "smile", pageReactionRoles],
  ["welcome", "Welcome & AutoRole", "megaphone", pageWelcome],
  ["verify", "Verification", "check", pageVerify],
  ["logging", "Logging", "list", pageLogging], ["backups", "Backups", "db", pageBackups],
  ["security", "Security", "lock", pageSecurity], ["access", "Access", "key", pageAccess],
  ["ai-chat", "AI Chat", "cpu", pageAIChat],
  ["honeypot", "Honeypot", "zap", pageHoneypot],
  ["quarantine-dashboard", "Quarantine & Appeals", "lock", pageQuarantineDashboard],
  ["audit-log", "Audit Log", "list", pageAuditLog],
];
/* 4-tier dashboard ranks (mirrors the server's RANK_ORDER / GUILD_OWNER_SECTIONS):
     staff        -> sees ONLY AI Chat.
     admin        -> everything except the guild-owner-exclusive sections below.
     guild_owner  -> admin's pages, PLUS the guild-owner-exclusive sections below, automatically
                     for their own server - no bot-owner whitelist needed.
     (bot owner has no per-guild "level" here - it uses the separate Owner Only section.)
   This filtering is a convenience only: every one of these sections is re-checked
   server-side (see guild_for()'s section / staff_read_only / guild_owner_only handling in
   dashboard/server.py), so hiding a nav item here never substitutes for that check. */
const RANK_LABELS = { staff: "Staff", admin: "Administrator", guild_owner: "Guild Owner" };
const STAFF_ALLOWED_SECTIONS = ["ai-chat"];
/* True only when this user has no server where they're admin/guild_owner - i.e. every server
   they can reach, they can reach purely as dashboard staff. Overview/Servers/Commands surface
   cross-server moderation activity and server picking that go beyond "AI Personality only",
   so a staff-only user never sees that general section - just their server's AI Chat. */
const isStaffOnly = () => S.guilds.length > 0 && S.guilds.every((g) => g.level === "staff");
const GUILD_OWNER_SECTIONS = ["access", "backups", "honeypot", "quarantine-dashboard"];
const guildPages = (gid) => {
  const g = S.guilds.find((x) => x.id === gid);
  const level = g && g.level;
  if (level === "staff") return GUILD_PAGES.filter((p) => STAFF_ALLOWED_SECTIONS.includes(p[0]));
  const unlocked = (g && g.whitelisted_sections) || [];
  return GUILD_PAGES.filter((p) => {
    if (!GUILD_OWNER_SECTIONS.includes(p[0])) return true;
    return level === "guild_owner" && unlocked.includes(p[0]);
  });
};

/* Owner Only section. Shown in the sidebar only when S.me.is_owner, but
   that is strictly a UI convenience - every /owner/* API call re-checks
   bot ownership server-side, so hiding the nav is not what enforces this. */
const OWNER_PAGES = [
  ["overview", "Overview", "crown", () => pageOwnerOverview()],
  ["servers", "Server Network", "server", () => pageOwnerServers()],
  ["verify-audit", "Verification Audit", "check", () => pageOwnerVerifyAudit()],
  ["ai-personality", "AI Personality", "smile", () => pageOwnerAIPersonality()],
  ["muchupdate", "MuchUpdate", "megaphone", () => pageOwnerMuchUpdate()],
  ["message", "Send Message", "zap", () => pageOwnerSendMessage()],
  ["datacentre", "Data Centre", "db", () => pageOwnerDataCentre()],
  ["commands", "Owner Commands", "lock", () => pageOwnerCommands()],
];

function shell(active, gid) {
  const guild = gid && S.guilds.find((g) => g.id === gid);
  const side = h("aside", { class: "side" },
    h("div", { class: "brand" }, h("div", { class: "logo" }, "V"), h("div", null, h("b", null, "VEXOR"), h("small", null, "Control Panel"))),
    guild && h("a", { class: "guild-pick", href: "#/servers", title: "Change server" }, avatar(guild.icon, guild.name, "sq"), h("span", null, guild.name), icon("grid")),
    h("nav", { class: "nav" },
      !isStaffOnly() && h("h6", null, "General"),
      !isStaffOnly() && nav("#/overview", "Overview", "home", active === "overview"),
      !isStaffOnly() && nav("#/servers", "Servers", "grid", active === "servers"),
      !isStaffOnly() && nav("#/commands", "Commands", "term", active === "commands"),
      S.me.is_owner && h("h6", null, "Owner Only"),
      S.me.is_owner && OWNER_PAGES.map(([key, label, ic]) => nav(`#/owner/${key}`, label, ic, active === "owner-" + key)),
      guild && h("h6", null, "Server settings"),
      guild && guildPages(gid).map(([key, label, ic]) => nav(`#/g/${gid}/${key}`, label, ic, active === key))),
    h("div", { class: "user" }, avatar(S.me.avatar, S.me.name), h("div", null, h("b", null, S.me.name), h("small", null, guild ? RANK_LABELS[guild.level] || "Administrator" : "Administrator")),
      h("button", { class: "btn ghost sm", title: "Log out", onclick: logout }, icon("out"))));
  const box = h("div");
  const main = h("main", { class: "main" },
    h("div", { class: "top" }, h("button", { onclick: () => document.body.classList.toggle("nav-open"), "aria-label": "Menu" }, icon("menu")), h("b", null, "VEXOR")),
    h("div", { class: "page" }, box));
  app.replaceChildren(h("div", { class: "shell" }, side, main));
  const navEl = side.querySelector(".nav"), cur = navEl.querySelector("a.on");
  if (S.navScroll) navEl.scrollTop = S.navScroll;
  navEl.addEventListener("scroll", () => { S.navScroll = navEl.scrollTop; }, { passive: true });
  if (cur) {
    const ind = h("span", { class: "nav-ind", "aria-hidden": "true" }), y = cur.offsetTop;
    ind.style.height = cur.offsetHeight + "px";
    ind.style.transform = `translateY(${S.indY != null ? S.indY : y}px)`;
    navEl.prepend(ind);
    if (S.indY != null && S.indY !== y && !REDUCED.matches) {
      ind.getBoundingClientRect(); // commit start position
      ind.classList.add("slide"); ind.style.transform = `translateY(${y}px)`;
    } else ind.style.transform = `translateY(${y}px)`;
    S.indY = y;
  }
  document.querySelectorAll(".nav svg,.user svg,.top svg,.guild-pick svg").forEach((s) => { s.style.width = "18px"; s.style.height = "18px"; });
  box.append(loading());
  return box;
}
async function logout() {
  try { await api("/logout", { method: "POST" }); } catch (e) { /* ignore */ }
  showLogin();
}

async function route() {
  if (!S.me) return;
  closeNav();
  const parts = location.hash.replace(/^#\/?/, "").split("/").filter(Boolean);
  const [a, b, c] = parts;
  // A staff-only user (staff in every server they can reach, admin/guild_owner in none) has
  // no General section and no server picker - the only place for them is their server's AI
  // Chat page. Send them there instead of Overview/Servers/Commands/any other guild section.
  if (isStaffOnly() && !(a === "g" && b && c === "ai-chat")) {
    const g = S.guilds.find((g) => g.bot_present);
    location.hash = g ? `#/g/${g.id}/ai-chat` : "#/servers";
    return;
  }
  try {
    if (a === "g" && b) {
      const guild = S.guilds.find((g) => g.id === b && g.bot_present);
      if (!guild) { location.hash = "#/servers"; return; }
      // Never resolve to a section this guild's level/whitelist doesn't actually allow -
      // a direct/typed URL to a hidden or locked section must land on one that's genuinely
      // reachable (server-side enforcement in guild_for() is still the real guard either way).
      const allowed = guildPages(b);
      const entry = allowed.find((p) => p[0] === c) || allowed[0];
      if (!entry) { location.hash = "#/servers"; return; }
      const box = shell(entry[0], b);
      const out = await entry[3](b);
      reveal(box, out);
    } else if (a === "servers") { const box = shell("servers"); reveal(box, await pageServers()); }
    else if (a === "commands") { const box = shell("commands"); reveal(box, await pageCommands()); }
    else if (a === "owner" && b === "g" && c) {
      // Bot-owner shortcut into one server's guild-owner-exclusive sections (Access, Backups,
      // Honeypot, Quarantine & Appeals), reached from the Server Network page - works for ANY
      // server the bot is in, even one the bot owner holds no admin/staff role in. This is a
      // UI convenience only: guild_for() on the backend is what actually grants this to the
      // real bot owner (bot.is_owner), the same as it does for that server's real Discord owner.
      if (!S.me.is_owner) { location.hash = "#/overview"; return; }
      const [, , gid, section] = parts;
      const entry = GUILD_PAGES.find((p) => p[0] === section && GUILD_OWNER_SECTIONS.includes(section));
      if (!entry) { location.hash = "#/owner/servers"; return; }
      const box = shell(entry[0], gid);
      const out = await entry[3](gid);
      reveal(box, out);
    }
    else if (a === "owner" && b) {
      if (!S.me.is_owner) { location.hash = "#/overview"; return; }
      const entry = OWNER_PAGES.find((p) => p[0] === b) || OWNER_PAGES[0];
      const box = shell("owner-" + entry[0]);
      const out = await entry[3]();
      reveal(box, out);
    }
    else { const box = shell("overview"); reveal(box, await pageOverview()); }
  } catch (e) {
    if (S.me) document.querySelector(".page").replaceChildren(h("div", { class: "note" }, e.message));
  }
}
window.addEventListener("hashchange", route);

/* ---------------- pages: overview / servers / server ---------------- */
async function pageOverview() {
  const d = await api("/overview");
  const b = d.bot;
  const first = S.guilds.find((g) => g.bot_present);
  return h("div", null,
    head(`Welcome back, ${S.me.name}`, "Live status of Vexor and the servers you manage.",
      h("span", { class: "pill " + (b.online ? "ok" : "bad") }, h("i", { class: "dot" }), b.online ? "Bot online" : "Bot offline", b.latency_ms != null && ` · ${b.latency_ms} ms`)),
    h("div", { class: "grid g4" },
      stat("Servers (bot)", num(b.guilds)), stat("Your servers", num(d.your_servers)),
      stat("Your members", num(d.your_members), "across servers you manage"),
      stat("Commands", num(b.slash_commands + b.prefix_commands), `${b.slash_commands} slash · ${b.prefix_commands} prefix`)),
    h("div", { class: "grid g2", style: "margin-top:16px" },
      h("div", { class: "card" }, h("h3", null, "Warnings issued"), h("p", { class: "sub" }, "Last 14 days across your servers"),
        lineChart(d.warnings_per_day.map((x) => ({ label: x.day.slice(5), value: x.count, tip: `${x.day}: ${x.count} warning(s)` })))),
      h("div", { class: "card" }, h("h3", null, "Recent activity"), h("p", { class: "sub" }, "Warnings and dashboard changes"),
        d.activity.length ? h("div", { class: "list" }, d.activity.map((a) => h("div", null,
          h("span", { class: "badge " + (a.type === "warning" ? "red" : "") }, a.type),
          h("div", null, h("div", null, a.text), h("small", { class: "muted" }, `${a.guild} · ${fmt(a.at)}`))))) : h("div", { class: "empty" }, "No activity yet."))),
    h("div", { class: "card", style: "margin-top:16px" }, h("h3", null, "Quick actions"), h("p", { class: "sub" }, "Command usage counts are not tracked by the bot, so only command totals are shown."),
      h("div", { class: "row" },
        h("a", { class: "btn red", href: "#/servers" }, "Manage a server"),
        first && h("a", { class: "btn", href: `#/g/${first.id}/leveling` }, "Leveling · " + first.name),
        first && h("a", { class: "btn", href: `#/g/${first.id}/backups` }, "Backups"),
        h("a", { class: "btn", href: "#/commands" }, "Browse commands"))));
}

async function pageServers() {
  let query = "";
  const page = h("div");
  const listBox = h("div");
  const searchIn = h("input", {
    type: "search", placeholder: "Search servers…", "aria-label": "Search servers",
    oninput: (e) => { query = e.target.value.trim().toLowerCase(); drawList(); }
  });

  function drawList() {
    const shown = S.guilds.filter((g) => g.name.toLowerCase().includes(query));
    listBox.replaceChildren(shown.length ? h("div", { class: "grid g3" }, shown.map((g) => h(g.bot_present ? "a" : "div", { class: "card hover", href: g.bot_present ? `#/g/${g.id}/server` : null },
      h("div", { class: "row" }, avatar(g.icon, g.name, "lg sq"), h("div", null, h("b", null, g.name),
        h("div", null, h("span", { class: "pill " + (g.bot_present ? "ok" : "") }, h("i", { class: "dot" }), g.bot_present ? "Vexor is here" : "Not added")))),
      !g.bot_present && h("div", { style: "margin-top:14px" }, h("a", { class: "btn red sm", href: g.invite, target: "_blank", rel: "noopener" }, "Invite Vexor"))))) :
      h("div", { class: "card empty" }, S.guilds.length ? "No servers match your search." : "No servers found where you are an Administrator."));
  }

  page.replaceChildren(head("Servers", "Servers where you have Administrator permission.", searchIn), listBox);
  drawList();
  return page;
}

async function pageServer(gid) {
  let g = await api(`/guilds/${gid}`);
  const page = h("div");

  function draw() {
    page.replaceChildren(head(g.name, "Server overview"),
      h("div", { class: "grid g4" }, stat("Members", num(g.members || 0)), stat("Text channels", num(g.text_channels)),
        stat("Voice channels", num(g.voice_channels)), stat("Roles", num(g.roles))),
      h("div", { class: "card", style: "margin-top:16px" }, h("div", { class: "row" }, avatar(g.icon, g.name, "lg sq"),
        h("div", null, h("b", null, g.name), h("div", { class: "muted" }, `Created ${fmt(g.created_at)} · Boost level ${g.boost_level}`),
          g.owner && h("div", { class: "muted" }, "Owner: ", g.owner.name)))),
      serverAvatarCard(gid, g, (updated) => { g = { ...g, ...updated }; draw(); }),
      serverBannerCard(gid, g, (updated) => { g = { ...g, ...updated }; draw(); }),
      h("div", { class: "grid g3", style: "margin-top:16px" }, guildPages(gid).filter((p) => p[0] !== "server").map(([k, label, ic]) =>
        h("a", { class: "card hover", href: `#/g/${gid}/${k}` }, h("div", { class: "row" }, icon(ic), h("b", null, label))))));
  }
  draw();
  return page;
}

/* ---------------- Server-specific bot avatar (section of the Server page) ----------------
   Discord lets a bot show a different avatar in one server only (its
   per-guild "server avatar"), without changing the avatar shown anywhere
   else. This never touches Vexor's normal/global avatar. */
function serverAvatarCard(gid, g, onChange) {
  let dataUrl = null;

  const previewImg = g.bot_avatar
    ? h("img", { class: "avatar lg sq", src: g.bot_avatar, alt: "" })
    : h("div", { class: "avatar lg sq" }, "S");

  const fileInput = h("input", { type: "file", accept: "image/png,image/jpeg,image/gif,image/webp" });
  const saveBtn = h("button", { class: "btn", disabled: true }, "Save for this server");

  fileInput.addEventListener("change", () => {
    const file = fileInput.files[0];
    dataUrl = null;
    saveBtn.disabled = true;
    if (!file) return;
    if (file.size > g.max_avatar_mb * 1024 * 1024) {
      toast(`Image must be smaller than ${g.max_avatar_mb} MB.`, true);
      fileInput.value = "";
      return;
    }
    const reader = new FileReader();
    reader.onload = () => { dataUrl = reader.result; previewImg.src = dataUrl; saveBtn.disabled = false; };
    reader.readAsDataURL(file);
  });

  saveBtn.addEventListener("click", async (e) => {
    if (!dataUrl) return;
    const r = await run(e.currentTarget, () => api(`/guilds/${gid}/server/avatar`, { method: "POST", body: { image: dataUrl } }), "Avatar updated for this server.");
    if (r) { dataUrl = null; fileInput.value = ""; onChange(r); }
  });

  const resetBtn = h("button", { class: "btn ghost", onclick: async (e) => {
    const yes = await confirmBox("Reset avatar?", "Vexor will go back to its normal avatar in this server only - other servers aren't affected.", "Reset");
    if (!yes) return;
    const r = await run(e.currentTarget, () => api(`/guilds/${gid}/server/avatar/reset`, { method: "POST" }), "Avatar reset for this server.");
    if (r) onChange(r);
  } }, "Reset to global avatar");

  return h("div", { class: "card", style: "margin-top:16px" },
    h("div", { class: "row sp" }, h("h3", null, "Vexor's avatar in this server"),
      h("span", { class: "badge" }, g.bot_avatar_is_server_specific ? "server-specific" : "using global avatar")),
    h("p", { class: "sub" }, "Upload a picture Vexor will use only in this server. Its avatar everywhere else stays the same."),
    h("div", { class: "row", style: "align-items:center;gap:16px;margin-top:10px;flex-wrap:nowrap" },
      previewImg,
      h("div", null, fileInput, h("small", { class: "muted", style: "display:block;margin-top:4px" }, `PNG, JPG, GIF or WEBP, up to ${g.max_avatar_mb} MB.`))),
    h("div", { class: "row", style: "margin-top:14px" }, saveBtn, g.bot_avatar_is_server_specific ? resetBtn : null));
}

/* ---------------- Server-specific bot banner (section of the Server page) ----------------
   Discord lets a bot show a different profile banner in one server only
   (its per-guild member banner), without changing the banner shown
   anywhere else. This never touches Vexor's normal/global banner. */
function serverBannerCard(gid, g, onChange) {
  let dataUrl = null;

  const previewImg = g.bot_banner
    ? h("img", { class: "avatar lg", style: "width:160px;height:56px;border-radius:12px;object-fit:cover", src: g.bot_banner, alt: "" })
    : h("div", { class: "avatar lg", style: "width:160px;height:56px;border-radius:12px" }, "No banner");

  const fileInput = h("input", { type: "file", accept: "image/png,image/jpeg,image/gif,image/webp" });
  const saveBtn = h("button", { class: "btn", disabled: true }, "Save for this server");

  fileInput.addEventListener("change", () => {
    const file = fileInput.files[0];
    dataUrl = null;
    saveBtn.disabled = true;
    if (!file) return;
    if (file.size > g.max_banner_mb * 1024 * 1024) {
      toast(`Image must be smaller than ${g.max_banner_mb} MB.`, true);
      fileInput.value = "";
      return;
    }
    const reader = new FileReader();
    reader.onload = () => { dataUrl = reader.result; previewImg.src = dataUrl; saveBtn.disabled = false; };
    reader.readAsDataURL(file);
  });

  saveBtn.addEventListener("click", async (e) => {
    if (!dataUrl) return;
    const r = await run(e.currentTarget, () => api(`/guilds/${gid}/server/banner`, { method: "POST", body: { image: dataUrl } }), "Banner updated for this server.");
    if (r) { dataUrl = null; fileInput.value = ""; onChange(r); }
  });

  const resetBtn = h("button", { class: "btn ghost", onclick: async (e) => {
    const yes = await confirmBox("Reset banner?", "Vexor will go back to having no server-specific banner here - other servers aren't affected.", "Reset");
    if (!yes) return;
    const r = await run(e.currentTarget, () => api(`/guilds/${gid}/server/banner/reset`, { method: "POST" }), "Banner reset for this server.");
    if (r) onChange(r);
  } }, "Remove banner");

  return h("div", { class: "card", style: "margin-top:16px" },
    h("div", { class: "row sp" }, h("h3", null, "Vexor's banner in this server"),
      h("span", { class: "badge" }, g.bot_banner_is_server_specific ? "server-specific" : "none set")),
    h("p", { class: "sub" }, "Upload a banner Vexor will use only in this server. Its profile everywhere else stays the same."),
    h("div", { class: "row", style: "align-items:center;gap:16px;margin-top:10px;flex-wrap:nowrap" },
      previewImg,
      h("div", null, fileInput, h("small", { class: "muted", style: "display:block;margin-top:4px" }, `PNG, JPG, GIF or WEBP, up to ${g.max_banner_mb} MB.`))),
    h("div", { class: "row", style: "margin-top:14px" }, saveBtn, g.bot_banner_is_server_specific ? resetBtn : null));
}

/* ---------------- owner: send message ---------------- */
async function pageOwnerSendMessage() {
  let d = await ownerApi("/message");
  const page = h("div");
  let selectedGuild = (d.channels_guild && d.channels_guild.id) || (d.guilds[0] && d.guilds[0].id) || null;

  async function reload(gid) {
    d = await ownerApi(`/message?guild=${encodeURIComponent(gid)}`);
    selectedGuild = gid;
    draw();
  }

  function draw() {
    const guildSel = h("select", { onchange: (e) => reload(e.target.value) },
      d.guilds.map((g) => h("option", { value: g.id, selected: g.id === selectedGuild }, g.name)));

    const ch = chSelect(d.channels, d.channels[0] && d.channels[0].id, () => {}, "Choose a channel...");
    const titleIn = h("input", { type: "text", maxlength: 256, placeholder: "Optional title" });
    const box = h("textarea", { rows: 6, maxlength: 4096, placeholder: "Type what you want Vexor to say..." });
    const counter = h("small", { class: "muted" }, "0 / 4096");
    box.addEventListener("input", () => { counter.textContent = `${box.value.length} / 4096`; });

    const preview = h("div", { class: "embed-preview" },
      h("div", { class: "ep-bar" }),
      h("div", { class: "ep-body" },
        h("div", { class: "ep-author" }, avatar(null, "Vexor", "xs"), h("span", null, "Vexor")),
        h("b", { class: "ep-title" }), h("div", { class: "ep-desc" }, "Your message preview shows up here..."),
        h("div", { class: "ep-foot" }, "Vexor • Today")));
    function syncPreview() {
      preview.querySelector(".ep-title").textContent = titleIn.value;
      preview.querySelector(".ep-title").style.display = titleIn.value ? "" : "none";
      preview.querySelector(".ep-desc").textContent = box.value || "Your message preview shows up here...";
    }
    titleIn.addEventListener("input", syncPreview);
    box.addEventListener("input", syncPreview);

    const sendBtn = h("button", { class: "btn red", onclick: async (e) => {
      const content = box.value.trim();
      if (!content) { toast("Write a message first.", true); return; }
      if (!ch.value) { toast("Choose a channel first.", true); return; }
      const r = await run(e.currentTarget, () => ownerApi("/message", {
        method: "POST", body: { guild: selectedGuild, channel_id: ch.value, content, title: titleIn.value.trim(), embed: true },
      }));
      if (r) { toast(`Sent to #${r.channel.name} in ${r.guild.name}.`); box.value = ""; titleIn.value = ""; counter.textContent = "0 / 4096"; syncPreview(); }
    } }, "Send");

    page.replaceChildren(
      head("Send Message", "Post an embedded message as Vexor to any channel, in any server the bot is in. Bot owner only."),
      h("div", { class: "grid g2" },
        h("div", { class: "card" },
          field("Server", guildSel),
          field("Channel", ch),
          field("Title", titleIn),
          field("Message", box),
          h("div", { class: "row sp" }, counter, sendBtn)),
        h("div", { class: "card" }, h("h3", null, "Preview"), preview)));
    syncPreview();
  }
  draw();
  return page;
}

/* ---------------- owner: AI personality, any server ----------------
   Bot owner only: pick ANY server the bot is in (no admin/membership
   requirement there - gated server-side by require_bot_owner/bot.is_owner)
   and change its AI personality, exactly like /g/{gid}/ai-chat's "AI
   Personality" card does for that server's own admins. Reuses
   aiPersonalitySection() so both pages stay in sync automatically. */
async function pageOwnerAIPersonality() {
  const list = await ownerApi("/servers-list");
  const page = h("div");
  if (!list.guilds.length) {
    page.replaceChildren(head("AI Personality", "Change any server's AI personality. Bot owner only."),
      h("div", { class: "card empty" }, "Vexor isn't in any servers yet."));
    return page;
  }
  let selectedGuild = list.guilds[0].id;
  let d = null;
  let chosen = null;

  async function load(gid) {
    selectedGuild = gid;
    d = await ownerApi(`/servers/${gid}/ai`);
    // Reseed per guild - Always-on channels are per-server, so switching
    // servers must not carry over the previous server's checked channels.
    chosen = new Set(d.selected_channels);
    draw();
  }
  const save = (body, ok) => ownerApi(`/servers/${selectedGuild}/ai`, { method: "POST", body })
    .then((r) => { d = r; chosen = new Set(d.selected_channels); draw(); toast(ok); });

  function draw() {
    const guildSel = h("select", { onchange: (e) => load(e.target.value) },
      list.guilds.map((g) => h("option", { value: g.id, selected: g.id === selectedGuild }, g.name)));

    page.replaceChildren(
      head("AI Personality", "Turn AI chat on or off, pick always-on channels, and override the personality for any server - without needing to be an admin there. Bot owner only.",
        h("span", { class: "pill" }, h("i", { class: "dot" }), "Verified via bot owner ID")),
      h("div", { class: "card" }, field("Server", guildSel)),
      !d.configured && h("div", { class: "note", style: "margin-top:16px" },
        "No Groq API key is set (GROQ_MODEL / API key env vars), so the AI can't reply in any server yet - this still saves these settings for when it's configured."),
      h("div", { class: "grid g2", style: "margin-top:16px" }, aiStatusSection(d, save)),
      aiPersonalitySection(d, save),
      aiChannelsSection(d, chosen, save));
  }

  await load(selectedGuild);
  return page;
}

/* ---------------- moderation ---------------- */
async function pageModeration(gid) {
  let d = await api(`/guilds/${gid}/moderation`);
  const page = h("div");
  async function reload() { d = await api(`/guilds/${gid}/moderation`); draw(); }
  function draw() {
    page.replaceChildren(head("Moderation", "Warnings, logs and moderation settings."),
      h("div", { class: "grid g4" }, stat("Total warnings", num(d.total_warnings)),
        d.top_warned.slice(0, 3).map((t) => h("div", { class: "card stat" }, h("small", null, "Most warned"), h("div", { style: "margin-top:8px" }, person(t.user)), h("small", null, `${t.count} warning(s)`)))),
      h("div", { class: "grid g2", style: "margin-top:16px" },
        h("div", { class: "card" }, h("h3", null, "Moderation log channel"), h("p", { class: "sub" }, "Where ban, kick, timeout, warn and purge actions are logged."),
          chSelect(d.channels, d.log_channel, async (v, el) => {
            el.disabled = true;
            const r = await run(null, () => api(`/guilds/${gid}/moderation`, { method: "POST", body: { log_channel: v } }), "Moderation log channel saved.");
            if (r === null) await reload(); else el.disabled = false;
          })),
        h("div", { class: "card" }, h("h3", null, "Moderation commands"), h("p", { class: "sub" }, "Run these inside Discord."),
          h("div", { class: "chips" }, d.commands.map((c) => h("span", { class: "chip", title: c.description }, c.name))))),
      h("div", { class: "card", style: "margin-top:16px" }, h("div", { class: "row sp" }, h("div", null, h("h3", null, "Warnings"), h("p", { class: "sub" }, "Latest 100. Removing a warning is permanent.")),
        (() => { const i = h("input", { type: "search", placeholder: "Filter by user ID", style: "max-width:220px" });
          i.addEventListener("keydown", async (e) => { if (e.key === "Enter") { d = await api(`/guilds/${gid}/moderation?user=${encodeURIComponent(i.value)}`); draw(); } });
          return i; })()),
        d.warnings.length ? h("div", { class: "tw" }, h("table", { class: "table" }, h("thead", null, h("tr", null, ["User", "Moderator", "Reason", "Date", ""].map((x) => h("th", null, x)))),
          h("tbody", null, d.warnings.map((w) => h("tr", null, h("td", null, person(w.user)), h("td", null, person(w.moderator)), h("td", null, w.reason), h("td", { class: "muted" }, fmt(w.at)),
            h("td", null, h("button", { class: "btn sm danger", onclick: async (e) => {
              if (!(await confirmBox("Remove warning?", `Remove warning #${w.id} for ${w.user.name}?`, "Remove"))) return;
              await run(e.target, () => api(`/guilds/${gid}/warnings/${w.id}`, { method: "DELETE" }), "Warning removed."); reload(); } }, "Remove"))))))) :
          h("div", { class: "empty" }, "No warnings.")),
      h("div", { class: "card", style: "margin-top:16px" }, h("h3", null, "Dashboard moderation audit"),
        h("p", { class: "sub" }, "Changes made through this dashboard. Bans, kicks and timeouts are recorded in your moderation log channel, not in a database."),
        d.audit.length ? h("div", { class: "list" }, d.audit.map((a) => h("div", null, h("b", null, a.user), h("div", null, `${a.action} · ${a.detail}`), h("small", { class: "muted right" }, fmt(a.at))))) : h("div", { class: "empty" }, "Nothing yet.")));
  }
  draw();
  return page;
}

/* ---------------- auto moderation + security (same real settings) ---------------- */
const LIMIT_LABELS = {
  spam_limit: ["Message spam limit", "Messages allowed inside the spam window before a violation."],
  spam_window: ["Spam window (seconds)", "Time window used to count messages."],
  mention_limit: ["Mention limit", "Mentions in one message that count as mention spam."],
  security_timeout: ["Auto-timeout (minutes)", "Applied after repeated violations within 5 minutes."],
};
async function pageAutomod(gid) {
  let d = await api(`/guilds/${gid}/protection`);
  const page = h("div");
  const save = (body, ok) => api(`/guilds/${gid}/protection`, { method: "POST", body }).then((r) => { d = r; draw(); toast(ok); });
  function draw() {
    const inputs = {};
    page.replaceChildren(head("Auto Moderation", "Spam and mention-spam detection. These are the automatic filters Vexor has."),
      h("div", { class: "grid g2" },
        h("div", { class: "card" }, h("h3", null, "Detection"),
          opt("Enable protection", d.exempt, toggle(d.enabled, (v, el) => run(el, () => save({ enabled: v }, v ? "Protection enabled." : "Protection disabled.")))),
          Object.entries(d.limits).map(([k, l]) => { inputs[k] = numInput(l.value, l.min, l.max); return field(LIMIT_LABELS[k][0], inputs[k], `${LIMIT_LABELS[k][1]} (${l.min}–${l.max})`); }),
          h("button", { class: "btn red", onclick: (e) => run(e.target, () => save(Object.fromEntries(Object.entries(inputs).map(([k, i]) => [k, Number(i.value)])), "Detection settings saved.")) }, "Save settings")),
        h("div", { class: "card" }, h("h3", null, "Notifications"), h("p", { class: "sub" }, "Violations and automatic timeouts are posted to this channel."),
          chSelect(d.channels, d.log_channel, (v, el) => run(el, () => save({ log_channel: v }, "Notification channel saved."))),
          h("div", { class: "note info", style: "margin-top:16px" }, "Excluded channels and custom word filters are not supported by Vexor, so they are not shown here."))));
  }
  draw();
  return page;
}
async function pageSecurity(gid) {
  let d = await api(`/guilds/${gid}/protection`);
  const q = d.quarantine;
  const page = h("div");
  function draw() {
    page.replaceChildren(head("Security", "Security features that exist in Vexor."),
      h("div", { class: "grid g2" },
        h("div", { class: "card" }, h("div", { class: "row sp" }, h("h3", null, "Anti-spam & mention protection"), h("span", { class: "pill " + (d.enabled ? "ok" : "bad") }, h("i", { class: "dot" }), d.enabled ? "Active" : "Off")),
          h("div", { class: "list", style: "margin-top:8px" }, Object.entries(d.limits).map(([k, l]) => h("div", null, h("span", null, LIMIT_LABELS[k][0]), h("b", { class: "right" }, l.value)))),
          h("a", { class: "btn", style: "margin-top:14px", href: `#/g/${gid}/automod` }, "Configure in Auto Moderation")),
        h("div", { class: "card" }, h("h3", null, "Security log channel"), h("p", { class: "sub" }, "Where security violations are reported."),
          chSelect(d.channels, d.log_channel, async (v, el) => { await run(el, async () => { d = await api(`/guilds/${gid}/protection`, { method: "POST", body: { log_channel: v } }); draw(); }, "Security log channel saved."); }))),
      h("div", { class: "card", style: "margin-top:16px" }, h("div", { class: "row sp" }, h("h3", null, "Honeypot quarantine"),
        h("span", { class: "pill " + (q.configured ? "ok" : "") }, h("i", { class: "dot" }), q.configured ? "Set up" : "Not set up")),
        q.available ? h("div", null, h("p", { class: "sub" }, q.configured ? `${q.quarantined_members} member(s) currently quarantined.` : "Quarantine is not set up in this server."),
          h("div", { class: "note info" }, "Quarantine creates roles and channels, so it is set up and managed in Discord with ", h("code", null, "/quarantine setup"), ".")) :
          h("div", { class: "empty" }, "The quarantine extension is not loaded.")));
  }
  draw();
  return page;
}

/* ---------------- honeypot ---------------- */
async function pageHoneypot(gid) {
  let d = await api(`/guilds/${gid}/honeypot`);
  const page = h("div");
  const save = (body, ok) => run(null, () => api(`/guilds/${gid}/honeypot`, { method: "POST", body }), ok).then((r) => { if (r) { d = r; draw(); } });

  function draw() {
    page.replaceChildren(
      head("Honeypot", "Detects members who interact with a restricted trap channel, deletes the message, and quarantines them."),
      h("div", { class: "grid g2" },
        h("div", { class: "card" }, h("div", { class: "row sp" }, h("h3", null, "Honeypot"),
          h("span", { class: "pill " + (d.enabled ? "ok" : "bad") }, h("i", { class: "dot" }), d.enabled ? "Active" : "Off")),
          h("p", { class: "sub" }, d.honeypot_channel
            ? "A trap channel exists and is being monitored."
            : "Enabling will automatically create a restricted trap channel and post a notice inside it."),
          opt("Enable honeypot", "Creates the trap channel on first enable.",
            toggle(d.enabled, (v, el) => run(el, () => save({ enabled: v }, v ? "Honeypot enabled." : "Honeypot disabled.")))),
          h("div", { class: "grid g4", style: "margin-top:12px" },
            stat("Total detections", num(d.total_detections)))),
        h("div", { class: "card" }, h("h3", null, "Security log channel"),
          h("p", { class: "sub" }, "Where honeypot detections are reported as an embed."),
          chSelect(d.channels, d.log_channel, (v, el) => run(el, () => save({ log_channel: v }, "Security log channel saved."))))),
      h("div", { class: "card", style: "margin-top:16px" }, h("h3", null, "Detection history"),
        h("p", { class: "sub" }, "Username, user ID, interaction type and timestamp for every monitored interaction."),
        d.history.length ? h("div", { class: "tw" }, h("table", { class: "table" },
          h("thead", null, h("tr", null, ["User", "Interaction", "Date"].map((x) => h("th", null, x)))),
          h("tbody", null, d.history.map((x) => h("tr", null,
            h("td", null, person(x.user)), h("td", null, x.interaction_type), h("td", { class: "muted" }, fmt(x.at))))))) :
          h("div", { class: "empty" }, "No detections yet.")));
  }
  draw();
  return page;
}

/* ---------------- quarantine & appeals ---------------- */
async function pageQuarantineDashboard(gid) {
  let d = await api(`/guilds/${gid}/quarantine-dashboard`);
  let tab = "members";
  const page = h("div");
  const Q = (p) => `/guilds/${gid}/quarantine-dashboard/${p}`;
  const TABS = [["members", "Active & Manual"], ["pending", "Pending Appeals"], ["decided", "Decided Appeals"], ["setup", "Setup"]];

  function setupPanel() {
    const chSel = chSelect(d.channels, d.review_channel, () => {}, "Choose a channel");
    return h("div", { class: "card" }, h("h3", null, "Setup"),
      h("p", { class: "sub" }, "Automatically creates the quarantined role, quarantine channel and appeal channel. "
        + "You must choose an existing channel for staff to review appeals in - it will not be created automatically."),
      d.configured ? h("div", { class: "note info", style: "margin-bottom:12px" }, "Quarantine is already set up. Re-running setup is safe and will not duplicate channels or roles.") : null,
      field("Appeal review channel", chSel, "Where staff see and decide on appeals."),
      h("button", { class: "btn red", style: "margin-top:10px", onclick: async (e) => {
        if (!chSel.value) return toast("Choose a review channel.", true);
        const r = await run(e.target, () => api(Q("setup"), { method: "POST", body: { review_channel: chSel.value } }), "Quarantine setup complete.");
        if (r) { d = r; draw(); }
      } }, "Run setup"));
  }

  function membersPanel() {
    const out = h("div", { style: "margin-top:12px" });
    let timer;
    const search = h("input", { type: "search", placeholder: "Member name or user ID…", oninput: (e) => {
      clearTimeout(timer);
      timer = setTimeout(async () => {
        const q = e.target.value.trim(); if (!q) { out.replaceChildren(); return; }
        try {
          const r = await api(Q("members") + "?q=" + encodeURIComponent(q));
          out.replaceChildren(...(r.members.length ? r.members.map(memberCard) : [h("div", { class: "empty" }, "No members found.")]));
        } catch (err) { toast(err.message, true); }
      }, 350);
    } });

    function memberCard(m) {
      const reason = h("input", { type: "text", placeholder: "Reason", maxlength: 500 });
      const card = h("div", { class: "card", style: "margin-bottom:10px" },
        h("div", { class: "row sp" }, person(m.user), h("span", { class: "pill " + (m.quarantined ? "bad" : "ok") }, m.quarantined ? "Quarantined" : "Not quarantined")),
        m.quarantined ? h("small", { class: "muted" }, `Reason: ${m.reason || "Not recorded"}`) : null,
        h("div", { class: "row", style: "margin-top:10px;flex-wrap:wrap" },
          m.quarantined
            ? h("button", { class: "btn sm", onclick: async (e) => {
                const r = await run(e.target, () => api(Q("remove"), { method: "POST", body: { member: m.user.id } }));
                if (r) { toast(r.message); d = r; draw(); }
              } }, "Remove from quarantine")
            : h("div", { class: "row" }, reason, h("button", { class: "btn sm danger", onclick: async (e) => {
                const r = await run(e.target, () => api(Q("add"), { method: "POST", body: { member: m.user.id, reason: reason.value || undefined } }));
                if (r) { toast(r.message); d = r; draw(); }
              } }, "Quarantine"))));
      return card;
    }

    return h("div", null,
      h("div", { class: "card" }, h("h3", null, "Active quarantined members"),
        d.active_members.length ? h("div", { class: "list" }, d.active_members.map((m) => h("div", null,
          person(m.user), h("span", { class: "right muted" }, `${m.reason} · by ${m.moderator} · ${fmt(m.quarantined_at)}`)))) :
          h("div", { class: "empty" }, "No members are currently quarantined.")),
      h("div", { class: "card", style: "margin-top:16px" }, h("h3", null, "Manual quarantine / unquarantine"),
        h("p", { class: "sub" }, "Search for a member to quarantine or release them. Quarantine is never applied automatically."),
        search, out));
  }

  function appealCard(a, showDecision) {
    return h("div", { class: "card", style: "margin-bottom:10px" },
      h("div", { class: "row sp" }, person(a.user), h("span", { class: "muted" }, fmt(a.created_at))),
      h("p", { style: "margin:8px 0" }, a.explanation),
      h("small", { class: "muted" }, `Quarantine reason: ${a.quarantine_reason || "Not recorded"}`),
      showDecision && a.decided_by ? h("div", { class: "note info", style: "margin-top:8px" }, `Decided by ${a.decided_by} · ${fmt(a.decided_at)}`) : null,
      !showDecision ? h("div", { class: "note info", style: "margin-top:8px" }, "Accept or decline this appeal from the review channel in Discord.") : null);
  }

  function pendingPanel() {
    return h("div", { class: "card" }, h("h3", null, "Pending appeals"),
      h("p", { class: "sub" }, "Decide these using the Accept / Decline buttons on the appeal message in your review channel."),
      d.pending_appeals.length ? d.pending_appeals.map((a) => appealCard(a, false)) : h("div", { class: "empty" }, "No pending appeals."));
  }

  function decidedPanel() {
    return h("div", null,
      h("div", { class: "card" }, h("h3", null, "✅ Accepted appeals"),
        d.accepted_appeals.length ? d.accepted_appeals.map((a) => appealCard(a, true)) : h("div", { class: "empty" }, "None yet.")),
      h("div", { class: "card", style: "margin-top:16px" }, h("h3", null, "❌ Declined appeals"),
        d.declined_appeals.length ? d.declined_appeals.map((a) => appealCard(a, true)) : h("div", { class: "empty" }, "None yet.")));
  }

  function draw() {
    const map = { members: membersPanel, pending: pendingPanel, decided: decidedPanel, setup: setupPanel };
    page.replaceChildren(head("Quarantine & Appeals", "Manually quarantine members, review their appeal history, and run setup."),
      h("div", { class: "tabs" }, TABS.map(([k, label]) => h("button", { class: tab === k ? "on" : "", onclick: () => { tab = k; draw(); } }, label))),
      map[tab]());
  }
  draw();
  return page;
}

/* ---------------- audit log ---------------- */
async function pageAuditLog(gid) {
  let category = "";
  let query = "";
  let searchTimer = null;

  const page = h("div");
  const listBox = h("div");

  const catSel = h("select", {
    "aria-label": "Category",
    onchange: (e) => { category = e.target.value; reload(); },
  }, h("option", { value: "" }, "All categories"));

  const searchIn = h("input", {
    type: "search",
    placeholder: "Search user, action or details…",
    oninput: (e) => {
      clearTimeout(searchTimer);
      searchTimer = setTimeout(() => { query = e.target.value.trim(); reload(); }, 300);
    },
  });

  function draw(d) {
    catSel.replaceChildren(
      h("option", { value: "" }, "All categories"),
      ...d.categories.map((c) => h("option", { value: c }, c)));
    catSel.value = category;

    listBox.replaceChildren(d.entries.length
      ? h("div", { class: "tw" }, h("table", { class: "table" },
          h("thead", null, h("tr", null, ["When", "User", "Action", "Details"].map((x) => h("th", null, x)))),
          h("tbody", null, d.entries.map((en) => h("tr", null,
            h("td", { class: "muted" }, fmt(en.at)),
            h("td", null, en.user),
            h("td", null, h("span", { class: "badge" }, en.action)),
            h("td", null, en.detail || "—"))))))
      : h("div", { class: "empty" }, "No matching audit entries."));
  }

  async function reload() {
    const params = new URLSearchParams({ limit: "100" });
    if (category) params.set("category", category);
    if (query) params.set("q", query);
    const d = await api(`/guilds/${gid}/audit-log?` + params.toString());
    draw(d);
  }

  page.append(
    head("Audit Log", "Every change made from this dashboard for this server - every module, not just one - who did what and when."),
    h("div", { class: "row", style: "gap:8px;margin-bottom:12px;flex-wrap:wrap" }, searchIn, catSel),
    listBox);

  await reload();
  return page;
}

/* ---------------- logging ---------------- */
async function pageLogging(gid) {
  let d = await api(`/guilds/${gid}/logging`);
  const page = h("div");
  function draw() {
    page.replaceChildren(head("Logging", "Choose a channel for each event category. Pick “Disabled” to stop logging it."),
      h("div", { class: "card" }, d.categories.map((c) => h("div", { class: "opt" },
        h("div", null, h("b", null, c.key.charAt(0).toUpperCase() + c.key.slice(1)), h("small", null, c.description), c.missing && h("small", { style: "color:var(--warn)" }, "The saved channel no longer exists.")),
        h("div", { style: "min-width:210px" }, chSelect(d.channels, c.channel, async (v, el) => {
          const r = await run(el, () => api(`/guilds/${gid}/logging`, { method: "POST", body: { key: c.key, channel: v } }), `${c.key} logging updated.`);
          if (r) d = r; draw();
        }))))),
      h("div", { class: "note info", style: "margin-top:16px" }, "Pick any text channel for each category below; the bot will post that event type there, so existing log channels keep working."));
  }
  draw();
  return page;
}

/* ---------------- access (staff roles) ---------------- */
async function pageAccess(gid) {
  let d = await api(`/guilds/${gid}/access`);
  const page = h("div");
  const chosen = new Set(d.staff_roles);
  function draw() {
    const save = (body, ok) => run(null, async () => { d = await api(`/guilds/${gid}/access`, { method: "POST", body }); }, ok);
    const grid = h("div", { class: "chgrid" }, d.roles.map((r) => h("label", null,
      h("input", { type: "checkbox", checked: chosen.has(r.id), onchange: (e) => { e.target.checked ? chosen.add(r.id) : chosen.delete(r.id); } }),
      h("span", { style: r.color ? `color:${r.color}` : "" }, r.name))));
    page.replaceChildren(head("Access", "Choose who besides administrators can use this server’s dashboard."),
      h("div", { class: "card" },
        opt("Allow members with Manage Server", "Anyone with the Manage Server permission gets staff access.",
          toggle(d.manage_guild, async (v, el) => { const r = await save({ manage_guild: v }, v ? "Manage Server access enabled." : "Manage Server access disabled."); if (r === null) el.checked = !v; chosen.clear(); d.staff_roles.forEach((x) => chosen.add(x)); draw(); }))),
      h("div", { class: "card", style: "margin-top:16px" }, h("h3", null, "Staff roles"),
        h("p", { class: "sub" }, "Members with any selected role can log in and manage this server."),
        d.roles.length ? grid : h("div", { class: "empty" }, "This server has no assignable roles."),
        h("div", { class: "row", style: "margin-top:14px" },
          h("button", { class: "btn red", onclick: async (e) => { await run(e.currentTarget, () => save({ roles: [...chosen] }, "Staff roles saved.")); chosen.clear(); d.staff_roles.forEach((x) => chosen.add(x)); draw(); } }, "Save staff roles"))),
      h("div", { class: "note info", style: "margin-top:16px" }, d.note));
  }
  draw();
  return page;
}

/* ---------------- AI chat (per-server) ----------------
   Everything that used to be the /ai settings, /ai channels, /ai reset
   and /ai resetmember slash commands now lives only here - there is no
   Discord command for any of it anymore. Which model the chatbot runs
   on is a separate, bot-owner-only concern (set via the GROQ_MODEL
   environment variable); this page is server-admin level, same as
   every other guild page. */
async function pageAIChat(gid) {
  let [d, rel, mem] = await Promise.all([api(`/guilds/${gid}/ai`), api(`/guilds/${gid}/ai/relationships`), api(`/guilds/${gid}/ai/memories`)]);
  const page = h("div");
  // Staff can view this page but every /ai* write route 403s for them server-side - this
  // banner just makes that clear up front instead of the person finding out via a toast.
  const g = S.guilds.find((x) => x.id === gid);
  const readOnly = g && g.level === "staff";
  const save = (body, ok) => api(`/guilds/${gid}/ai`, { method: "POST", body }).then((r) => { d = r; draw(); toast(ok); });
  const refreshRel = async () => { rel = await api(`/guilds/${gid}/ai/relationships`); draw(); };
  const refreshMem = async () => { mem = await api(`/guilds/${gid}/ai/memories`); draw(); };
  const chosen = new Set(d.selected_channels);

  function draw() {
    const memoryInput = numInput(d.memory_turns, d.min_memory_turns, d.max_memory_turns);
    const memberInput = h("input", { type: "text", placeholder: "Member ID" });

    page.replaceChildren(
      head("AI Chat", "Conversational AI chatbot settings for this server. Which model it runs on is managed bot-wide by the owner, not here.",
        h("span", { class: "pill " + (d.enabled ? "ok" : "") }, h("i", { class: "dot" }), d.enabled ? "Enabled" : "Disabled")),
      !d.configured && h("div", { class: "note", style: "margin-bottom:16px" },
        "The bot owner hasn't set up a Groq API key yet, so the AI can't reply even if enabled here."),
      readOnly && h("div", { class: "note", style: "margin-bottom:16px" },
        "You have staff access: you can view AI Personality settings here, but only an administrator or the server owner can change them."),
      h("div", { class: "grid g2" },
        aiStatusSection(d, save),
        h("div", { class: "card" }, h("h3", null, "Memory"), h("p", { class: "sub" }, "How many back-and-forth exchanges to remember per user."),
          field(`Exchanges remembered (${d.min_memory_turns}-${d.max_memory_turns})`, memoryInput),
          h("button", { class: "btn", style: "margin-top:4px", onclick: (e) => run(e.currentTarget, () => save({ memory_turns: Number(memoryInput.value) }, "Memory length saved.")) }, "Save"))),
      aiPersonalitySection(d, save),
      userPersonasSection(gid, rel, refreshRel),
      longTermMemorySection(gid, mem, refreshMem),
      nameTriggerCard(d, save),
      aiChannelsSection(d, chosen, save),
      h("div", { class: "card", style: "margin-top:16px" },
        h("h3", null, "Clear a member's memory"), h("p", { class: "sub" }, "Wipes one member's AI conversation history in this server."),
        field("Member ID", memberInput),
        h("button", { class: "btn ghost", style: "margin-top:4px", onclick: async (e) => {
          const id = memberInput.value.trim();
          if (!id) return toast("Enter a member ID first.", true);
          const r = await run(e.currentTarget, () => api(`/guilds/${gid}/ai/reset-member`, { method: "POST", body: { member_id: id } }));
          if (r) { toast(`Cleared ${r.removed} message(s).`); memberInput.value = ""; }
        } }, "Clear memory")));
  }
  draw();
  return page;
}

/* ---------------- AI Status (section of the AI Chat page) ----------------
   The on/off switch plus which model is running. Pulled out of pageAIChat
   so the Owner Only "AI Personality" page can reuse it to flip AI chat on
   or off in any server, exactly like a server's own admin would here. */
function aiStatusSection(d, save) {
  return h("div", { class: "card" }, h("h3", null, "Status"),
    opt("Enable AI chat in this server", "Replies when mentioned, replied to, or in an always-on channel below.",
      toggle(d.enabled, (v, el) => run(el, () => save({ enabled: v }, v ? "AI chat enabled." : "AI chat disabled.")))),
    opt("Allow occasional mild swearing", d.allow_swearing_note,
      toggle(d.allow_swearing, (v, el) => run(el, () => save({ allow_swearing: v }, v ? "Swearing allowed (sparingly)." : "Keeping language clean.")))),
    h("div", { class: "note", style: "margin-top:12px" }, d.model
      ? `Current model: ${d.model}`
      : "No model configured yet - ask the bot owner to set GROQ_MODEL."),
    h("small", { class: "muted" }, d.model_note));
}

/* ---------------- Always-on channels (section of the AI Chat page) ----------------
   Channels picked here get replies with NO @mention, reply, or "Vexor"/
   custom trigger needed - the bot answers everything said there. Pulled
   out of pageAIChat so the Owner Only "AI Personality" page can set this
   for any server too. `chosen` is the caller's live Set of channel ids
   (seeded from d.selected_channels) so toggling a checkbox here is
   reflected immediately if the same page also shows it elsewhere. */
function aiChannelsSection(d, chosen, save) {
  const chgrid = h("div", { class: "chgrid" }, d.channels.map((c) => h("label", null,
    h("input", { type: "checkbox", checked: chosen.has(c.id), onchange: (e) => { e.target.checked ? chosen.add(c.id) : chosen.delete(c.id); } }),
    h("span", null, "#" + c.name))));

  return h("div", { class: "card", style: "margin-top:16px" },
    h("h3", null, "Always-on channels"), h("p", { class: "sub" }, d.mention_note),
    d.channels.length ? chgrid : h("div", { class: "empty" }, "This server has no text channels Vexor can see."),
    h("button", { class: "btn", style: "margin-top:14px", onclick: (e) => run(e.currentTarget, () => save({ channels: [...chosen] }, "Always-on channels saved.")) }, "Save channels"));
}

/* ---------------- Custom name trigger (section of the AI Chat page) ----------------
   Dashboard-only: an admin can set any word here and saying it also wakes
   the AI up, no ping needed - on top of @mentions and the built-in "Vexor"
   trigger, which always work regardless of this field. Has nothing to do
   with the bot's actual Discord nickname. Saved via the same /ai endpoint
   as the rest of this page. */
function nameTriggerCard(d, save) {
  const input = h("input", { type: "text", maxlength: d.max_name_trigger_length, placeholder: "e.g. Buddy", value: d.name_trigger });

  return h("div", { class: "card", style: "margin-top:16px" },
    h("div", { class: "row sp" }, h("h3", null, "Custom name trigger"),
      h("span", { class: "badge" }, d.name_trigger ? "set" : "off")),
    h("p", { class: "sub" }, d.name_trigger_note),
    field(`Trigger word (${d.max_name_trigger_length} characters max)`, input),
    h("div", { class: "row", style: "margin-top:14px" },
      h("button", { class: "btn", onclick: (e) => run(e.currentTarget, () => save({ name_trigger: input.value.trim() }, "Name trigger saved.")) }, "Save"),
      d.name_trigger && h("button", { class: "btn ghost", onclick: (e) => { input.value = ""; run(e.currentTarget, () => save({ name_trigger: "" }, "Name trigger cleared.")); } }, "Clear")));
}

/* ---------------- AI Personality (section of the AI Chat page) ----------------
   Lets a server admin pick a built-in personality preset, or "Custom" with
   its own instructions + formality/humor/response-length/style controls.
   Entirely separate from which model/provider is used (that's the Status
   card above, owner-managed). Everything here is saved per server via the
   same /guilds/:id/ai endpoint as the rest of the AI Chat page. */
function aiPersonalitySection(d, save) {
  const p = d.personality;
  const preset = p.active_preset;
  const isCustom = preset === "custom";

  const presetSelect = h("select", {}, p.presets.map((x) => h("option", { value: x.id }, x.label)));
  presetSelect.value = preset;

  const instructionsBox = h("textarea", {
    rows: 6, maxlength: p.max_custom_instructions_length,
    placeholder: "e.g. You're Vexor, the server's grumpy but helpful gatekeeper. Stay in character...",
  }, p.custom_instructions);

  const formalitySelect = h("select", {}, p.formality_options.map((x) => h("option", { value: x.id }, x.label)));
  formalitySelect.value = p.formality;
  const humorSelect = h("select", {}, p.humor_options.map((x) => h("option", { value: x.id }, x.label)));
  humorSelect.value = p.humor;
  const lengthSelect = h("select", {}, p.response_length_options.map((x) => h("option", { value: x.id }, x.label)));
  lengthSelect.value = p.response_length;
  const styleSelect = h("select", {}, p.communication_style_options.map((x) => h("option", { value: x.id }, x.label)));
  styleSelect.value = p.communication_style;

  const activeLabel = (p.presets.find((x) => x.id === preset) || {}).label || preset;

  const customFields = isCustom ? h("div", { class: "grid g2", style: "margin-top:14px" },
    field("Formality", formalitySelect), field("Humor", humorSelect),
    field("Response length", lengthSelect), field("Communication style", styleSelect)) : null;

  const customInstructionsField = isCustom ? h("div", { style: "margin-top:14px" },
    field("Custom AI instructions", instructionsBox, `${p.max_custom_instructions_length} characters max.`)) : null;

  return h("div", { class: "card", style: "margin-top:16px" },
    h("div", { class: "row sp" }, h("h3", null, "AI Personality"),
      h("span", { class: "badge" }, p.is_default ? "default" : "customized")),
    h("p", { class: "sub" }, `This controls how the AI talks and behaves in this server. Currently active: ${activeLabel}.`),
    field("Personality preset", presetSelect),
    customInstructionsField, customFields,
    h("div", { class: "row", style: "margin-top:14px" },
      h("button", { class: "btn", onclick: (e) => run(e.currentTarget, () => save({
        preset: presetSelect.value,
        custom_instructions: instructionsBox.value,
        formality: formalitySelect.value,
        humor: humorSelect.value,
        response_length: lengthSelect.value,
        communication_style: styleSelect.value,
      }, "Personality saved.")) }, "Save changes"),
      h("button", { class: "btn ghost", onclick: async (e) => {
        const yes = await confirmBox("Reset personality", "Reset the AI's personality back to Vexor's default (Friendly)?", "Reset");
        if (!yes) return;
        await run(e.currentTarget, () => save({ reset_personality: true }, "Personality reset to default."));
      } }, "Reset to default")),
    !isCustom && h("small", { class: "muted", style: "display:block;margin-top:10px" },
      "Pick \"Custom\" to write your own instructions and control formality, humor, response length and communication style."));
}

/* ---------------- User Personas (section of the AI Chat page) ----------------
   Per-member "relationship" notes an administrator can give the AI about one
   specific human member (e.g. "a long-time helper who likes concise, dry
   answers"). Entirely separate from the server-wide AI Personality above -
   saved per member via /guilds/:id/ai/relationships. */
function userPersonasSection(gid, rel, refresh) {
  const maxLen = rel.max_length;
  let picked = null; // { id, name, avatar } of the member currently chosen in the form
  let editingId = null; // set when the form is pre-filled from an existing card's Edit button

  const memberQuery = h("input", { type: "text", placeholder: "Search for a member…", autocomplete: "off" });
  const memberResults = h("div", { class: "list", style: "margin-top:6px" });
  const pickedBox = h("div", { class: "row", style: "margin-top:8px;display:none" });
  const textBox = h("textarea", {
    rows: 4, maxlength: maxLen,
    placeholder: "Example: A long-time community helper who enjoys concise answers and dry humor.",
  });
  const counter = h("small", { class: "muted" }, `0 / ${maxLen}`);
  const enabledToggle = toggle(true, () => {});
  const addBtn = h("button", { class: "btn", disabled: true }, "+ Add relationship");

  function selectMember(m) {
    picked = m;
    memberQuery.value = "";
    memberResults.replaceChildren();
    pickedBox.style.display = "flex";
    pickedBox.replaceChildren(person(m), h("button", {
      class: "btn sm ghost", type: "button", onclick: () => { picked = null; pickedBox.style.display = "none"; pickedBox.replaceChildren(); addBtn.disabled = true; },
    }, "Change"));
    addBtn.disabled = false;
  }

  let searchTimer;
  memberQuery.addEventListener("input", () => {
    clearTimeout(searchTimer);
    const q = memberQuery.value.trim();
    if (!q) { memberResults.replaceChildren(); return; }
    searchTimer = setTimeout(async () => {
      try {
        const r = await api(`/guilds/${gid}/ai/relationships/search?q=${encodeURIComponent(q)}`);
        memberResults.replaceChildren(...(r.members.length
          ? r.members.map((m) => h("div", { class: "row sp", style: "padding:8px 10px;cursor:pointer;border-radius:8px" },
              person(m), h("button", { class: "btn sm", type: "button", onclick: () => selectMember(m) }, "Choose")))
          : [h("div", { class: "empty" }, "No human members found.")]));
      } catch (e) { toast(e.message, true); }
    }, 300);
  });

  textBox.addEventListener("input", () => { counter.textContent = `${textBox.value.length} / ${maxLen}`; });

  function resetForm() {
    picked = null; editingId = null;
    memberQuery.value = ""; memberQuery.disabled = false;
    memberResults.replaceChildren();
    pickedBox.style.display = "none"; pickedBox.replaceChildren();
    textBox.value = ""; counter.textContent = `0 / ${maxLen}`;
    enabledToggle.querySelector("input").checked = true;
    addBtn.disabled = true; addBtn.textContent = "+ Add relationship";
  }

  function startEdit(row) {
    picked = row.user; editingId = row.user.id;
    memberQuery.disabled = true;
    pickedBox.style.display = "flex";
    pickedBox.replaceChildren(person(row.user), h("button", {
      class: "btn sm ghost", type: "button", onclick: resetForm,
    }, "Cancel edit"));
    textBox.value = row.relationship;
    counter.textContent = `${row.relationship.length} / ${maxLen}`;
    enabledToggle.querySelector("input").checked = row.enabled;
    addBtn.disabled = false; addBtn.textContent = "Save changes";
    textBox.scrollIntoView({ behavior: "smooth", block: "center" });
  }

  addBtn.addEventListener("click", async () => {
    if (!picked) return;
    await run(addBtn, () => api(`/guilds/${gid}/ai/relationships`, {
      method: "POST",
      body: { member_id: picked.id, relationship: textBox.value, enabled: enabledToggle.querySelector("input").checked },
    }), editingId ? "Relationship updated." : "Relationship added.");
    resetForm();
    await refresh();
  });

  const rows = rel.relationships;
  const cards = rows.length ? rows.map((row) => h("div", { class: "card", style: "margin-bottom:10px" },
    h("div", { class: "row sp" },
      person(row.user),
      h("span", { class: "badge" + (row.enabled ? "" : " red") }, row.enabled ? "Active" : "Inactive")),
    h("p", { class: "sub", style: "margin-top:8px;white-space:pre-wrap" }, row.relationship),
    h("div", { class: "row", style: "margin-top:10px" },
      h("button", { class: "btn sm ghost", onclick: () => startEdit(row) }, "Edit"),
      h("button", {
        class: "btn sm danger", onclick: async (e) => {
          const yes = await confirmBox("Delete relationship?", `Remove the saved relationship for ${row.user.name}?`, "Delete");
          if (!yes) return;
          await run(e.currentTarget, () => api(`/guilds/${gid}/ai/relationships/${row.user.id}/delete`, { method: "POST" }), "Relationship deleted.");
          if (editingId === row.user.id) resetForm();
          await refresh();
        },
      }, "Delete"))))
    : h("div", { class: "empty" }, "No relationships saved yet.");

  return h("div", { class: "card", style: "margin-top:16px" },
    h("div", { class: "row sp" }, h("h3", null, "User Personas"),
      h("span", { class: "badge" }, `${rel.total} relationship${rel.total === 1 ? "" : "s"}`)),
    h("p", { class: "sub" }, "Give Vexor a little context for specific members. These notes shape replies for that member only, without changing the server-wide personality."),
    h("div", { class: "card", style: "margin-top:14px;background:var(--s2)" },
      h("h3", null, "Add a relationship"),
      h("p", { class: "sub" }, "Keep it useful and specific. This is guidance for one member, not a public profile."),
      field("Discord member", h("div", null, memberQuery, memberResults, pickedBox)),
      field("Relationship", textBox, "Describe how Vexor should understand or address this member. Avoid sensitive personal information."),
      counter,
      h("div", { class: "row sp", style: "margin-top:10px" },
        h("div", null, h("b", null, "Use relationship"), h("br"), h("small", { class: "muted" }, "Turn off without deleting the note.")),
        enabledToggle),
      h("div", { style: "margin-top:12px" }, addBtn)),
    h("div", { style: "margin-top:16px" },
      h("div", { class: "row sp" }, h("h3", null, "Saved relationships"),
        h("span", { class: "badge" }, `${rel.active} active`)),
      h("div", { style: "margin-top:10px" }, cards)));
}

/* ---------------- Long-Term Memory (section of the AI Chat page) ----------------
   Separate from User Personas above: a persona is an admin's own note about
   how to treat a member. This is what Vexor has actually learned and
   remembered about a member over time (currently just their name, picked up
   automatically from conversation) - it's never time-trimmed the way the
   rolling conversation history is, so it's still there weeks, months, or a
   year later. An admin can also view, correct, or add to it by hand here.
   Saved per member via /guilds/:id/ai/memories. */
function longTermMemorySection(gid, mem, refresh) {
  const maxLen = mem.max_notes_length;
  let picked = null;
  let editingId = null;

  const memberQuery = h("input", { type: "text", placeholder: "Search for a member…", autocomplete: "off" });
  const memberResults = h("div", { class: "list", style: "margin-top:6px" });
  const pickedBox = h("div", { class: "row", style: "margin-top:8px;display:none" });
  const nameBox = h("input", { type: "text", maxlength: 32, placeholder: "e.g. Alex" });
  const notesBox = h("textarea", {
    rows: 3, maxlength: maxLen,
    placeholder: "Anything else worth remembering about this member long-term.",
  });
  const counter = h("small", { class: "muted" }, `0 / ${maxLen}`);
  const addBtn = h("button", { class: "btn", disabled: true }, "+ Add memory");

  function selectMember(m) {
    picked = m;
    memberQuery.value = "";
    memberResults.replaceChildren();
    pickedBox.style.display = "flex";
    pickedBox.replaceChildren(person(m), h("button", {
      class: "btn sm ghost", type: "button", onclick: () => { picked = null; pickedBox.style.display = "none"; pickedBox.replaceChildren(); addBtn.disabled = true; },
    }, "Change"));
    addBtn.disabled = false;
  }

  let searchTimer;
  memberQuery.addEventListener("input", () => {
    clearTimeout(searchTimer);
    const q = memberQuery.value.trim();
    if (!q) { memberResults.replaceChildren(); return; }
    searchTimer = setTimeout(async () => {
      try {
        const r = await api(`/guilds/${gid}/ai/relationships/search?q=${encodeURIComponent(q)}`);
        memberResults.replaceChildren(...(r.members.length
          ? r.members.map((m) => h("div", { class: "row sp", style: "padding:8px 10px;cursor:pointer;border-radius:8px" },
              person(m), h("button", { class: "btn sm", type: "button", onclick: () => selectMember(m) }, "Choose")))
          : [h("div", { class: "empty" }, "No human members found.")]));
      } catch (e) { toast(e.message, true); }
    }, 300);
  });

  notesBox.addEventListener("input", () => { counter.textContent = `${notesBox.value.length} / ${maxLen}`; });

  function resetForm() {
    picked = null; editingId = null;
    memberQuery.value = ""; memberQuery.disabled = false;
    memberResults.replaceChildren();
    pickedBox.style.display = "none"; pickedBox.replaceChildren();
    nameBox.value = ""; notesBox.value = ""; counter.textContent = `0 / ${maxLen}`;
    addBtn.disabled = true; addBtn.textContent = "+ Add memory";
  }

  function startEdit(row) {
    picked = row.user; editingId = row.user.id;
    memberQuery.disabled = true;
    pickedBox.style.display = "flex";
    pickedBox.replaceChildren(person(row.user), h("button", {
      class: "btn sm ghost", type: "button", onclick: resetForm,
    }, "Cancel edit"));
    nameBox.value = row.name || "";
    notesBox.value = row.notes || "";
    counter.textContent = `${(row.notes || "").length} / ${maxLen}`;
    addBtn.disabled = false; addBtn.textContent = "Save changes";
    nameBox.scrollIntoView({ behavior: "smooth", block: "center" });
  }

  addBtn.addEventListener("click", async () => {
    if (!picked) return;
    await run(addBtn, () => api(`/guilds/${gid}/ai/memories`, {
      method: "POST",
      body: { member_id: picked.id, name: nameBox.value, notes: notesBox.value },
    }), editingId ? "Memory updated." : "Memory added.");
    resetForm();
    await refresh();
  });

  const rows = mem.memories;
  const cards = rows.length ? rows.map((row) => h("div", { class: "card", style: "margin-bottom:10px" },
    h("div", { class: "row sp" },
      person(row.user),
      row.name && h("span", { class: "badge" }, row.name)),
    row.notes && h("p", { class: "sub", style: "margin-top:8px;white-space:pre-wrap" }, row.notes),
    h("div", { class: "row", style: "margin-top:10px" },
      h("button", { class: "btn sm ghost", onclick: () => startEdit(row) }, "Edit"),
      h("button", {
        class: "btn sm danger", onclick: async (e) => {
          const yes = await confirmBox("Delete memory?", `Forget everything long-term remembered about ${row.user.name}? Their recent conversation history is unaffected.`, "Delete");
          if (!yes) return;
          await run(e.currentTarget, () => api(`/guilds/${gid}/ai/memories/${row.user.id}/delete`, { method: "POST" }), "Memory deleted.");
          if (editingId === row.user.id) resetForm();
          await refresh();
        },
      }, "Delete"))))
    : h("div", { class: "empty" }, "Nothing remembered long-term yet.");

  return h("div", { class: "card", style: "margin-top:16px" },
    h("div", { class: "row sp" }, h("h3", null, "Long-Term Memory"),
      h("span", { class: "badge" }, `${mem.total} member${mem.total === 1 ? "" : "s"}`)),
    h("p", { class: "sub" }, "What Vexor has actually learned and remembered about specific members over time - currently their name, picked up automatically from conversation. Unlike the rolling conversation memory above, this is never trimmed: it's still there weeks, months, or a year later."),
    h("div", { class: "card", style: "margin-top:14px;background:var(--s2)" },
      h("h3", null, "Add or edit a memory"),
      field("Discord member", h("div", null, memberQuery, memberResults, pickedBox)),
      field("Name", nameBox),
      field("Other notes", notesBox, `${maxLen} characters max.`),
      counter,
      h("div", { style: "margin-top:12px" }, addBtn)),
    h("div", { style: "margin-top:16px" },
      h("h3", null, "Saved memories"),
      h("div", { style: "margin-top:10px" }, cards)));
}

/* ---------------- backups ---------------- */
async function pageBackups(gid) {
  let d = await api(`/guilds/${gid}/backups`);
  const page = h("div");
  const save = (body, ok) => run(null, async () => { d = await api(`/guilds/${gid}/backups`, { method: "POST", body }); }, ok).then(draw);
  function draw() {
    const sel = h("select", { onchange: (e) => save({ interval: Number(e.target.value) }, "Backup interval saved.") },
      h("option", { value: 0 }, "Off"), d.options.map((o) => h("option", { value: o.minutes }, o.minutes >= 60 ? `Every ${o.minutes / 60} hour(s)` : `Every ${o.minutes} minutes`)));
    sel.value = String(d.interval);
    page.replaceChildren(head("Backups", "Structural server backups sent to your backup channel.",
      h("button", { class: "btn red", onclick: async (e) => {
        if (!(await confirmBox("Run a backup now?", "A backup file will be uploaded to the backup channel.", "Run backup"))) return;
        e.target.textContent = "Backing up…";
        await run(e.target, async () => { d = await api(`/guilds/${gid}/backups/run`, { method: "POST" }); }, "Backup uploaded.");
        draw(); } }, "Run backup now")),
      h("div", { class: "grid g4" }, stat("Automatic", d.interval ? "On" : "Off", d.interval ? `every ${d.interval} min` : "disabled"),
        stat("Last backup", d.last_backup ? new Date(d.last_backup).toLocaleDateString() : "Never", d.last_backup ? new Date(d.last_backup).toLocaleTimeString() : ""),
        stat("Backup channel", d.channel ? "Set" : "Missing")),
      d.last_error && h("div", { class: "note", style: "margin-top:16px" }, "Last backup error: ", d.last_error),
      h("div", { class: "grid g2", style: "margin-top:16px" },
        h("div", { class: "card" }, h("h3", null, "Settings"), field("Automatic backup interval", sel, "Requires a backup channel."),
          field("Backup log channel", chSelect(d.channels, d.channel, (v) => save({ channel: v }, "Backup channel saved."), "None"), "Backup files are uploaded here. I need Attach Files.")),
        h("div", { class: "card" }, h("h3", null, "What is backed up"), h("p", { class: "sub" }, d.includes), h("h3", null, "Not included"), h("p", { class: "sub" }, d.excludes))),
      h("div", { class: "card", style: "margin-top:16px" }, h("h3", null, "Dashboard backup history"), h("p", { class: "sub" }, "Backups and settings changes made here. Automatic backups appear as files in your backup channel."),
        d.history.length ? h("div", { class: "list" }, d.history.map((a) => h("div", null, h("b", null, a.user), h("div", null, `${a.action} · ${a.detail}`), h("small", { class: "muted right" }, fmt(a.at))))) : h("div", { class: "empty" }, "No dashboard backup activity yet.")));
  }
  draw();
  return page;
}

/* ---------------- leveling ---------------- */
async function pageLeveling(gid) {
  let data = await api(`/guilds/${gid}/leveling`);
  let tab = "settings", col = "normal";
  const page = h("div");
  const L = (p) => `/guilds/${gid}/leveling/${p}`;
  const post = (path, body, ok) => run(null, async () => { const r = await api(L(path), { method: "POST", body }); data = r; if (r.message) toast(r.message); else if (ok) toast(ok); }).then(draw);
  const TABS = [["settings", "XP settings"], ["rewards", "Rewards & roles"], ["board", "Leaderboard"], ["stats", "Stats & members"]];

  function settings() {
    const c = data.config, min = numInput(c.xp_min, 1, 1000), max = numInput(c.xp_max, 1, 1000), cd = numInput(c.cooldown, 0, 3600);
    const picks = new Set(data.excluded);
    const grid = h("div", { class: "chgrid" });
    const draws = (filter = "") => grid.replaceChildren(...data.channels.filter((x) => x.name.includes(filter.toLowerCase())).map((x) =>
      h("label", null, h("input", { type: "checkbox", checked: picks.has(x.id), onchange: (e) => (e.target.checked ? picks.add(x.id) : picks.delete(x.id)) }), "#" + x.name)));
    draws();
    return h("div", { class: "grid g2" },
      h("div", { class: "card" }, h("h3", null, "XP system"),
        opt("Enable leveling", "Members earn XP from messages.", toggle(c.enabled, (v) => post("config", { enabled: v }, v ? "Leveling enabled." : "Leveling disabled."))),
        opt("Show personal rank", "Show the viewer's real rank on the leaderboard.", toggle(c.show_personal_rank, (v) => post("config", { show_personal_rank: v }, "Saved."))),
        field("Level-up announcement channel", chSelect(data.channels, c.announce_channel, (v) => post("config", { announce_channel: v }, "Announcement channel saved."), "Same channel as the message"))),
      h("div", { class: "card" }, h("h3", null, "XP earning"), h("p", { class: "sub" }, "XP awarded per message, at random between min and max."),
        h("div", { class: "grid", style: "grid-template-columns:1fr 1fr" }, field("Minimum XP", min), field("Maximum XP", max)),
        field("Cooldown (seconds)", cd, "Per member, between XP awards. 0 disables the cooldown."),
        h("button", { class: "btn red", onclick: () => post("config", { xp_min: Number(min.value), xp_max: Number(max.value), cooldown: Number(cd.value) }, "XP settings saved.") }, "Save XP settings")),
      h("div", { class: "card", style: "grid-column:1/-1" }, h("h3", null, "Excluded channels"), h("p", { class: "sub" }, "No XP is earned in checked channels."),
        h("input", { type: "search", placeholder: "Filter channels…", style: "margin-bottom:10px", oninput: (e) => draws(e.target.value) }), grid,
        h("button", { class: "btn red", style: "margin-top:12px", onclick: () => post("excluded", { channels: [...picks] }, "Excluded channels saved.") }, "Save excluded channels")));
  }
  function rewards() {
    const c = data.collections.find((x) => x.key === col) || data.collections[0];
    const mapped = c.levels.filter((l) => l.role).length;
    return h("div", null,
      h("div", { class: "chips", style: "margin-bottom:16px" }, data.collections.map((x) => h("span", { class: "chip" + (x.key === c.key ? " on" : ""), onclick: () => { col = x.key; draw(); } }, x.label))),
      h("div", { class: "card" }, h("div", { class: "row sp" }, h("div", null, h("h3", null, `${c.label} collection`), h("p", { class: "sub" }, `${mapped} of ${c.levels.length} levels have a reward role.`)),
        h("button", { class: "btn red", onclick: async () => {
          if (!(await confirmBox(`Generate ${c.label} roles?`, "Vexor will create or update the roles for this collection in Discord and link them to each level.", "Generate"))) return;
          post("generate", { collection: c.key }); } }, "Generate / sync roles")),
        h("div", { class: "tw" }, h("table", { class: "table" }, h("thead", null, h("tr", null, ["Level", "Reward", "Discord role"].map((x) => h("th", null, x)))),
          h("tbody", null, c.levels.map((l) => {
            const s = h("select", { onchange: (e) => post("role", { collection: c.key, level: l.level, role: e.target.value || null }, "Reward role saved.") },
              h("option", { value: "" }, "— none —"), data.role_list.map((r) => h("option", { value: r.id, disabled: r.managed }, r.name)));
            s.value = l.role || "";
            return h("tr", null, h("td", null, h("b", null, l.level)), h("td", null, l.name), h("td", null, s, l.role && !l.role_exists && h("small", { style: "color:var(--warn)" }, " role was deleted")));
          }))))));
  }
  function board() {
    const lb = data.leaderboard;
    const sel = chSelect(data.channels, lb.channel, () => {}, "Not configured");
    return h("div", { class: "grid g2" },
      h("div", { class: "card" }, h("h3", null, "Live leaderboard"), h("p", { class: "sub" }, `Vexor keeps a live top-${lb.limit} message updated in this channel.`), field("Channel", sel),
        h("div", { class: "row" }, h("button", { class: "btn red", onclick: () => post("leaderboard", { channel: sel.value || null }) }, sel.value ? "Set / update channel" : "Disable"),
          lb.channel && h("button", { class: "btn", onclick: () => post("leaderboard", { channel: null }) }, "Disable leaderboard"))),
      h("div", { class: "card" }, h("h3", null, "Top members by XP"), barChart(data.top.map((t) => ({ label: t.user.name, value: t.xp, tip: `${t.user.name}: ${num(t.xp)} XP · level ${t.level}` })))),
      h("div", { class: "card", style: "grid-column:1/-1" }, h("h3", null, "Top 10"),
        data.top.length ? h("div", { class: "list" }, data.top.map((t, i) => h("div", null, h("b", { class: "muted" }, "#" + (i + 1)), person(t.user), h("span", { class: "right" }, `Level ${t.level} · ${num(t.xp)} XP`)))) : h("div", { class: "empty" }, "Nobody has XP yet.")));
  }
  function stats() {
    const s = data.stats, out = h("div", { style: "margin-top:12px" });
    let timer;
    const search = h("input", { type: "search", placeholder: "Member name or user ID…", oninput: (e) => {
      clearTimeout(timer);
      timer = setTimeout(async () => {
        const q = e.target.value.trim(); if (!q) { out.replaceChildren(); return; }
        try { const r = await api(L("members") + "?q=" + encodeURIComponent(q));
          out.replaceChildren(...(r.members.length ? r.members.map((m) => h("div", { class: "card", style: "margin-bottom:10px" },
            h("div", { class: "row sp" }, person(m.user), h("span", null, `Level ${m.level} · ${num(m.xp)} XP · rank #${m.rank}`)),
            h("div", { class: "bar", style: "margin-top:10px" }, h("i", { style: `width:${m.needed ? Math.min(100, (m.progress / m.needed) * 100) : 100}%` })),
            h("small", { class: "muted" }, `${num(m.progress)} / ${num(m.needed)} XP to next level`))) : [h("div", { class: "empty" }, "No members found.")]));
        } catch (err) { toast(err.message, true); }
      }, 350);
    } });
    return h("div", null, h("div", { class: "grid g4" }, stat("Tracked members", num(s.tracked_members)), stat("Total XP", num(s.total_xp)), stat("Highest level", `${s.highest_level} / ${s.max_level}`)),
      h("div", { class: "grid g2", style: "margin-top:16px" },
        h("div", { class: "card" }, h("h3", null, "Level distribution"), h("p", { class: "sub" }, "Members per 5-level range"), barChart(data.distribution.map((x) => ({ label: x.label, value: x.count, tip: `Levels ${x.label}: ${x.count} member(s)` })))),
        h("div", { class: "card" }, h("h3", null, "Member level lookup"), search, out)));
  }
  function draw() {
    const map = { settings, rewards, board, stats };
    page.replaceChildren(head("Leveling", "Controls the live leveling system. Changes apply immediately."),
      h("div", { class: "tabs" }, TABS.map(([k, label]) => h("button", { class: tab === k ? "on" : "", onclick: () => { tab = k; draw(); } }, label))), map[tab]());
  }
  draw();
  return page;
}

/* ---------------- economy ---------------- */
async function pageEconomy(gid) {
  let data = await api(`/guilds/${gid}/economy`);
  let tab = "overview";
  const page = h("div");
  const E = (p) => `/guilds/${gid}/economy/${p}`;
  const TABS = [["overview", "Overview"], ["shop", "Shop catalog"], ["members", "Members"]];

  function overview() {
    const s = data.stats, r = data.rewards;
    return h("div", null,
      h("div", { class: "grid g4" },
        stat("Accounts", num(s.accounts)), stat("Total in circulation", CURR(s.total_circulation)),
        stat("In wallets", CURR(s.total_wallet)), stat("In banks", CURR(s.total_bank))),
      h("div", { class: "grid g2", style: "margin-top:16px" },
        h("div", { class: "card" }, h("h3", null, "Richest members"),
          barChart(data.top.map((t) => ({ label: t.user.name, value: t.net, tip: `${t.user.name}: ${CURR(t.net)}` })))),
        h("div", { class: "card" }, h("h3", null, "Top 10 by net worth"),
          data.top.length ? h("div", { class: "list" }, data.top.map((t, i) => h("div", null,
            h("b", { class: "muted" }, "#" + (i + 1)), person(t.user),
            h("span", { class: "right" }, `${CURR(t.net)} · wallet ${num(t.wallet)} · bank ${num(t.bank)}`)))) :
            h("div", { class: "empty" }, "Nobody has an account yet."))),
      h("div", { class: "card", style: "margin-top:16px" }, h("h3", null, "Earning rates"),
        h("p", { class: "sub" }, "These are the live rules the bot's daily/work commands use. Edit commands/economy.py to change them."),
        h("div", { class: "grid g4" },
          stat("Daily reward", `${CURR(r.daily_min)}–${CURR(r.daily_max)}`, `every ${r.daily_cooldown_hours}h`),
          stat("Work reward", `${CURR(r.work_min)}–${CURR(r.work_max)}`, `every ${r.work_cooldown_hours}h`),
          stat("Starting wallet", CURR(s.starting_wallet), "new accounts"))));
  }

  function shop() {
    if (!data.catalog.length) return h("div", { class: "empty" }, "The shop catalog is empty.");
    return h("div", { class: "card" }, h("h3", null, "Shop catalog"),
      h("p", { class: "sub" }, "Defined in commands/economy.py. Shown here for reference; the dashboard does not edit prices."),
      h("div", { class: "tw" }, h("table", { class: "table" },
        h("thead", null, h("tr", null, ["Item", "Price", "Owned (total)", "Description"].map((x) => h("th", null, x)))),
        h("tbody", null, data.catalog.map((it) => h("tr", null,
          h("td", null, it.emoji + " " + it.name), h("td", null, CURR(it.price)),
          h("td", null, num(it.owned)), h("td", null, h("span", { class: "muted" }, it.description))))))));
  }

  function members() {
    const out = h("div", { style: "margin-top:12px" });
    let timer;
    const search = h("input", { type: "search", placeholder: "Member name or user ID…", oninput: (e) => {
      clearTimeout(timer);
      timer = setTimeout(async () => {
        const q = e.target.value.trim(); if (!q) { out.replaceChildren(); return; }
        try {
          const r = await api(E("members") + "?q=" + encodeURIComponent(q));
          out.replaceChildren(...(r.members.length ? r.members.map((m) => memberCard(m)) : [h("div", { class: "empty" }, "No members found.")]));
        } catch (err) { toast(err.message, true); }
      }, 350);
    } });

    function memberCard(m) {
      const amt = h("input", { type: "number", placeholder: "Amount", step: 1, style: "max-width:120px" });
      const acct = h("select", null, h("option", { value: "wallet" }, "Wallet"), h("option", { value: "bank" }, "Bank"));
      const card = h("div", { class: "card", style: "margin-bottom:10px" },
        h("div", { class: "row sp" }, person(m.user), h("span", null, `${CURR(m.net)} · rank #${m.rank}`)),
        h("small", { class: "muted" }, `Wallet ${CURR(m.wallet)} · Bank ${CURR(m.bank)}`),
        h("div", { class: "row", style: "margin-top:10px;flex-wrap:wrap" },
          acct, amt,
          h("button", { class: "btn sm", onclick: async (e) => {
            const value = Number(amt.value);
            if (!value) return toast("Enter a non-zero amount.", true);
            const r = await run(e.target, () => api(E("adjust"), { method: "POST",
              body: { member: m.user.id, account: acct.value, amount: value } }));
            if (r) { toast(r.message); data = r; amt.value = ""; refresh(); }
          } }, "Add / remove"),
          h("button", { class: "btn sm danger", onclick: async (e) => {
            if (!(await confirmBox("Reset this account?", `${m.user.name}'s wallet, bank, cooldowns and inventory will all be reset.`, "Reset"))) return;
            const r = await run(e.target, () => api(E("reset"), { method: "POST", body: { member: m.user.id } }));
            if (r) { toast(r.message); data = r; refresh(); }
          } }, "Reset account")));
      return card;
    }
    function refresh() {
      const q = search.value.trim();
      if (q) search.dispatchEvent(new Event("input"));
    }
    return h("div", null, h("div", { class: "card" }, h("h3", null, "Adjust a member's balance"),
      h("p", { class: "sub" }, "Search for a member to add/remove coins from their wallet or bank, or reset their account."),
      search, out));
  }

  function draw() {
    const map = { overview, shop, members };
    page.replaceChildren(head("Economy", "The server's virtual currency: balances, earning rates and the shop catalog."),
      h("div", { class: "tabs" }, TABS.map(([k, label]) => h("button", { class: tab === k ? "on" : "", onclick: () => { tab = k; draw(); } }, label))),
      map[tab]());
  }
  draw();
  return page;
}
const CURR = (n) => "🪙 " + num(n);

/* ---------------- reaction roles ---------------- */
async function pageReactionRoles(gid) {
  let d = await api(`/guilds/${gid}/reaction-roles`);
  const page = h("div");

  function emojiPicker(onPick) {
    if (!d.guild_emojis.length) return null;
    return h("div", { class: "chips", style: "margin-top:8px" },
      d.guild_emojis.slice(0, 40).map((e) => h("span", { class: "chip", title: ":" + e.name + ":", onclick: () => onPick(e.raw) },
        h("img", { src: e.url, alt: "", style: "width:16px;height:16px;vertical-align:middle;margin-right:5px;border-radius:3px" }), e.name)));
  }

  // One staged (not-yet-published) role+emoji row. Each is optional to add -
  // the builder below starts with a single row and lets you add more.
  function rowBuilder(onRemove, removable) {
    const emojiInput = h("input", { type: "text", placeholder: "😀 or pick a server emoji below", maxlength: 64 });
    const roleSel = roleSelect(d.roles.filter((r) => !r.managed), null, "Choose a role from this server…");
    const newNameInput = h("input", { type: "text", placeholder: "New role name", maxlength: 100, style: "max-width:200px" });
    const newRoleBtn = h("button", { class: "btn sm", type: "button", onclick: async () => {
      const name = newNameInput.value.trim();
      if (!name) return toast("Enter a name for the new role first.", true);
      const r = await run(newRoleBtn, () => api(`/guilds/${gid}/reaction-roles/create-role`, { method: "POST", body: { name } }), "Role created.");
      if (r) {
        d = r;
        const opt = h("option", { value: r.created_role.id }, r.created_role.name);
        roleSel.append(opt);
        roleSel.value = r.created_role.id;
        newNameInput.value = "";
      }
    } }, "Create");
    const roleNameInput = h("input", { type: "text", placeholder: "Shown on the message (defaults to the role's name)", maxlength: 100 });

    const removeBtn = removable && h("button", { class: "btn sm ghost", type: "button", onclick: () => onRemove(wrap) }, "Remove");

    const wrap = h("div", { class: "card", style: "margin-top:8px;background:var(--bg-2,transparent)" },
      h("div", { class: "row", style: "justify-content:space-between;align-items:flex-start" },
        h("div", { style: "flex:1" },
          field("Role", roleSel, "Any existing role in this server. Managed/integration roles can't be used."),
          h("div", { class: "row", style: "gap:6px;margin-top:4px" }, newNameInput, newRoleBtn,
            h("small", { class: "muted" }, "…or create a brand-new role")),
          field("Emoji", emojiInput, "Click an emoji from this server below, or type/paste a standard emoji."),
          emojiPicker((raw) => { emojiInput.value = raw; }),
          field("Display name (optional)", roleNameInput)),
        removeBtn));

    wrap._read = () => ({
      role_id: roleSel.value,
      role_name: roleNameInput.value.trim(),
      emoji: emojiInput.value.trim(),
    });
    return wrap;
  }

  function createPanel() {
    const chSel = chSelect(d.channels, null, () => {}, "Choose a channel");
    const rowsBox = h("div");
    const rows = [];

    function addRow() {
      const removable = rows.length > 0;
      const row = rowBuilder((el) => {
        const i = rows.indexOf(el);
        if (i >= 0) rows.splice(i, 1);
        el.remove();
      }, removable);
      rows.push(row);
      rowsBox.append(row);
    }
    addRow(); // start with one row; more are optional

    const addRowBtn = h("button", { class: "btn ghost sm", type: "button", onclick: addRow }, "+ Add another role");
    const publishBtn = h("button", { class: "btn red", onclick: async () => {
      if (!chSel.value) return toast("Choose a channel.", true);

      const pairs = [];
      for (const row of rows) {
        const v = row._read();
        if (!v.role_id && !v.emoji && !v.role_name) continue; // fully empty row - skip it silently
        if (!v.role_id) return toast("Choose a role for every row you've started.", true);
        if (!v.emoji) return toast("Choose an emoji for every row you've started.", true);
        pairs.push({ role_id: v.role_id, role_name: v.role_name, emoji: v.emoji });
      }
      if (!pairs.length) return toast("Add at least one role and emoji.", true);

      const body = { channel_id: chSel.value, pairs };
      const r = await run(publishBtn, () => api(`/guilds/${gid}/reaction-roles/publish`, { method: "POST", body }),
        pairs.length > 1 ? "Reaction roles published." : "Reaction role published.");
      if (r) { d = r; draw(); }
    } }, "Publish");

    return h("div", { class: "card" },
      h("h3", null, "New reaction role message"),
      h("p", { class: "sub" }, "Add one role, or several - members will be able to react with any of the chosen emojis on a single message to pick up the matching role."),
      field("Channel", chSel, "Where the reaction-role message will be sent."),
      rowsBox,
      h("div", { class: "row", style: "margin-top:8px" }, addRowBtn),
      h("div", { class: "row", style: "margin-top:12px" }, publishBtn));
  }

  function list() {
    if (!d.groups.length) return h("div", { class: "empty" }, "No reaction roles yet.");
    return h("div", { style: "display:flex;flex-direction:column;gap:12px" }, d.groups.map((g) => {
      const first = g.entries[0];
      return h("div", { class: "card" },
        h("div", { class: "row", style: "justify-content:space-between;align-items:center" },
          h("div", null,
            first.channel_missing ? h("span", { class: "muted" }, "channel missing") :
              h("a", { href: first.message_link, target: "_blank", rel: "noopener" }, "#" + first.channel_name)),
          h("span", { class: "badge" }, g.entries.length + (g.entries.length === 1 ? " role" : " roles"))),
        h("div", { class: "tw", style: "margin-top:8px" }, h("table", { class: "table" },
          h("thead", null, h("tr", null, ["Emoji", "Role", "Status", ""].map((x) => h("th", null, x)))),
          h("tbody", null, g.entries.map((en) => {
            const emojiCell = (en.emoji.type === "custom" && en.emoji.url)
              ? h("span", { class: "row", style: "gap:6px;flex-wrap:nowrap" }, h("img", { src: en.emoji.url, alt: "", style: "width:20px;height:20px;border-radius:4px" }), en.emoji.name || "")
              : h("span", null, en.emoji.raw);
            const nameInput = h("input", { type: "text", value: en.role_name, maxlength: 100, style: "max-width:150px" });
            return h("tr", null,
              h("td", null, emojiCell),
              h("td", null, h("div", { class: "row", style: "gap:6px;flex-wrap:nowrap" }, nameInput,
                h("button", { class: "btn sm", onclick: async (e) => {
                  const name = nameInput.value.trim();
                  if (!name) return toast("Role name can't be empty.", true);
                  const r = await run(e.target, () => api(`/guilds/${gid}/reaction-roles/${en.id}/rename`, { method: "POST", body: { role_name: name } }), "Role renamed.");
                  if (r) { d = r; draw(); }
                } }, "Save")),
                !en.role_exists && h("small", { style: "color:var(--warn);display:block" }, "role was deleted")),
              h("td", null, h("span", { class: "badge" + (en.role_exists && !en.channel_missing ? "" : " red") },
                en.role_exists && !en.channel_missing ? "Active" : "Broken")),
              h("td", null, h("div", { class: "row", style: "gap:6px;flex-wrap:nowrap" },
                h("button", { class: "btn sm", onclick: async (e) => {
                  if (!(await confirmBox("Delete reaction role?", "The config and the bot's reaction are removed. Members keep the role they already have.", "Delete"))) return;
                  const r = await run(e.target, () => api(`/guilds/${gid}/reaction-roles/${en.id}/delete`, { method: "POST", body: { delete_role: false } }), "Reaction role deleted.");
                  if (r) { d = r; draw(); }
                } }, "Delete"),
                h("button", { class: "btn sm danger", onclick: async (e) => {
                  if (!(await confirmBox("Delete the role too?", `This permanently deletes the "${en.role_name}" Discord role and removes it from every member who has it.`, "Delete role"))) return;
                  const r = await run(e.target, () => api(`/guilds/${gid}/reaction-roles/${en.id}/delete`, { method: "POST", body: { delete_role: true } }), "Reaction role and Discord role deleted.");
                  if (r) { d = r; draw(); }
                } }, "+ role"))));
          })))));
    }));
  }

  function draw() {
    page.replaceChildren(
      head("Reaction Roles", "Let members react to a message in Discord to receive a role automatically."),
      createPanel(),
      h("div", { class: "note info", style: "margin:12px 0" }, "Need a brand-new role first? Create it in Discord's Server Settings → Roles, then pick it here."),
      h("div", { class: "card", style: "margin-top:4px" }, h("h3", null, "Existing reaction roles"), list()));
  }
  draw();
  return page;
}

/* ---------------- welcome & autorole ---------------- */
function roleSelect(roles, value, none = "— none —") {
  const s = h("select", {},
    h("option", { value: "" }, none),
    roles.map((r) => h("option", { value: r.id, disabled: r.managed }, r.name)));
  s.value = value || "";
  return s;
}

async function pageWelcome(gid) {
  let d = await api(`/guilds/${gid}/welcome`);
  const page = h("div");

  function draw() {
    const chSel = chSelect(d.channels, d.welcome_channel, () => {}, "Choose a channel…");
    const msgBox = h("textarea", { rows: 5, style: "width:100%;resize:vertical" }, d.welcome_message);
    const roleSel = roleSelect(d.roles, d.autorole);
    const welcomeToggleState = { on: d.welcome_enabled };
    const autoroleToggleState = { on: d.autorole_enabled };

    const save = async (btn) => {
      const body = {
        welcome_enabled: welcomeToggleState.on,
        welcome_channel: chSel.value || null,
        welcome_message: msgBox.value,
        autorole_enabled: autoroleToggleState.on,
        autorole: roleSel.value || null,
      };
      const r = await run(btn, () => api(`/guilds/${gid}/welcome/config`, { method: "POST", body }), "Welcome & AutoRole settings saved.");
      if (r) { d = r; draw(); }
    };

    page.replaceChildren(
      head("Welcome & AutoRole", "Greet new members automatically and assign them a starting role when they join."),
      h("div", { class: "grid g2" },
        h("div", { class: "card" }, h("h3", null, "Welcome System"),
          opt("Enable welcome messages", "Post a welcome embed in the channel below whenever someone joins.",
            toggle(welcomeToggleState.on, (v) => { welcomeToggleState.on = v; })),
          field("Welcome channel", chSel),
          d.welcome_channel_missing && h("div", { class: "note", style: "margin-top:8px" }, "The saved channel no longer exists - choose a new one."),
          field("Welcome message", msgBox, "Placeholders: {member}, {member_mention}, {member_tag}, {server}, {membercount}"),
          h("button", { class: "btn ghost", style: "margin-top:4px", onclick: () => { msgBox.value = d.default_message; } }, "Reset to default message")),
        h("div", { class: "card" }, h("h3", null, "AutoRole"),
          opt("Enable AutoRole", "Automatically assign the role below to every new member.",
            toggle(autoroleToggleState.on, (v) => { autoroleToggleState.on = v; })),
          field("Role to assign", roleSel, "Default: @Newcomer. The role must be below Vexor's highest role."),
          d.autorole_missing && h("div", { class: "note", style: "margin-top:8px" }, "The saved role no longer exists - choose a new one."),
          d.preview && h("div", { class: "note info", style: "margin-top:12px" }, `Preview: ${d.preview}`))),
      h("div", { class: "row", style: "margin-top:16px" },
        h("button", { class: "btn red", onclick: (e) => save(e.currentTarget) }, "Save Changes")));
  }
  draw();
  return page;
}

/* ---------------- verification (CAPTCHA) ---------------- */
async function pageVerify(gid) {
  let d = await api(`/guilds/${gid}/verify`);
  const page = h("div");
  const V = (p) => `/guilds/${gid}/verify/${p}`;

  function draw() {
    const chSel = chSelect(d.channels, d.channel, () => {}, "Create automatically");
    const uRoleSel = roleSelect(d.roles, d.unverified_role, "— create automatically —");
    const vRoleSel = roleSelect(d.roles, d.verified_role, "— create automatically —");
    const attemptsInput = numInput(d.max_attempts, 1, 10);
    const timeoutInput = numInput(d.timeout_seconds, 10, 3600);
    const restrictState = { on: false };

    const runSetup = async (btn) => {
      if (restrictState.on) {
        const sure = await confirmBox(
          "Give everyone Unverified?",
          "This will give the Unverified role to every current member who isn't already Verified, so the whole server has to pass the CAPTCHA - not just new joins. This can take a while on large servers.",
          "Yes, apply to everyone"
        );
        if (!sure) return;
      }
      const body = {
        channel: chSel.value || null,
        unverified_role: uRoleSel.value || null,
        verified_role: vRoleSel.value || null,
        max_attempts: Number(attemptsInput.value),
        timeout_seconds: Number(timeoutInput.value),
        restrict_existing_members: restrictState.on,
      };
      const r = await run(btn, () => api(V("setup"), { method: "POST", body }));
      if (r) { toast(r.message); d = r; draw(); }
    };

    const saveSettings = async (btn) => {
      const body = { max_attempts: Number(attemptsInput.value), timeout_seconds: Number(timeoutInput.value) };
      const r = await run(btn, () => api(V("config"), { method: "POST", body }), "Settings saved.");
      if (r) { d = r; draw(); }
    };

    const disable = async (btn) => {
      const r = await run(btn, () => api(V("disable"), { method: "POST" }));
      if (r) { toast(r.message); d = r; draw(); }
    };

    const out = h("div", { style: "margin-top:12px" });
    let timer;
    const search = h("input", { type: "search", placeholder: "Member name or user ID…", oninput: (e) => {
      clearTimeout(timer);
      timer = setTimeout(async () => {
        const q = e.target.value.trim(); if (!q) { out.replaceChildren(); return; }
        try {
          const r = await api(V("members") + "?q=" + encodeURIComponent(q));
          out.replaceChildren(...(r.members.length ? r.members.map(memberCard) : [h("div", { class: "empty" }, "No members found.")]));
        } catch (err) { toast(err.message, true); }
      }, 350);
    } });

    function memberCard(m) {
      return h("div", { class: "card", style: "margin-bottom:10px" },
        h("div", { class: "row sp" }, person(m.user),
          h("span", { class: "pill " + (m.verified ? "ok" : m.unverified ? "bad" : "") },
            m.verified ? "Verified" : m.unverified ? "Unverified" : "No verification role")),
        h("div", { class: "row", style: "margin-top:10px" },
          h("button", { class: "btn sm danger", onclick: async (e) => {
            const r = await run(e.target, () => api(V("reset"), { method: "POST", body: { member: m.user.id } }));
            if (r) { toast(r.message); d = r; draw(); }
          } }, "Reset verification")));
    }

    page.replaceChildren(
      head("Verification", "Gate new members behind a math CAPTCHA before they can see the rest of the server."),
      h("div", { class: "grid g4", style: "margin-bottom:16px" },
        stat("Status", d.enabled ? "Enabled" : "Disabled"),
        stat("Verified members", d.verified_count),
        stat("Max attempts", d.max_attempts),
        stat("Timeout", `${d.timeout_seconds}s`)),
      h("div", { class: "grid g2" },
        h("div", { class: "card" }, h("h3", null, "Setup"),
          h("p", { class: "sub" }, "Creates (or reuses) the roles and channel, locks every other channel down for Unverified, and publishes the verification panel. Safe to re-run at any time."),
          field("Verification channel", chSel, "Leave as “Create automatically” to let Vexor make one."),
          d.channel_missing ? h("div", { class: "note", style: "margin-top:8px" }, "The saved channel no longer exists - re-run setup.") : null,
          field("Unverified role", uRoleSel),
          d.unverified_role_missing ? h("div", { class: "note", style: "margin-top:8px" }, "The saved role no longer exists - re-run setup.") : null,
          field("Verified role", vRoleSel),
          d.verified_role_missing ? h("div", { class: "note", style: "margin-top:8px" }, "The saved role no longer exists - re-run setup.") : null,
          opt("Apply to existing members too", "Also give Unverified to every current member who isn't already Verified, so the whole server must verify - not just new joins.",
            toggle(restrictState.on, (v) => { restrictState.on = v; })),
          h("div", { class: "row", style: "margin-top:12px;flex-wrap:wrap" },
            h("button", { class: "btn red", onclick: (e) => runSetup(e.currentTarget) }, d.configured ? "Re-run setup" : "Run setup"),
            d.configured && d.enabled ? h("button", { class: "btn ghost", onclick: (e) => disable(e.currentTarget) }, "Disable") : null),
          d.panel_url ? h("div", { class: "note info", style: "margin-top:12px" },
            h("a", { href: d.panel_url, target: "_blank", rel: "noopener" }, "Open the verification panel ↗")) : null),
        h("div", { class: "card" }, h("h3", null, "CAPTCHA settings"),
          field("Max attempts", attemptsInput, "How many tries before a member is locked out (1-10)."),
          field("Timeout (seconds)", timeoutInput, "Seconds allowed to answer, and to wait after failing out (10-3600)."),
          h("button", { class: "btn ghost", style: "margin-top:4px", onclick: (e) => saveSettings(e.currentTarget) }, "Save settings"))),
      h("div", { class: "card", style: "margin-top:16px" }, h("h3", null, "Reset a member"),
        h("p", { class: "sub" }, "Search for a member to strip their verification - they'll need to pass the CAPTCHA again."),
        search, out));
  }
  draw();
  return page;
}

/* ---------------- commands ---------------- */
async function pageCommands() {
  let d = await api("/commands");
  let cat = "All", kind = "All", query = "";
  const list = h("div"), chips = h("div", { class: "chips" }), kinds = h("div", { class: "chips", style: "margin-top:8px" });
  const count = h("span", { class: "pill" }), shownEl = h("small", { class: "muted", style: "display:block;margin:12px 0 4px" });
  const sub = h("p", null);
  const here = (location.hash.match(/^#\/g\/(\d+)/) || [])[1];
  const gid = here || (S.guilds.find((g) => g.bot_present) || {}).id;
  const cats = () => [...new Set(d.commands.map((c) => c.category))].sort();
  const KINDS = [["All", "All types"], ["slash", "Slash"], ["prefix", "Prefix"]];

  function draw() {
    if (cat !== "All" && !cats().includes(cat)) cat = "All";   // category vanished after a live update
    count.textContent = `${num(d.total != null ? d.total : d.commands.length)} commands · ${num(d.slash || 0)} slash · ${num(d.prefix || 0)} prefix`;
    sub.textContent = d.note;
    const counts = {}; d.commands.forEach((c) => { counts[c.category] = (counts[c.category] || 0) + 1; });
    chips.replaceChildren(...["All", ...cats()].map((c) => h("span", { class: "chip" + (c === cat ? " on" : ""), onclick: () => { cat = c; draw(); } },
      c, h("small", { class: "muted", style: "margin-left:6px" }, c === "All" ? d.commands.length : counts[c]))));
    kinds.replaceChildren(...KINDS.map(([k, label]) => h("span", { class: "chip" + (k === kind ? " on" : ""), onclick: () => { kind = k; draw(); } }, label)));
    const shown = d.commands.filter((c) => (cat === "All" || c.category === cat) && (kind === "All" || c.kind === kind)
      && (c.name + " " + c.description + " " + (c.aliases || []).join(" ")).toLowerCase().includes(query));
    shownEl.textContent = `Showing ${num(shown.length)} of ${num(d.commands.length)}`;
    list.replaceChildren(...(shown.length ? cats().filter((c) => shown.some((s) => s.category === c)).map((c) => h("div", { class: "card", style: "margin-bottom:16px" }, h("h3", null, c),
      h("div", { class: "list" }, shown.filter((s) => s.category === c).map((s) => h("div", null,
        h("div", { style: "flex:1;min-width:0" }, h("div", { class: "row" }, h("b", null, s.name), h("span", { class: "badge" }, s.kind), !s.available && h("span", { class: "badge red" }, "disabled"),
          (s.requires || []).map((r) => h("span", { class: "badge" }, r)), (s.aliases || []).map((a) => h("span", { class: "badge" }, a))),
          s.description && h("div", { class: "muted" }, s.description), h("code", null, s.usage)),
        s.configure && gid && h("a", { class: "btn sm", href: `#/g/${gid}/${s.configure}` }, "Configure")))))) : [h("div", { class: "card empty" }, "No commands match.")]));
  }
  draw();

  /* Live updates: cheap poll of the real registry; only redraws when its version hash changes. */
  let timer = null;
  async function refresh() {
    if (!list.isConnected) { clearInterval(timer); document.removeEventListener("visibilitychange", onVis); return; }
    if (document.hidden) return;
    try {
      const nd = await api("/commands");
      if (nd.version === d.version) return;
      const before = new Set(d.commands.map((c) => c.kind + c.name)), after = new Set(nd.commands.map((c) => c.kind + c.name));
      const added = [...after].filter((k) => !before.has(k)).length, removed = [...before].filter((k) => !after.has(k)).length;
      d = nd; draw();
      toast(added || removed ? `Commands updated: ${added ? "+" + added : ""}${added && removed ? " / " : ""}${removed ? "−" + removed : ""}` : "Command details updated.");
    } catch (e) { /* transient network error: try again on the next tick */ }
  }
  const onVis = () => { if (!document.hidden) refresh(); };
  timer = setInterval(refresh, 15000);
  document.addEventListener("visibilitychange", onVis);

  return h("div", null,
    h("div", { class: "head" }, h("div", null, h("h1", null, "Commands"), sub),
      h("div", { class: "row" }, h("span", { class: "pill ok", title: "Checks the bot every 15 seconds" }, h("i", { class: "dot" }), "Live"), count)),
    h("input", { type: "search", placeholder: "Search commands…", "aria-label": "Search commands", style: "margin-bottom:14px", oninput: (e) => { query = e.target.value.trim().toLowerCase(); draw(); } }),
    chips, kinds, shownEl, list);
}

/* ---------------- owner only ---------------- */
function ownerApi(path, opts) { return api("/owner" + path, opts); }

function msAgo(iso) {
  if (!iso) return "—";
  const s = Math.max(0, Math.round((Date.now() - new Date(iso).getTime()) / 1000));
  if (s < 60) return `${s}s ago`;
  if (s < 3600) return `${Math.round(s / 60)}m ago`;
  if (s < 86400) return `${Math.round(s / 3600)}h ago`;
  return `${Math.round(s / 86400)}d ago`;
}
function durationText(sec) {
  if (sec == null) return "—";
  sec = Math.round(sec);
  const d = Math.floor(sec / 86400), h = Math.floor((sec % 86400) / 3600), m = Math.floor((sec % 3600) / 60);
  if (d) return `${d}d ${h}h`;
  if (h) return `${h}h ${m}m`;
  if (m) return `${m}m`;
  return `${sec}s`;
}

async function pageOwnerOverview() {
  const d = await ownerApi("/overview");
  const proc = d.process || {}, sys = d.system || {};
  const mu = d.much_update || {}, dc = d.data_centre || {};
  return h("div", null,
    head("Owner Only", "Bot-owner infrastructure: not visible or usable by moderators, administrators, or regular members.",
      h("span", { class: "pill" }, h("i", { class: "dot" }), "Verified via bot owner ID")),
    h("div", { class: "grid g4" },
      stat("Uptime", durationText(d.uptime_seconds)),
      stat("Bot latency", d.bot_latency_ms != null ? `${d.bot_latency_ms} ms` : "—"),
      stat("Servers", num(d.guild_count)),
      stat("Owner-only commands", num(d.owner_commands))),
    h("div", { class: "grid g2", style: "margin-top:16px" },
      h("div", { class: "card" }, h("h3", null, "Bot process"), h("p", { class: "sub" }, "This Vexor process."),
        d.metrics_available ? h("div", { class: "grid g2" },
          stat("CPU", proc.cpu_percent != null ? `${proc.cpu_percent}%` : "—"),
          stat("RAM", proc.memory_mb != null ? `${proc.memory_mb} MB` : "—"),
          stat("Threads", proc.threads != null ? num(proc.threads) : "—"),
          stat("Python", d.python || "—")) : h("div", { class: "note" }, "Install the psutil package to see live CPU/RAM metrics.")),
      h("div", { class: "card" }, h("h3", null, "Host system"), h("p", { class: "sub" }, "The machine this process runs on."),
        d.metrics_available ? h("div", { class: "grid g2" },
          stat("CPU", sys.cpu_percent != null ? `${sys.cpu_percent}%` : "—"),
          stat("RAM", sys.ram_percent != null ? `${sys.ram_percent}%` : "—"),
          stat("RAM used", sys.ram_used_mb != null ? `${num(sys.ram_used_mb)} MB` : "—"),
          stat("Database", d.database_kb != null ? `${num(d.database_kb)} KB` : "—")) : h("div", { class: "note" }, "System metrics unavailable."))),
    h("div", { class: "grid g2", style: "margin-top:16px" },
      h("a", { class: "card hover", href: "#/owner/muchupdate" }, h("div", { class: "row" },
        h("div", null, h("h3", null, "MuchUpdate"), h("p", { class: "sub" }, mu.configured ? "Update channel configured." : "No update channel set yet.")),
        h("span", { class: "pill " + (mu.configured ? "ok" : "warn") }, h("i", { class: "dot" }), mu.configured ? "Ready" : "Needs setup"))),
      h("a", { class: "card hover", href: "#/owner/datacentre" }, h("div", { class: "row" },
        h("div", null, h("h3", null, "Data Centre"), h("p", { class: "sub" }, dc.configured ? "Monitoring and syncing." : "No data centre server set yet.")),
        h("span", { class: "pill " + (dc.health === "ok" ? "ok" : dc.health === "error" ? "bad" : "warn") }, h("i", { class: "dot" }), dc.health || "unavailable")))));
}

async function pageOwnerServers() {
  let d = await ownerApi("/servers");
  let query = "", sort = "desc";
  const page = h("div");
  const listBox = h("div"), statsBox = h("div"), searchIn = h("input", {
    type: "search", placeholder: "Search servers…", "aria-label": "Search servers",
    oninput: (e) => { query = e.target.value.trim().toLowerCase(); drawList(); } });
  const sortSel = h("select", { "aria-label": "Sort by member count", onchange: (e) => { sort = e.target.value; drawList(); } },
    h("option", { value: "desc" }, "Members: high to low"), h("option", { value: "asc" }, "Members: low to high"));
  const stamp = h("small", { class: "muted" });

  function drawStats() {
    statsBox.replaceChildren(h("div", { class: "grid g2" }, stat("Total servers", num(d.total_servers)), stat("Combined members", num(d.total_members))));
    animateCounts(statsBox);
  }
  function drawList() {
    const shown = d.guilds.filter((g) => g.name.toLowerCase().includes(query) || g.id.includes(query))
      .sort((a, b) => (sort === "desc" ? b.members - a.members : a.members - b.members) || a.name.localeCompare(b.name));
    stamp.textContent = `Showing ${num(shown.length)} of ${num(d.guilds.length)} · updated ${new Date(d.updated_at).toLocaleTimeString()}`;
    listBox.replaceChildren(shown.length ? h("div", { class: "grid g3" }, shown.map((g) => h("div", { class: "card" },
      h("div", { class: "row", style: "flex-wrap:nowrap" }, avatar(g.icon, g.name, "lg sq"),
        h("div", { style: "min-width:0" }, h("b", { class: "net-name", title: g.name }, g.name),
          h("div", { class: "muted" }, `${num(g.members)} member${g.members === 1 ? "" : "s"}`))),
      // Bot owner shortcut into this server's guild-owner-exclusive sections - same access the
      // real Discord guild owner has, enforced server-side by guild_for() either way.
      h("div", { class: "row", style: "margin-top:14px;flex-wrap:wrap;gap:6px" },
        GUILD_PAGES.filter((p) => GUILD_OWNER_SECTIONS.includes(p[0])).map(([key, label]) =>
          h("a", { class: "btn sm ghost", href: `#/owner/g/${g.id}/${key}` }, label)),
        h("button", { class: "btn sm", onclick: (e) => joinServer(g, e.currentTarget) }, "Join server"))))) :
      h("div", { class: "card empty" }, d.guilds.length ? "No servers match your search." : "The bot is not in any servers yet."));
  }

  async function joinServer(g, btn) {
    const win = window.open("about:blank", "_blank");  // opened inside the click so popup blockers allow it
    const r = await run(btn, () => ownerApi(`/servers/${g.id}/invite`, { method: "POST" }));
    if (r && r.url) {
      if (win) { win.opener = null; win.location = r.url; } else location.href = r.url;
    } else if (win) win.close();
  }

  async function reload(manual, btn) {
    const nd = await (manual ? run(btn, () => ownerApi("/servers"), "Server list refreshed.") : ownerApi("/servers"));
    if (!nd) return;
    const changed = nd.version !== d.version;
    if (!manual && !changed) return;
    if (!manual) {
      const before = new Set(d.guilds.map((g) => g.id)), after = new Set(nd.guilds.map((g) => g.id));
      const joined = [...after].filter((i) => !before.has(i)).length, left = [...before].filter((i) => !after.has(i)).length;
      if (joined || left) toast(`Server list updated: ${joined ? "+" + joined : ""}${joined && left ? " / " : ""}${left ? "−" + left : ""}`);
    }
    d = nd; drawStats(); drawList();
  }

  page.append(
    head("Server Network", "Every server the bot is in, from its live connection. Bot owner only.",
      h("span", { class: "pill ok", title: "Updates automatically when the bot joins or leaves a server" }, h("i", { class: "dot" }), "Live"),
      h("button", { class: "btn", onclick: (e) => reload(true, e.currentTarget) }, icon("refresh"), "Refresh"),
      d.invite && h("a", { class: "btn red", href: d.invite, target: "_blank", rel: "noopener" }, "Invite Bot")),
    statsBox,
    h("div", { class: "net-tools" }, searchIn, sortSel),
    stamp, h("div", { style: "height:12px" }), listBox);
  drawStats(); drawList();

  let timer = null;
  const tick = () => {
    if (!page.isConnected) { clearInterval(timer); document.removeEventListener("visibilitychange", onVis); return; }
    if (document.hidden) return;
    reload(false).catch(() => { /* transient: retry next tick */ });
  };
  const onVis = () => { if (!document.hidden) tick(); };
  timer = setInterval(tick, 10000);
  document.addEventListener("visibilitychange", onVis);
  return page;
}

async function pageOwnerVerifyAudit() {
  let d = await ownerApi("/verify");
  const page = h("div");
  const listBox = h("div");

  async function disable(s, btn) {
    const sure = await confirmBox(
      `Disable verification in ${s.name || "this server"}?`,
      "This stops gating new members and lifts the channel lock everywhere in that server. Roles and the channel are left in place, so that server's admins can turn it back on with /verify setup later.",
      "Yes, disable it"
    );
    if (!sure) return;
    const r = await run(btn, () => ownerApi(`/verify/${s.id}/disable`, { method: "POST" }));
    if (!r) return;
    toast(r.already_disabled ? "It was already disabled." : "Verification disabled.");
    d = await ownerApi("/verify");
    drawList();
  }

  function serverCard(s) {
    const issues = [s.unverified_role_missing && "Unverified role missing", s.verified_role_missing && "Verified role missing", s.channel_missing && "Channel missing"].filter(Boolean);
    return h("div", { class: "card" },
      h("div", { class: "row", style: "flex-wrap:nowrap" },
        avatar(s.icon, s.name || "Unknown server", "lg sq"),
        h("div", { style: "min-width:0" },
          h("b", { class: "net-name", title: s.name || s.id }, s.name || `Unknown server (${s.id})`),
          h("div", { class: "muted" }, s.bot_present ? `${num(s.members)} member(s)` : "Bot is no longer in this server"))),
      h("div", { class: "row", style: "margin-top:12px;flex-wrap:wrap;gap:8px" },
        h("span", { class: "pill" }, `Unverified: ${s.unverified_role || "—"}`),
        h("span", { class: "pill" }, `Verified: ${s.verified_role || "—"}`),
        h("span", { class: "pill" }, `#${s.channel || "—"}`),
        h("span", { class: "pill" }, `${s.verified_count} verified`),
        h("span", { class: "pill" }, `${s.max_attempts} attempts / ${s.timeout_seconds}s`)),
      issues.length ? h("div", { class: "note", style: "margin-top:10px" }, issues.join(", ") + ".") : null,
      h("div", { style: "margin-top:14px" },
        h("button", { class: "btn sm danger", onclick: (e) => disable(s, e.currentTarget) }, "Disable here")));
  }

  function drawList() {
    listBox.replaceChildren(d.servers.length
      ? h("div", { class: "grid g3" }, d.servers.map(serverCard))
      : h("div", { class: "card empty" }, "Verification isn't enabled in any server right now."));
  }

  page.append(
    head("Verification Audit", "Every server with Vexor's CAPTCHA verification currently turned on - whether or not you're an admin there. Bot owner only.",
      h("button", { class: "btn", onclick: async (e) => { const r = await run(e.currentTarget, () => ownerApi("/verify"), "Refreshed."); if (r) { d = r; drawList(); } } }, icon("refresh"), "Refresh")),
    h("div", { class: "grid g4", style: "margin-bottom:16px" },
      stat("Servers enabled", d.total)),
    listBox);
  drawList();
  return page;
}

async function pageOwnerMuchUpdate() {
  let d = await ownerApi("/muchupdate");
  const page = h("div");
  let selectedGuild = (d.guild && d.guild.id) || (d.channels_guild && d.channels_guild.id) || (d.guilds[0] && d.guilds[0].id) || null;
  let selectedChannel = "";

  async function reload(gid) {
    d = await ownerApi(`/muchupdate?guild=${encodeURIComponent(gid)}`);
    selectedGuild = gid;
    selectedChannel = "";
    draw();
  }

  function draw() {
    const guildSel = h("select", { onchange: (e) => reload(e.target.value) },
      d.guilds.map((g) => h("option", { value: g.id, selected: g.id === selectedGuild }, g.name)));

    const channelSel = h("select", { onchange: (e) => { selectedChannel = e.target.value; } },
      h("option", { value: "" }, d.channels.length ? "Choose a channel…" : "No text channels found"),
      d.channels.map((c) => h("option", { value: c.id, selected: d.channel && c.id === d.channel.id }, "#" + c.name)));

    page.replaceChildren(
      head("MuchUpdate", "Publish official bot updates. This is not a Discord command setting - it is managed only here and from /muchupdate.",
        h("span", { class: "pill " + (d.channel ? "ok" : "warn") }, h("i", { class: "dot" }), d.channel ? "Configured" : "Not configured")),
      h("div", { class: "grid g2" },
        h("div", { class: "card" }, h("h3", null, "Current update channel"), h("p", { class: "sub" }, "Where /muchupdate publishes announcements. Remembered across bot restarts - this survives the bot going offline."),
          d.channel ? h("div", { class: "row" }, h("span", { class: "badge" }, d.guild.name), h("b", null, "#" + d.channel.name))
            : h("div", { class: "empty" }, "No update channel configured yet."),
          h("div", { class: "row", style: "margin-top:14px" },
            h("button", { class: "btn", onclick: async (e) => { await run(e.currentTarget, () => reload(selectedGuild)); } }, icon("refresh"), "Refresh"))),
        h("div", { class: "card" }, h("h3", null, "Automatic setup"), h("p", { class: "sub" }, `Creates a "${d.category_name}" category and a #${d.default_channel_name} text channel in the chosen server (safe to run again - never duplicates).`),
          field("Server", guildSel),
          h("button", { class: "btn red", style: "margin-top:4px", onclick: async (e) => {
            if (!selectedGuild) return;
            await run(e.currentTarget, () => ownerApi("/muchupdate/setup", { method: "POST", body: { guild: selectedGuild } }), "Much category and update channel ready.");
            await reload(selectedGuild);
          } }, "Create / link Much category"))),
      h("div", { class: "card", style: "margin-top:16px" }, h("h3", null, "Point at an existing channel instead"), h("p", { class: "sub" }, "Pick a server above, then choose any text channel in it."),
        h("div", { class: "row" },
          field("Channel", channelSel),
          h("button", { class: "btn", onclick: async (e) => {
            if (!selectedChannel) return toast("Pick a channel first.", true);
            await run(e.currentTarget, () => ownerApi("/muchupdate", { method: "POST", body: { guild: selectedGuild, channel: selectedChannel } }), "Update channel saved.");
            await reload(selectedGuild);
          } }, "Save channel"))),
      h("div", { class: "note info", style: "margin-top:16px" }, "The configured channel is stored in the bot's database (not in memory), so it is remembered even if the bot restarts or redeploys."));
  }
  draw();
  return page;
}

async function pageOwnerDataCentre() {
  let d = await ownerApi("/datacentre");
  const page = h("div");
  let selectedGuild = (d.centre && d.centre.id) || (d.guilds[0] && d.guilds[0].id) || null;
  let selectedOverflowGuild = null;

  function draw() {
    const guildSel = h("select", { onchange: (e) => { selectedGuild = e.target.value; } },
      d.guilds.map((g) => h("option", { value: g.id, selected: g.id === selectedGuild }, g.name)));

    const usedIds = new Set([d.centre && d.centre.id, ...d.overflow_centres.map((c) => c.id)].filter(Boolean));
    const overflowChoices = d.guilds.filter((g) => !usedIds.has(g.id));
    if (selectedOverflowGuild == null) selectedOverflowGuild = (overflowChoices[0] && overflowChoices[0].id) || null;
    const overflowSel = h("select", { onchange: (e) => { selectedOverflowGuild = e.target.value; } },
      overflowChoices.map((g) => h("option", { value: g.id, selected: g.id === selectedOverflowGuild }, g.name)));

    page.replaceChildren(
      head("Data Centre", "Infrastructure status, snapshots, and diagnostics. Bot owner only.",
        h("span", { class: "pill " + (d.health.status === "ok" ? "ok" : d.health.status === "error" ? "bad" : "warn") }, h("i", { class: "dot" }), `${d.health.emoji} ${d.health.label}`),
        h("button", { class: "btn red", onclick: async (e) => {
          await run(e.currentTarget, () => ownerApi("/datacentre/sync", { method: "POST" }), "Sync started.");
          d = await ownerApi("/datacentre"); draw();
        } }, icon("refresh"), "Force sync")),
      h("div", { class: "grid g4" },
        stat("Centre server", d.centre ? d.centre.name : "Not set"),
        stat("Sync interval", `${d.interval_minutes} min`),
        stat("Tracked servers", num(d.tracked_guilds)),
        stat("Last cycle", msAgo(d.last_cycle_at), d.last_duration != null ? `${d.last_duration.toFixed(1)}s` : "")),
      d.health.detail && h("div", { class: "note", style: "margin-top:16px" }, d.health.detail),
      h("div", { class: "card", style: "margin-top:16px" }, h("h3", null, d.centre ? "Change data centre server" : "Set up the data centre"),
        h("p", { class: "sub" }, "Makes the chosen server the Vexor data centre: creates its category and channels, restores any stored snapshots, and runs the first sync. Safe to run again - never duplicates. This is not a Discord command setting - it is managed only here."),
        field("Server", guildSel),
        h("button", { class: "btn red", style: "margin-top:4px", onclick: async (e) => {
          if (!selectedGuild) return;
          await run(e.currentTarget, () => ownerApi("/datacentre/setup", { method: "POST", body: { guild: selectedGuild } }), "Data centre ready.");
          d = await ownerApi("/datacentre"); draw();
        } }, d.centre ? "Rebuild / re-link data centre" : "Create data centre")),
      h("div", { class: "card", style: "margin-top:16px" }, h("h3", null, "Overflow servers"),
        h("p", { class: "sub" }, `When the active data centre server gets close to Discord's ${d.overflow_centres[0] ? d.overflow_centres[0].channels_cap : 500}-channel limit, brand-new servers start being tracked on the next one here instead, in order. A server already holding data is never moved.`),
        d.overflow_centres.length ? h("div", { class: "list" }, d.overflow_centres.map((c) => h("div", null,
          h("span", { class: "badge " + (c.full ? "red" : "") }, c.in_server ? (c.full ? "full" : "ok") : "gone"),
          h("div", { style: "flex:1;min-width:0" }, h("div", null, h("b", null, c.name || c.id)),
            h("small", { class: "muted" }, c.in_server ? `${c.channels_used}/${c.channels_cap} channels` : "Vexor is no longer in this server")),
          h("button", { class: "btn sm danger", onclick: async (e) => {
            await run(e.currentTarget, () => ownerApi(`/datacentre/overflow/${c.id}`, { method: "DELETE" }), "Removed from the overflow list.");
            d = await ownerApi("/datacentre"); draw();
          } }, "Remove")))) : h("div", { class: "empty" }, "None registered - everything goes to the main data centre server above."),
        overflowChoices.length ? h("div", { style: "margin-top:12px" },
          field("Server", overflowSel),
          h("button", { class: "btn", style: "margin-top:4px", onclick: async (e) => {
            if (!selectedOverflowGuild) return;
            await run(e.currentTarget, () => ownerApi("/datacentre/overflow", { method: "POST", body: { guild: selectedOverflowGuild } }), "Added as an overflow server.");
            selectedOverflowGuild = null;
            d = await ownerApi("/datacentre"); draw();
          } }, "Add overflow server")) : null),
      h("div", { class: "grid g2", style: "margin-top:16px" },
        h("div", { class: "card" }, h("h3", null, "Local databases"), h("p", { class: "sub" }, "Integrity and size of this process's SQLite files."),
          d.databases.length ? h("div", { class: "list" }, d.databases.map((db) => h("div", null,
            h("span", { class: "badge " + (db.problem ? "red" : "") }, db.exists ? (db.problem ? "error" : "ok") : "empty"),
            h("div", null, h("div", null, h("b", null, db.name)),
              h("small", { class: "muted" }, db.problem ? db.problem : (db.exists ? `${db.size_kb} KB · ${db.tables || 0} tables` : "Not created yet")))))) : h("div", { class: "empty" }, "No databases found.")),
        h("div", { class: "card" }, h("h3", null, "Timing"), h("p", { class: "sub" }, "Sync cycle schedule."),
          h("div", { class: "list" },
            h("div", null, h("div", null, "Last cycle"), h("small", { class: "muted" }, msAgo(d.last_cycle_at))),
            h("div", null, h("div", null, "Last healthy"), h("small", { class: "muted" }, msAgo(d.last_ok_at))),
            h("div", null, h("div", null, "Next cycle"), h("small", { class: "muted" }, msAgo(d.next_at)))))),
      h("div", { class: "card", style: "margin-top:16px" }, h("h3", null, "Recent snapshots"), h("p", { class: "sub" }, "Most recent snapshot per tracked server."),
        d.snapshots.length ? h("div", { class: "list" }, d.snapshots.map((s) => h("div", null,
          h("div", null, h("b", null, s.guild), h("small", { class: "muted" }, s.rows != null ? `${num(s.rows)} rows` : "")),
          h("small", { class: "muted right" }, fmt(s.at))))) : h("div", { class: "empty" }, "No snapshots recorded in this session yet.")));
  }
  draw();
  return page;
}

async function pageOwnerCommands() {
  const d = await ownerApi("/commands");
  return h("div", null,
    head("Owner Commands", "Every command that only the bot owner can use, pulled from the live command registry (nothing here is invented)."),
    d.commands.length ? h("div", { class: "card" }, h("div", { class: "list" }, d.commands.map((c) => h("div", null,
      h("div", { style: "flex:1;min-width:0" }, h("div", { class: "row" }, h("b", null, c.name), h("span", { class: "badge" }, c.kind),
        !c.available && h("span", { class: "badge red" }, "disabled")),
        c.description && h("div", { class: "muted" }, c.description), h("code", null, c.usage))))))
      : h("div", { class: "card empty" }, "No owner-only commands found."));
}

/* ---------------- mobile nav touch ---------------- */
document.addEventListener("click", (e) => {
  if (document.body.classList.contains("nav-open") && !e.target.closest(".side,.top button")) closeNav();
});
let swipeX = null;
document.addEventListener("touchstart", (e) => { swipeX = document.body.classList.contains("nav-open") ? e.touches[0].clientX : null; }, { passive: true });
document.addEventListener("touchend", (e) => { if (swipeX != null && swipeX - e.changedTouches[0].clientX > 60) closeNav(); swipeX = null; }, { passive: true });

/* ---------------- start ---------------- */
(async function init() {
  try {
    const res = await fetch("/dashboard/api/me", { credentials: "same-origin" });
    if (!res.ok) return showLogin();
    const me = await res.json();
    S.me = me.user; S.me.is_owner = !!me.is_owner; S.csrf = me.csrf; S.guilds = me.guilds;
    if (location.search) history.replaceState(null, "", "/dashboard" + location.hash);
    route();
  } catch (e) { showLogin(); }
})();
