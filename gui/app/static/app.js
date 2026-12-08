"use strict";
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const api = async (url, opts = {}) => {
  const r = await fetch(url, opts);
  if (r.status === 401) { location.href = "/login"; throw new Error("session expired"); }
  if (!r.ok) { let m = await r.text(); try { m = JSON.parse(m).detail || m; } catch {} throw new Error(m); }
  return (r.headers.get("content-type") || "").includes("json") ? r.json() : r.text();
};
const post = (url, body) => api(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
const fmtSize = n => n < 1024 ? n + " B" : n < 1 << 20 ? (n / 1024).toFixed(1) + " KB" : n < 1 << 30 ? (n / 1048576).toFixed(1) + " MB" : (n / 1073741824).toFixed(2) + " GB";
const fmtTime = t => t ? new Date(t * 1000).toLocaleString("en-GB") : "";
const toast = (msg, err) => { const s = $("#status"); s.textContent = msg; s.style.color = err ? "var(--err)" : ""; };

let MODULES = [], DATA_ROOT = "/data", HOME = "/data", ROOTS = [], ME = {};
const modById = id => MODULES.find(m => m.id === id);
const inputsOf = m => m.items.filter(i => i.is_input);
const outputsOf = m => m.items.filter(i => i.is_output);
const paramsOf = m => m.items.filter(i => i.kind === "parameter");
const localImage = img => /^(onair|rcasc2)\//.test(img) || img.endsWith(":local");
const imageNote = m => m.image_present ? "" : localImage(m.image)
  ? "image not built yet: run ./install.sh (see the README for options)"
  : "image not available locally: it will be pulled at the first run";

// ── tabs ──
$$("#tabs button").forEach(b => b.onclick = () => showTab(b.dataset.tab));
function showTab(t) {
  $$("#tabs button").forEach(b => b.classList.toggle("active", b.dataset.tab === t));
  $$(".tab").forEach(s => s.classList.toggle("active", s.id === "tab-" + t));
  if (t === "data") fsOpen(fsCwd || HOME);
  if (t === "jobs") loadJobs();
  if (t === "users") loadUsers();
}

// ── path picker ──
const picker = { el: $("#picker"), cwd: null, sel: null, mode: "dir", resolve: null };
async function pickPath(mode, start) {
  picker.mode = mode; picker.sel = null;
  $("#picker-title").textContent = mode === "dir" ? "Choose a folder" : "Choose a file";
  $("#picker-choose").textContent = mode === "dir" ? "Use this folder" : "Use the selected file";
  let s = start || HOME;
  if (mode === "file" && start) s = s.replace(/\/[^/]*$/, "") || HOME;
  await pickerOpen(s).catch(() => pickerOpen(HOME));
  picker.el.showModal();
  return new Promise(res => picker.resolve = res);
}
async function pickerOpen(path) {
  const d = await api("/api/fs?path=" + encodeURIComponent(path));
  picker.cwd = d.path; picker.sel = null;
  $("#picker-path").textContent = d.path;
  $("#picker-up").disabled = !d.parent;
  $("#picker-up").onclick = () => pickerOpen(d.parent);
  const list = $("#picker-list"); list.innerHTML = "";
  for (const e of d.entries) {
    if (picker.mode === "dir" && !e.dir) continue;
    const div = document.createElement("div");
    div.textContent = (e.dir ? "📁 " : "📄 ") + e.name;
    div.onclick = () => { $$("div", list).forEach(x => x.classList.remove("sel")); div.classList.add("sel"); picker.sel = e; };
    div.ondblclick = () => e.dir ? pickerOpen(e.path) : pickerDone(e.path);
    list.append(div);
  }
}
function pickerDone(v) { picker.el.close(); picker.resolve?.(v); picker.resolve = null; }
$("#picker-cancel").onclick = () => pickerDone(null);
$("#picker-choose").onclick = () => {
  if (picker.mode === "dir") pickerDone(picker.sel?.dir ? picker.sel.path : picker.cwd);
  else if (picker.sel && !picker.sel.dir) pickerDone(picker.sel.path);
};

// ── form builder (shared by module page and workflow inspector) ──
function fieldHtml(it, value, opts = {}) {
  const id = "f_" + (opts.prefix || "") + it.name;
  const tags = [it.kind === "directory" ? "folder" : it.kind === "file" ? "file" : it.kind === "output" ? (it.multiple ? "files" : "file") : "",
    it.optional ? "optional" : ""]
    .filter(Boolean).map(t => `<span class="tag">${t}</span>`).join("");
  let ctrl;
  if (it.kind === "output") ctrl = `<div class="mono help">${esc(it.directory)}/${esc(it.path || it.pattern || it.regex)}${it.multiple ? " (collection)" : ""}</div>`;
  else if (opts.linked) ctrl = `<div class="linked">← connected to <b>${esc(opts.linked)}</b></div>
      ${opts.needSub ? `<input data-sub="${esc(it.name)}" placeholder="file inside the connected folder (e.g. normal_barcodes.txt)" value="${esc(opts.subpath || "")}">` : ""}`;
  else if (it.kind === "parameter" && it.values.length)
    ctrl = `<select id="${id}" data-name="${esc(it.name)}">${it.values.map(v =>
      `<option ${String(value ?? it.default) === v ? "selected" : ""}>${esc(v)}</option>`).join("")}</select>`;
  else if (it.kind === "parameter")
    ctrl = `<input id="${id}" data-name="${esc(it.name)}" value="${esc(value ?? it.default ?? "")}" placeholder="${it.optional ? "empty = not used" : ""}">`;
  else
    ctrl = `<div class="path-input"><input id="${id}" data-name="${esc(it.name)}" class="mono" value="${esc(value ?? "")}"
      placeholder="${it.is_output ? "automatic if empty" : it.optional ? "empty = not used" : "path"}">
      <button class="ghost" data-pick="${it.kind === "file" ? "file" : "dir"}" data-for="${id}">Browse</button></div>`;
  return `<div class="field"><label for="${id}">${esc(it.name)}${tags}</label>${ctrl}
    ${it.description ? `<div class="help">${esc(it.description)}</div>` : ""}</div>`;
}
function bindPickers(root) {
  $$("[data-pick]", root).forEach(b => b.onclick = async () => {
    const inp = $("#" + b.dataset.for);
    const v = await pickPath(b.dataset.pick, inp.value);
    if (v) { inp.value = v; inp.dispatchEvent(new Event("change", { bubbles: true })); }
  });
}
const collectValues = root => Object.fromEntries($$("[data-name]", root).map(i => [i.dataset.name, i.value.trim()]));

// ── module catalog ──
async function loadModules() {
  MODULES = await api("/api/modules");
  renderModuleList(); renderPalette();
}
function grouped(filter = "") {
  const g = {};
  for (const m of MODULES) {
    if (filter && !(m.name + " " + (m.description || "")).toLowerCase().includes(filter)) continue;
    (g[m.group_title] ||= []).push(m);
  }
  return g;
}
// module groups are collapsed until clicked; the open ones are remembered in this browser
const openGroups = list => { try { return new Set(JSON.parse(localStorage.getItem("onair-open-" + list) || "[]")); } catch { return new Set(); } };
function groupHtml(list, g, count, inner, forceOpen, label = g) {
  const open = forceOpen || openGroups(list).has(g);
  return `<details class="group" data-group="${esc(g)}" ${open ? "open" : ""}>
    <summary class="group-title">${esc(label)} <span class="count">${count}</span></summary>${inner}</details>`;
}
function rememberGroups(root, list) {
  $$("details.group", root).forEach(d => d.ontoggle = () => {
    if ($("#module-search").value && list === "modules") return;      // opened by a search: not a choice
    const s = openGroups(list); d.open ? s.add(d.dataset.group) : s.delete(d.dataset.group);
    try { localStorage.setItem("onair-open-" + list, JSON.stringify([...s])); } catch {}
  });
}
// groups that share a "parent" (e.g. CAR-NGS) are nested in one collapsible collection
function nestedHtml(list, f, modHtml) {
  const parents = {}, top = [];
  for (const [g, ms] of Object.entries(grouped(f))) {
    const p = ms[0].group_parent || "";
    if (!p) { top.push([g, ms]); continue; }
    if (!parents[p]) { parents[p] = []; top.push([p, null]); }
    parents[p].push([g, ms]);
  }
  return top.map(([g, ms]) => ms
    ? groupHtml(list, g, ms.length, modHtml(ms), !!f)
    : groupHtml(list, g, parents[g].reduce((n, [, m]) => n + m.length, 0),
        `<div class="subgroups">${parents[g].map(([sg, sms]) => groupHtml(list, g + " / " + sg, sms.length, modHtml(sms), !!f, sg)).join("")}</div>`, !!f)
  ).join("");
}
function renderModuleList() {
  const f = $("#module-search").value.toLowerCase();
  $("#module-list").innerHTML = nestedHtml("modules", f, ms => ms.map(m => `<div class="mod" data-id="${esc(m.id)}"
      title="${m.image_present ? "image available" : imageNote(m)}">
      <span class="dot ${m.image_present ? "" : "missing"}"></span>${esc(m.name)}</div>`).join(""));
  $$("#module-list .mod").forEach(d => d.onclick = () => showModule(d.dataset.id));
  rememberGroups($("#module-list"), "modules");
}
$("#module-search").oninput = renderModuleList;
$("#bala-upload").onchange = async e => {
  const fd = new FormData(); fd.append("bala", e.target.files[0]);
  try { const r = await api("/api/modules", { method: "POST", body: fd }); await loadModules(); showModule(r.id); }
  catch (err) { toast(err.message, true); }
};
function showModule(id) {
  const m = modById(id);
  $$("#module-list .mod").forEach(d => d.classList.toggle("active", d.dataset.id === id));
  const el = $("#module-detail");
  if (m.error) { el.innerHTML = `<h2>${esc(m.name)}</h2><p class="warn">${esc(m.error)}</p>`; return; }
  const ins = m.items.filter(i => i.kind !== "parameter" && i.name !== "workdir" && !i.is_output);
  const outs = outputsOf(m);
  // simple view: only what must be filled in; defaults, optional items, outputs and technical details are folded
  const needed = i => !i.optional && !(i.kind === "parameter" && (i.default ?? "") !== "");
  const req = [...ins, ...paramsOf(m)].filter(needed), adv = [...ins, ...paramsOf(m)].filter(i => !needed(i));
  const fold = (title, n, body, open = false) => n ? `<details class="fold" ${open ? "open" : ""}><summary>${title} <span class="count">${n}</span></summary>${body}</details>` : "";
  el.innerHTML = `<h2>${esc(m.name)}</h2><p class="desc">${esc(m.description)}</p>
    ${m.image_present ? "" : `<div class="meta warn">${imageNote(m)}</div>`}
    ${req.map(i => fieldHtml(i)).join("") || '<div class="help">Nothing to fill in: the defaults are ready.</div>'}
    <div class="actions"><button class="primary" id="mod-run">▶ Run</button>
      <button class="ghost" id="mod-add-wf">Add to workflow</button>
      ${id.startsWith("mine/") || (ME.admin && id.startsWith("user/")) ? '<button class="ghost danger" id="mod-del">Delete module</button>' : ""}</div>
    ${fold("Advanced options", adv.length, adv.map(i => fieldHtml(i)).join(""))}
    ${fold("Outputs", outs.length, outs.map(i => fieldHtml(i)).join(""))}
    <details class="fold"><summary>Technical details</summary>
      <div class="meta"><span class="mono">${esc(m.image)}</span><span class="mono">${esc(m.script)}</span></div>
      ${m.warnings.length ? `<div class="meta warn">${m.warnings.map(esc).join(" · ")}</div>` : ""}</details>
    <details class="fold"><summary>Export front ends (Baryon)</summary>
    <div class="export"><select id="exp-lang">
        <option value="all">all languages</option><option value="python">Python</option><option value="r">R</option>
        <option value="bash">Bash</option><option value="nextflow">Nextflow</option><option value="streamflow">Streamflow (CWL)</option>
        <option value="galaxy">Galaxy</option></select>
      <label class="check"><input type="checkbox" id="exp-fn"> as functions (Python, R, Bash)</label>
      <button class="ghost" id="exp-go">Download</button></div>
    <div class="help">Scripts generated by Baryon from this module's .bala, ready to run outside the GUI.</div></details>`;
  bindPickers(el);
  $("#mod-run").onclick = async () => {
    try { const j = await post("/api/run", { module: id, values: collectValues(el) }); toast("Job started: " + j.id); showTab("jobs"); showJob(j.id); }
    catch (err) { toast(err.message, true); }
  };
  $("#exp-go").onclick = () => {
    location.href = `/api/modules/export?id=${encodeURIComponent(id)}&lang=${$("#exp-lang").value}&function=${$("#exp-fn").checked}`;
  };
  $("#mod-add-wf").onclick = () => { showTab("workflow"); addNode(id, 120 + Math.random() * 200, 80 + Math.random() * 200); };
  if ($("#mod-del")) $("#mod-del").onclick = async () => {
    if (!confirm(`Delete the module ${m.name}? This cannot be undone.`)) return;
    try { await api(`/api/modules?id=${encodeURIComponent(id)}`, { method: "DELETE" }); toast(`${m.name} deleted`);
      await loadModules(); $("#module-detail").innerHTML = ""; }
    catch (err) { toast(err.message, true); }
  };
}

// ── workflow editor ──
const editor = new Drawflow($("#drawflow"));
editor.reroute = true;
editor.start();
function nodeHtml(m, label) {
  return `<div class="node-box"><div class="node-head"><span>${esc(label || m.name)}</span><span class="st"></span></div>
    <div class="ports"><div class="ins">${inputsOf(m).map(i => `<span>${esc(i.name)}</span>`).join("")}</div>
    <div class="outs">${outputsOf(m).map(i => `<span>${esc(i.name)}</span>`).join("")}</div></div></div>`;
}
function addNode(moduleId, x, y, values = {}, subpaths = {}, label = "") {
  const m = modById(moduleId);
  if (!m) { toast("module not found: " + moduleId, true); return null; }
  return editor.addNode(m.name, inputsOf(m).length, outputsOf(m).length, x, y, "",
    { module: moduleId, values, subpaths, label: label || m.name }, nodeHtml(m, label));
}
function renderPalette() {
  $("#palette").innerHTML = nestedHtml("palette", "", ms => ms.filter(m => !m.error).map(m => `<div class="mod" draggable="true" data-id="${esc(m.id)}">
      <span class="dot ${m.image_present ? "" : "missing"}"></span>${esc(m.name)}</div>`).join(""));
  rememberGroups($("#palette"), "palette");
  $$("#palette .mod").forEach(d => {
    d.ondragstart = e => e.dataTransfer.setData("module", d.dataset.id);
    d.onclick = () => addNode(d.dataset.id, 80 + Math.random() * 300, 60 + Math.random() * 250);
  });
}
$("#drawflow").ondragover = e => e.preventDefault();
$("#drawflow").ondrop = e => {
  e.preventDefault();
  const id = e.dataTransfer.getData("module"); if (!id) return;
  const r = editor.precanvas.getBoundingClientRect();
  const z = editor.zoom;
  addNode(id, (e.clientX - r.left) / z, (e.clientY - r.top) / z);
};

function linkInfo(nodeId) {
  // which input ports of nodeId are connected, and to what
  const n = editor.getNodeFromId(nodeId), m = modById(n.data.module), res = {};
  inputsOf(m).forEach((it, k) => {
    const c = n.inputs["input_" + (k + 1)]?.connections?.[0];
    if (c) {
      const src = editor.getNodeFromId(c.node), sm = modById(src.data.module);
      const port = outputsOf(sm)[parseInt(c.input.split("_")[1]) - 1];
      res[it.name] = { node: c.node, port: port?.name, text: `${src.data.label}.${port?.name}`, folder: port?.kind === "directory" && it.kind === "file" };
    }
  });
  return res;
}
let inspected = null;
editor.on("nodeSelected", id => showInspector(id));
editor.on("nodeUnselected", () => { saveInspector(); inspected = null; $("#inspector").innerHTML = '<div class="empty">Select a node to set its parameters and paths.</div>'; });
editor.on("connectionCreated", c => {
  const out = outputsOf(modById(editor.getNodeFromId(c.output_id).data.module))[parseInt(c.output_class.split("_")[1]) - 1];
  const inp = inputsOf(modById(editor.getNodeFromId(c.input_id).data.module))[parseInt(c.input_class.split("_")[1]) - 1];
  const bad = out && inp && (
    (out.format && inp.format && out.format !== inp.format) ||
    (out.kind === "output" && out.multiple && inp.kind === "file"));
  if (bad) {
    editor.removeSingleConnection(c.output_id, c.input_id, c.output_class, c.input_class);
    toast(`Cannot connect ${out.name}${out.format ? " (" + out.format + ")" : ""}${out.multiple ? " [collection]" : ""} to ${inp.name}${inp.format ? " (" + inp.format + ")" : ""}`, true);
    return;
  }
  inspected && showInspector(inspected);
});
editor.on("connectionRemoved", () => inspected && showInspector(inspected));
editor.on("nodeRemoved", id => { if (String(inspected) === String(id)) inspected = null; });

function showInspector(id) {
  saveInspector();
  inspected = id;
  const n = editor.getNodeFromId(id), m = modById(n.data.module), links = linkInfo(id), el = $("#inspector");
  const v = n.data.values || {}, sp = n.data.subpaths || {};
  el.innerHTML = `<h3>${esc(m.name)}</h3><p class="help">${esc(m.description)}</p>
    <div class="field"><label>Etichetta</label><input id="node-label" value="${esc(n.data.label)}"></div>
    <div class="form-section">Inputs</div>
    ${inputsOf(m).map(i => fieldHtml(i, v[i.name], { prefix: "n_", linked: links[i.name]?.text, subpath: sp[i.name], needSub: links[i.name]?.folder })).join("") || "—"}
    <div class="form-section">Parameters</div>${paramsOf(m).map(i => fieldHtml(i, v[i.name], { prefix: "n_" })).join("") || "—"}
    <div class="form-section">Outputs</div>${outputsOf(m).map(i => fieldHtml(i, v[i.name], { prefix: "n_" })).join("") || "—"}`;
  bindPickers(el);
  el.oninput = el.onchange = () => saveInspector();
}
function saveInspector() {
  if (!inspected) return;
  const n = editor.getNodeFromId(inspected); if (!n) return;
  const el = $("#inspector");
  const values = collectValues(el);
  const subpaths = Object.fromEntries($$("[data-sub]", el).map(i => [i.dataset.sub, i.value.trim()]));
  const label = $("#node-label", el)?.value || n.data.label;
  editor.updateNodeDataFromId(inspected, { ...n.data, values, subpaths, label });
  const head = $(`#node-${inspected} .node-head span`); if (head) head.textContent = label;
}

function exportWorkflow() {
  saveInspector();
  const data = editor.export().drawflow.Home.data, nodes = [], edges = [];
  for (const [id, n] of Object.entries(data)) {
    const m = modById(n.data.module);
    nodes.push({ id: "n" + id, module: n.data.module, label: n.data.label, values: n.data.values || {}, x: n.pos_x, y: n.pos_y });
    inputsOf(m).forEach((it, k) => {
      for (const c of n.inputs["input_" + (k + 1)]?.connections || []) {
        const sm = modById(data[c.node].data.module);
        edges.push({ from: "n" + c.node, from_port: outputsOf(sm)[parseInt(c.input.split("_")[1]) - 1].name,
          to: "n" + id, to_port: it.name, subpath: (n.data.subpaths || {})[it.name] || "" });
      }
    });
  }
  return { name: $("#wf-name").value.trim() || "workflow", nodes, edges };
}
function importWorkflow(wf) {
  editor.clear(); inspected = null;
  $("#wf-name").value = wf.name || "workflow";
  const map = {};
  wf.nodes.forEach((n, k) => {
    const sub = Object.fromEntries((wf.edges || []).filter(e => e.to === n.id).map(e => [e.to_port, e.subpath || ""]));
    map[n.id] = addNode(n.module, n.x ?? 60 + k * 320, n.y ?? 120, n.values || {}, sub, n.label);
  });
  for (const e of wf.edges || []) {
    const fm = modById(wf.nodes.find(n => n.id === e.from).module), tm = modById(wf.nodes.find(n => n.id === e.to).module);
    const oi = outputsOf(fm).findIndex(i => i.name === e.from_port) + 1, ii = inputsOf(tm).findIndex(i => i.name === e.to_port) + 1;
    if (oi && ii && map[e.from] && map[e.to]) editor.addConnection(map[e.from], map[e.to], "output_" + oi, "input_" + ii);
  }
  fitView();
}
function fitView() {
  // zoom so that all nodes fit in the canvas
  const nodes = Object.values(editor.export().drawflow.Home.data);
  if (!nodes.length) return;
  const w = Math.max(...nodes.map(n => n.pos_x)) + 300, h = Math.max(...nodes.map(n => n.pos_y)) + 200;
  const box = $("#drawflow").getBoundingClientRect();
  editor.zoom = Math.max(0.3, Math.min(1, box.width / w, box.height / h));
  editor.canvas_x = 0; editor.canvas_y = 0;
  editor.zoom_refresh();
}
async function loadWorkflowList() {
  const l = await api("/api/workflows");
  $("#wf-load").innerHTML = '<option value="">Load workflow…</option>' +
    l.map(w => `<option value="${w.kind}/${esc(w.file)}">${w.kind === "example" ? "Example: " : ""}${esc(w.name)}</option>`).join("");
}
$("#wf-load").onchange = async e => {
  if (!e.target.value) return;
  try { importWorkflow(await api("/api/workflows/" + e.target.value)); } catch (err) { toast(err.message, true); }
  e.target.value = "";
};
$("#wf-exp-lang").onchange = async e => {
  const lang = e.target.value; e.target.value = "";
  if (!lang) return;
  const wf = exportWorkflow();
  if (!wf.nodes.length) return toast("The workflow is empty", true);
  const r = await fetch(`/api/workflows/export?lang=${lang}`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(wf) });
  if (!r.ok) return toast(await r.text(), true);
  const url = URL.createObjectURL(await r.blob()), a = document.createElement("a");
  a.href = url; a.download = `${wf.name}_${lang}.zip`; a.click(); URL.revokeObjectURL(url);
};
// ── batch ──
let batchRows = null;
const phOf = wf => [...new Set(JSON.stringify(wf.nodes.map(n => n.values)).match(/\{(\w+)\}/g) || [])].map(x => x.slice(1, -1));
function showBatchRows(rows) {
  batchRows = rows;
  const cols = [...new Set(rows.flatMap(r => Object.keys(r)))];
  const need = phOf(exportWorkflow()), missing = need.filter(c => !cols.includes(c));
  $("#batch-preview").innerHTML = `<div class="help">${rows.length} samples${missing.length ? ` · <span class="warn">missing columns: ${missing.map(esc).join(", ")}</span>` : ""}</div>
    <table><thead><tr>${cols.map(c => `<th>${esc(c)}</th>`).join("")}</tr></thead><tbody>
    ${rows.slice(0, 200).map(r => `<tr>${cols.map(c => `<td>${esc(r[c] ?? "")}</td>`).join("")}</tr>`).join("")}</tbody></table>`;
  $("#batch-go").disabled = !rows.length || missing.length > 0;
}
$("#wf-batch").onclick = () => {
  const wf = exportWorkflow();
  if (!wf.nodes.length) return toast("The workflow is empty", true);
  $("#batch-ph").textContent = phOf(wf).join(", ") || "none yet";
  $("#batch-preview").innerHTML = ""; $("#batch-go").disabled = true; batchRows = null;
  $("#batch-dialog").showModal();
};
$("#batch-cancel").onclick = () => $("#batch-dialog").close();
$("#batch-folder-pick").onclick = async () => { const v = await pickPath("dir", $("#batch-folder").value); if (v) $("#batch-folder").value = v; };
$("#batch-scan").onclick = async () => {
  try { showBatchRows((await post("/api/batch/scan", { folder: $("#batch-folder").value, regex: $("#batch-regex").value, recursive: $("#batch-recursive").checked })).rows); }
  catch (err) { $("#batch-preview").innerHTML = `<span class="warn">${esc(err.message)}</span>`; }
};
$("#batch-parse").onclick = async () => {
  try { showBatchRows((await post("/api/batch/sheet", { text: $("#batch-sheet").value })).rows); }
  catch (err) { $("#batch-preview").innerHTML = `<span class="warn">${esc(err.message)}</span>`; }
};
$("#batch-go").onclick = async () => {
  try {
    const r = await post("/api/batch/run", { workflow: exportWorkflow(), rows: batchRows, parallel: parseInt($("#batch-par").value) || 1 });
    $("#batch-dialog").close(); toast("Batch started: " + r.id); showTab("jobs"); showBatch(r.id);
  } catch (err) { $("#batch-preview").insertAdjacentHTML("afterbegin", `<div class="warn">${esc(err.message)}</div>`); }
};

