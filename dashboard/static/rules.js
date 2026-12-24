"use strict";
/* Rules & Guidelines page. Loaded after app.js and uses its helpers. */
async function pageRules(gid) {
  const url = `/guilds/${gid}/rules`;
  let d = await api(url), draft;
  const page = h("div");
  const reset = () => { draft = { enabled: d.enabled, channel: d.channel, rules: d.rules.map((r) => ({ ...r })) }; };
  const preview = h("div", { style: "border-left:4px solid #5865f2;border-radius:6px;background:#2b2d31;color:#dbdee1;padding:12px 14px;white-space:pre-wrap;overflow-wrap:anywhere;font-size:14px" });

  function drawPreview() {
    preview.replaceChildren(
      h("b", { style: "font-size:16px" }, d.title),
      ...draft.rules.map((r, i) => h("div", { style: "margin-top:12px" }, h("b", null, `${i + 1}. ${r.title}`), h("div", null, r.text))),
      h("div", { style: "margin-top:12px" }, d.notice.split("**").map((part, i) => (i % 2 ? h("b", null, part) : part))));
  }

  function ruleCard(rule, i) {
    const edit = (key) => (e) => { rule[key] = e.target.value; drawPreview(); };
    return h("div", { style: "margin-bottom:14px" },
      h("div", { class: "row sp" }, h("b", null, `Rule ${i + 1}`),
        h("button", { class: "btn ghost sm", onclick: () => { draft.rules.splice(i, 1); draw(); } }, "Delete")),
      h("input", { type: "text", value: rule.title, maxlength: 100, placeholder: "Title", "aria-label": `Rule ${i + 1} title`, style: "width:100%;margin:6px 0", oninput: edit("title") }),
      h("textarea", { rows: 3, maxlength: 500, placeholder: "Description", "aria-label": `Rule ${i + 1} description`, style: "width:100%;resize:vertical", oninput: edit("text") }, rule.text));
  }

  function draw() {
    const saveBtn = h("button", { class: "btn red", onclick: () => run(saveBtn, () => api(url, { method: "POST", body: draft }), "Rules saved.")
      .then((r) => { if (r) { d = r; reset(); draw(); } }) }, "Save Changes");
    drawPreview();
    page.replaceChildren(
      head("Rules & Guidelines", "Post your server rules to a channel. Nothing changes until you save.", saveBtn),
      d.warning && h("div", { class: "note", style: "margin-bottom:16px" }, d.warning),
      h("div", { class: "card", style: "margin-bottom:16px" },
        opt("Enable Rules Channel", "Off by default.", toggle(draft.enabled, (v) => { draft.enabled = v; })),
        field("Rules channel", chSelect(d.channels, draft.channel, (v) => { draft.channel = v; }, "Choose a channel"))),
      h("div", { class: "grid g2" },
        h("div", { class: "card" }, h("h3", null, "Rules"),
          draft.rules.map(ruleCard),
          h("button", { class: "btn ghost", disabled: draft.rules.length >= d.max_rules, onclick: () => { draft.rules.push({ title: "", text: "" }); draw(); } }, "Add rule")),
        h("div", { class: "card" }, h("h3", null, "Discord preview"), preview)));
  }

  reset();
  draw();
  return page;
}

GUILD_PAGES.splice(GUILD_PAGES.findIndex((p) => p[0] === "audit-log"), 0,
  ["rules", "Rules & Guidelines", "list", pageRules]);