$("#wf-new").onclick = () => { editor.clear(); inspected = null; $("#wf-name").value = "new_workflow"; };
$("#wf-save").onclick = async () => { await post("/api/workflows/save", exportWorkflow()); toast("Workflow saved"); loadWorkflowList(); };
$("#wf-run").onclick = async () => {
  const wf = exportWorkflow();
  if (!wf.nodes.length) return toast("The workflow is empty", true);
  try { const j = await post("/api/workflows/run", wf); wfJob = j.id; toast("Workflow started: " + j.id); pollWfStatus(); }
  catch (err) { toast(err.message, true); }
};
let wfJob = null;
async function pollWfStatus() {
  if (!wfJob) return;
  const j = await api("/api/jobs/" + wfJob).catch(() => null);
  if (!j) return;
  for (const n of j.nodes) {
    const st = $(`#node-${n.id.slice(1)} .node-head .st`);
    if (st) { st.textContent = n.status; st.className = "st " + n.status; }
  }
  if (["running", "queued"].includes(j.status)) setTimeout(pollWfStatus, 2000);
  else toast(`Workflow ${j.id}: ${j.status}`, j.status !== "done");
}

// ── data browser ──
let fsCwd = null;
async function fsOpen(path) {
  const d = await api("/api/fs?path=" + encodeURIComponent(path)).catch(e => { toast(e.message, true); return null; });
  if (!d) return;
  fsCwd = d.path;
  const root = [...ROOTS].sort((a, b) => b.path.length - a.path.length).find(r => d.path === r.path || d.path.startsWith(r.path + "/")) || { name: "data", path: DATA_ROOT };
  const rel = d.path.slice(root.path.length).split("/").filter(Boolean);
  $("#fs-roots").innerHTML = ROOTS.map(r => `<button class="ghost ${r.path === root.path ? "active" : ""}" data-p="${esc(r.path)}">${esc(r.name)}</button>`).join("");
  $$("#fs-roots button").forEach(b => b.onclick = () => fsOpen(b.dataset.p));
  $("#crumbs").innerHTML = `<a data-p="${esc(root.path)}">${esc(root.name)}</a>` + rel.map((p, k) =>
    `<span>/</span><a data-p="${esc(root.path + "/" + rel.slice(0, k + 1).join("/"))}">${esc(p)}</a>`).join("");
  ["#fs-mkdir", "#fs-up-files", "#fs-up-dir", "#fs-import"].forEach(sel => { const el = $(sel); (el.closest("label") || el).classList.toggle("hidden", !d.writable); });
  $$("#crumbs a").forEach(a => a.onclick = () => fsOpen(a.dataset.p));
  $("#fs-body").innerHTML = (d.parent ? `<tr><td><a data-open="${esc(d.parent)}">⬑ ..</a></td><td></td><td></td><td></td></tr>` : "") +
    d.entries.map(e => `<tr><td>${e.dir ? `<a data-open="${esc(e.path)}">📁 ${esc(e.name)}</a>` :
      /\.(html?|png|jpe?g|svg|pdf|txt|tsv|csv|log)$/i.test(e.name) ? `<a href="/api/fs/view?path=${encodeURIComponent(e.path)}" target="_blank">📄 ${esc(e.name)}</a>` : "📄 " + esc(e.name)}</td>
      <td>${e.dir ? "" : fmtSize(e.size)}</td><td>${fmtTime(e.mtime)}</td>
      <td style="white-space:nowrap"><a href="/api/fs/download?path=${encodeURIComponent(e.path)}">download</a>
        ${d.writable ? ` · <a data-del="${esc(e.path)}" data-name="${esc(e.name)}" class="warn">delete</a>` : ""}</td></tr>`).join("") ||
    '<tr><td colspan="4" class="empty">Empty folder. Upload files or folders with the buttons above.</td></tr>';
  $$("#fs-body [data-open]").forEach(a => a.onclick = () => fsOpen(a.dataset.open));
  $$("#fs-body [data-del]").forEach(a => a.onclick = async () => {
    if (!confirm(`Delete ${a.dataset.name}? This cannot be undone.`)) return;
    const fd = new FormData(); fd.append("path", a.dataset.del);
    try { await api("/api/fs/delete", { method: "POST", body: fd }); toast("Deleted " + a.dataset.name); refreshQuota(); }
    catch (err) { toast(err.message, true); }
    fsOpen(fsCwd);
  });
  loadImports();
}
$("#fs-mkdir").onclick = async () => {
  const name = prompt("Name of the new folder"); if (!name) return;
  const fd = new FormData(); fd.append("path", fsCwd + "/" + name);
  await api("/api/fs/mkdir", { method: "POST", body: fd }); fsOpen(fsCwd);
};
// Resumable upload: each file goes in 64 MB pieces; uploading the same file again resumes it.
const CHUNK = 64 << 20;
async function upload(files, withPaths) {
  if (!files.length) return;
  const bar = $("#upload-progress"), total = [...files].reduce((n, f) => n + f.size, 0), dest = fsCwd;
  let sent = 0;
  bar.classList.remove("hidden");
  const show = name => { const p = total ? sent / total * 100 : 100; $("div", bar).style.width = p + "%";
    $("span", bar).textContent = `Uploading ${files.length} file(s) · ${fmtSize(sent)} of ${fmtSize(total)} · ${name}`; };
  try {
    for (const f of files) {
      const rel = withPaths ? f.webkitRelativePath : f.name;
      let st = await post("/api/upload/init", { dest, relpath: rel, size: f.size });
      let off = st.offset; sent += off; show(rel);
      while (!st.done && off < f.size) {
        const r = await fetch(`/api/upload/${st.id}?offset=${off}`, { method: "PUT", body: f.slice(off, off + CHUNK) });
        if (r.status === 409) { const o = JSON.parse(JSON.parse(await r.text()).detail).offset; sent += o - off; off = o; continue; }
        if (!r.ok) { let m = await r.text(); try { m = JSON.parse(m).detail; } catch {} throw new Error(m); }
        const res = await r.json(); sent += res.offset - off; off = res.offset; st.done = res.done; show(rel);
      }
      if (f.size === 0 && !st.done) await fetch(`/api/upload/${st.id}?offset=0`, { method: "PUT", body: new Blob([]) });
    }
    toast(`${files.length} file(s) uploaded`);
  } catch (err) { toast("Upload stopped: " + err.message + " — upload the same file again to resume", true); }
  bar.classList.add("hidden"); fsOpen(dest); refreshQuota();
}
$("#fs-import").onclick = async () => {
  const url = prompt("Link to import (http, https or ftp). The server downloads it into this folder:");
  if (!url) return;
  try { await post("/api/fs/import", { dest: fsCwd, url }); toast("Import started"); loadImports(); }
  catch (err) { toast(err.message, true); }
};
let importsTimer = null;
async function loadImports() {
  clearTimeout(importsTimer);
  const list = await api("/api/fs/imports").catch(() => []);
  $("#imports").innerHTML = list.length ? '<div class="form-section">Imports from URL</div>' + list.slice(0, 10).map(i =>
    `<div class="imp"><span class="pill ${i.status === "downloading" ? "running" : i.status}">${i.status}</span>
      <span class="mono">${esc(i.url)}</span> → ${esc(i.target.split("/").pop())} · ${fmtSize(i.bytes)} ${i.error ? `<span class="warn">${esc(i.error)}</span>` : ""}</div>`).join("") : "";
  if (list.some(i => i.status === "downloading")) importsTimer = setTimeout(() => { loadImports(); if ($("#tab-data").classList.contains("active")) fsOpen(fsCwd); }, 4000);
}
async function refreshQuota() {
  const i = await api("/api/info").catch(() => null); if (!i) return;
  $("#quota").textContent = i.admin ? "" : `${i.usage_gb} / ${i.quota_gb} GB`;
  $("#quota").classList.toggle("full", !i.admin && i.usage_gb >= i.quota_gb);
}
$("#fs-up-files").onchange = e => { upload(e.target.files, false); e.target.value = ""; };
$("#fs-up-dir").onchange = e => { upload(e.target.files, true); e.target.value = ""; };

// ── jobs ──
let jobShown = null, nodeShown = null, logOffset = 0, jobTimer = null, nodePinned = false;
async function loadBatches() {
  const bs = await api("/api/batches");
  $("#batch-list").innerHTML = bs.map(b => `<div class="job ${b.id === batchShown ? "active" : ""}" data-batch="${b.id}">
    <div class="name">${esc(b.name)} <span class="pill ${b.status}">${b.status}</span></div>
    <div class="when">${b.counts.done || 0}/${b.n} done${b.counts.error ? ` · ${b.counts.error} failed` : ""}${b.counts.running ? ` · ${b.counts.running} running` : ""} · ${fmtTime(b.created)}</div></div>`).join("")
    || '<div class="help" style="padding:6px">No batches.</div>';
  $$("#batch-list .job").forEach(d => d.onclick = () => showBatch(d.dataset.batch));
}
let batchShown = null, batchTimer = null;
async function showBatch(id) {
  batchShown = id; jobShown = null; clearTimeout(batchTimer); clearTimeout(jobTimer);
  const b = await api("/api/batches/" + id);
  const c = b.counts;
  $("#job-detail").innerHTML = `<h2>${esc(b.name)} <span class="pill ${b.status}">${b.status}</span></h2>
    <div class="meta"><span>${b.rows.length} samples · ${b.parallel} in parallel</span><span>${c.done || 0} done · ${c.running || 0} running · ${c.waiting || 0} waiting · ${c.error || 0} failed</span>
      <span class="mono">${esc(b.run_root)}</span></div>
    <div class="actions" style="margin:0 0 10px"><button class="danger" id="batch-stop" ${b.status === "running" ? "" : "disabled"}>Cancel</button>
      <button class="ghost" id="batch-retry" ${b.status !== "running" && (c.error || c.cancelled || c.interrupted) ? "" : "disabled"}>Retry failed</button>
      <button class="ghost" id="batch-open">Open results folder</button></div>
    <table class="batch-rows"><thead><tr><th>Sample</th><th>Status</th><th>Attempts</th><th>Job</th><th></th></tr></thead><tbody>
    ${b.rows.map(r => `<tr><td><b>${esc(r.sample)}</b></td><td><span class="pill ${r.status}">${r.status}</span></td><td>${r.attempts}</td>
      <td>${r.job ? `<a data-job="${r.job}">${r.job}</a>` : ""}</td><td class="warn">${esc(r.error || "")}</td></tr>`).join("")}</tbody></table>`;
  $("#batch-stop").onclick = () => post(`/api/batches/${id}/cancel`, {}).then(() => showBatch(id));
  $("#batch-retry").onclick = () => post(`/api/batches/${id}/retry`, {}).then(() => showBatch(id)).catch(e => toast(e.message, true));
  $("#batch-open").onclick = () => { showTab("data"); fsOpen(b.run_root); };
  $$("#job-detail [data-job]").forEach(a => a.onclick = () => { batchShown = null; showJob(a.dataset.job); });
  loadBatches();
  if (b.status === "running" && batchShown === id) batchTimer = setTimeout(() => showBatch(id), 3000);
}
async function loadJobs() {
  loadBatches();
  const jobs = await api("/api/jobs");
  const running = jobs.filter(j => ["running", "queued"].includes(j.status)).length;
  $("#running-badge").textContent = running; $("#running-badge").classList.toggle("hidden", !running);
  $("#job-list").innerHTML = jobs.map(j => `<div class="job ${j.id === jobShown ? "active" : ""}" data-id="${j.id}">
    <div class="name">${esc(j.name)} <span class="pill ${j.status}">${j.status}${j.queue_position ? " #" + j.queue_position : ""}</span></div>
    <div class="when">${j.kind === "workflow" ? "workflow · " : ""}${fmtTime(j.created)} · ${j.id}</div></div>`).join("") || '<div class="empty">No jobs yet.</div>';
  $$("#job-list .job").forEach(d => d.onclick = () => showJob(d.dataset.id));
}
function selectNode(id) { nodeShown = id; logOffset = 0; const pre = $("#job-detail pre.log"); if (pre) pre.textContent = ""; }
async function showJob(id) {
  batchShown = null; clearTimeout(batchTimer);
  if (jobShown !== id) { jobShown = id; nodeShown = null; nodePinned = false; logOffset = 0; $("#job-detail").innerHTML = ""; }
  clearTimeout(jobTimer);
  const j = await api("/api/jobs/" + id);
  const el = $("#job-detail");
  if (!$("pre.log", el)) {
    el.innerHTML = `<h2>${esc(j.name)}</h2><div class="meta"><span id="job-status"></span><span class="mono">${esc(j.run_dir)}</span></div>
      <div class="actions" style="margin:0 0 8px"><button class="danger" id="job-cancel">Cancel</button>
      <button class="ghost" id="job-open">Open results folder</button></div>
      <div class="steps" id="job-steps"></div><div class="help" id="log-title"></div><pre class="log"></pre>`;
    $("#job-cancel").onclick = () => post(`/api/jobs/${id}/cancel`, {});
    $("#job-open").onclick = () => { showTab("data"); fsOpen(j.run_dir); };
  }
  // default log: the running node, else the last one that started
  if (!nodePinned) {
    const cur = j.nodes.find(n => n.status === "running") || [...j.nodes].reverse().find(n => n.started) || j.nodes[0];
    if (cur && cur.id !== nodeShown) selectNode(cur.id);
  }
  $("#job-status").innerHTML = `<span class="pill ${j.status}">${j.status}</span>`;
  $("#job-cancel").disabled = !["running", "queued"].includes(j.status);
  $("#job-steps").innerHTML = j.nodes.map(n => `<div class="step ${n.id === nodeShown ? "sel" : ""}" data-node="${n.id}">
    <span class="pill ${n.status}">${n.status}</span><b>${esc(n.label)}</b>
    <span class="help">${n.started ? fmtTime(n.started) : ""}${n.ended ? " → " + fmtTime(n.ended) : ""}</span>
    <span class="outs">${Object.entries(n.outputs || {}).map(([k, p]) => `<a data-open="${esc(p)}">📁 ${esc(k)}</a>`).join("")}</span></div>`).join("");
  $$("#job-steps [data-open]").forEach(a => a.onclick = ev => { ev.stopPropagation(); showTab("data"); fsOpen(a.dataset.open); });
  $$("#job-steps .step").forEach(d => d.onclick = () => { nodePinned = true; selectNode(d.dataset.node); showJob(id); });
  const node = j.nodes.find(n => n.id === nodeShown);
  $("#log-title").textContent = node ? `Log: ${node.label} (click a step to see its log)` : "";
  if (nodeShown) {
    const chunk = await api(`/api/jobs/${id}/log?node=${nodeShown}&offset=${logOffset}`);
    if (chunk) {
      const pre = $("pre.log", el), atBottom = pre.scrollTop + pre.clientHeight >= pre.scrollHeight - 30;
      pre.textContent += chunk; logOffset += new Blob([chunk]).size;
      if (atBottom) pre.scrollTop = pre.scrollHeight;
    }
  }
  loadJobs();
  if (["running", "queued"].includes(j.status) && jobShown === id) jobTimer = setTimeout(() => showJob(id), 2000);
}

// ── users (admin) ──
async function loadUsers() {
  if (!ME.admin) return;
  const users = await api("/api/admin/users");
  const pending = users.filter(u => !u.is_active).length;
  $("#pending-badge").textContent = pending; $("#pending-badge").classList.toggle("hidden", !pending);
  if (!$("#tab-users").classList.contains("active")) return;
  $("#users-body").innerHTML = users.map(u => {
    const me = u.username === ME.user;
    return `<tr data-id="${u.id}">
    <td><b>${esc(u.username)}</b>${u.is_superuser ? ' <span class="tag">admin</span>' : ""}<div class="help">${esc(u.full_name)} · ${esc(u.email)}</div>
      <div class="help">${esc(u.note)} · requested ${fmtTime(u.created)}</div></td>
    <td><span class="pill ${u.is_active ? "done" : "queued"}">${u.is_active ? "active" : "pending"}</span>
      <div class="help">2FA ${u.totp_enabled ? "on" : "off"}</div></td>
    <td><select data-f="plan" ${me ? "disabled" : ""}><option ${u.plan === "free" ? "selected" : ""}>free</option><option ${u.plan === "premium" ? "selected" : ""}>premium</option></select></td>
    <td><input data-f="max_jobs" type="number" min="1" value="${u.max_jobs}"></td>
    <td><input data-f="priority" type="number" min="0" value="${u.priority}"></td>
    <td><input data-f="quota_gb" type="number" min="1" value="${u.quota_gb}"></td>
    <td class="${u.usage_gb >= u.quota_gb ? "warn" : ""}">${u.usage_gb} GB</td>
    <td class="help">${u.running} running<br>${u.queued} queued</td>
    <td style="white-space:nowrap">${me ? "" : `
      ${u.is_active ? `<button class="ghost" data-act="deactivate">Deactivate</button>` : `<button class="primary" data-act="approve">Approve</button>`}
      <button class="ghost" data-act="${u.is_superuser ? "unadmin" : "admin"}">${u.is_superuser ? "Remove admin" : "Make admin"}</button>
      ${u.totp_enabled ? `<button class="ghost" data-act="reset2fa" title="Lost phone: the user sets up the authenticator again at the next sign-in">Reset 2FA</button>` : ""}
      <button class="danger" data-act="delete">${u.is_active ? "Delete" : "Reject"}</button>`}</td></tr>`; }).join("");
  $$("#users-body tr").forEach(tr => {
    const id = tr.dataset.id, name = $("b", tr).textContent;
    $$("[data-f]", tr).forEach(inp => inp.onchange = async () => {
      try { await post("/api/admin/users/" + id, { [inp.dataset.f]: inp.value }); toast(`${name}: ${inp.dataset.f} updated`); loadUsers(); }
      catch (err) { toast(err.message, true); }
    });
    $$("[data-act]", tr).forEach(btn => btn.onclick = async () => {
      const act = btn.dataset.act;
      try {
        if (act === "delete") {
          if (!confirm(`Delete the account ${name}?`)) return;
          const wipe = confirm(`Also delete ALL the data of ${name} (uploads, results)? This cannot be undone.\n\nOK = delete data too, Cancel = keep the data on disk`);
          await api(`/api/admin/users/${id}?delete_data=${wipe}`, { method: "DELETE" });
          toast(`${name} deleted${wipe ? " with all data" : " (data kept on disk)"}`);
        } else {
          if (act === "reset2fa" && !confirm(`Reset the two-factor authentication of ${name}? They will set it up again at the next sign-in.`)) return;
          await post("/api/admin/users/" + id, { approve: { is_active: true }, deactivate: { is_active: false },
                                                admin: { is_superuser: true }, unadmin: { is_superuser: false },
                                                reset2fa: { reset_2fa: true } }[act]);
        }
        loadUsers();
      } catch (err) { toast(err.message, true); }
    });
  });
  const st = await api("/api/admin/settings");
  const labels = { free_max_jobs: "Free: analyses at the same time", free_quota_gb: "Free: storage quota (GB)",
    premium_max_jobs: "Premium: analyses at the same time", premium_priority: "Premium: queue priority",
    premium_quota_gb: "Premium: storage quota (GB)", max_running_jobs: "Server: analyses running at the same time" };
  $("#settings").innerHTML = Object.entries(labels).map(([k, l]) => `<label>${l}<input data-s="${k}" type="number" min="0" value="${st[k]}"></label>`).join("") +
    '<div class="help" style="grid-column:1/-1">Free/premium values are applied when a user is moved to that plan; each user can then be adjusted in the table.</div>';
  $$("#settings [data-s]").forEach(inp => inp.onchange = async () => {
    try { await post("/api/admin/settings", { [inp.dataset.s]: inp.value }); toast("Settings saved"); } catch (err) { toast(err.message, true); }
  });
  $("#terms-version").textContent = st.terms_version;
}
$("#terms-upload").onchange = async e => {
  const fd = new FormData(); fd.append("pdf", e.target.files[0]); e.target.value = "";
  try { const r = await api("/api/admin/terms", { method: "POST", body: fd }); toast("New terms published: " + r.version); loadUsers(); }
  catch (err) { toast(err.message, true); }
};
$("#terms-accept").onclick = async () => { await post("/api/me/accept-terms", {}); $("#terms-dialog").close(); };
$("#terms-logout").onclick = async () => { await fetch("/api/auth/logout", { method: "POST" }); location.href = "/login"; };
$("#btn-logout").onclick = async () => { await fetch("/api/auth/logout", { method: "POST" }); location.href = "/login"; };
$("#btn-password").onclick = () => { $("#pwd-msg").textContent = ""; $("#pwd-dialog").showModal(); };
$("#pwd-cancel").onclick = () => $("#pwd-dialog").close();
$("#pwd-form").onsubmit = async e => {
  e.preventDefault();
  try { await post("/api/me/password", { current: $("#pwd-cur").value, new: $("#pwd-new").value }); $("#pwd-dialog").close(); e.target.reset(); toast("Password updated"); }
  catch (err) { $("#pwd-msg").textContent = err.message.replace(/^.*reason":"([^"]+).*$/, "$1"); }
};

// ── boot ──
(async () => {
  try {
    const info = await api("/api/info");
    ME = info; DATA_ROOT = info.data_root; HOME = info.home;
    $("#plan").textContent = info.admin ? "admin" : info.plan; $("#plan").classList.toggle("premium", info.plan === "premium");
    refreshQuota();
    if (!info.terms_ok) { $("#terms-dialog").showModal(); $("#terms-dialog").oncancel = e => e.preventDefault(); }
    ROOTS = await api("/api/fs/roots");
    $("#whoami").textContent = info.user + (info.admin ? " (admin)" : "");
    $("#status").textContent = info.docker ? "" : "docker NOT reachable";
    $("#tab-btn-users").classList.toggle("hidden", !info.admin);
    $("#bala-upload-label").classList.remove("hidden");   // admins: shared catalog; users: their own "My modules"
    if (info.admin) { loadUsers(); setInterval(loadUsers, 15000); }
    await loadModules(); await loadWorkflowList(); loadJobs();
    setInterval(loadJobs, 5000);
  } catch (e) { toast("Startup error: " + e.message, true); }
})();
