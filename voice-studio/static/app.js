"use strict";
// ---------- helpers ----------
const $ = s => document.querySelector(s);
const clamp = (v, a, b) => Math.min(b, Math.max(a, v));
const newId = () => [...crypto.getRandomValues(new Uint8Array(6))].map(b => b.toString(16).padStart(2, "0")).join("");
const mmss = t => `${Math.floor(t / 60)}:${(t % 60).toFixed(1).padStart(4, "0")}`;

function h(tag, props = {}, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (v === undefined || v === null || v === false) continue;
    if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "style") el.style.cssText = v;
    else if (k in el && k !== "list") el[k] = v;
    else el.setAttribute(k, v);
  }
  el.append(...kids.flat().filter(x => x !== null && x !== undefined && x !== false));
  return el;
}
let toastTimer;
function toast(text) {
  $("#toast").textContent = text; $("#toast").classList.add("on");
  clearTimeout(toastTimer); toastTimer = setTimeout(() => $("#toast").classList.remove("on"), 6000);
}
async function api(path, method = "GET", body) {
  const form = body instanceof FormData;
  let r;
  try {
    r = await fetch("/api" + path, { method, body: form ? body : body && JSON.stringify(body), headers: body && !form ? { "Content-Type": "application/json" } : {} });
  } catch { throw Object.assign(Error("Voice Studio is not responding. Check your connection and that it is still running."), { offline: true }); }
  if (r.status === 401) { location.href = "/login"; throw Error("Please sign in again."); }
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw Error(Array.isArray(data.detail) ? data.detail.map(d => d.msg).join(". ") : data.detail || `Request failed (${r.status})`);
  return data;
}
async function follow(job, onProgress) {
  let misses = 0; // a locked phone drops its connection while the job carries on
  for (;;) {
    if (job.state === "done") return job.result;
    if (job.state === "failed") throw Error(job.message);
    onProgress?.(job);
    await new Promise(r => setTimeout(r, 400));
    try { job = await api("/jobs/" + job.id); misses = 0; } catch (e) { if (!e.offline || ++misses > 40) throw e; await new Promise(r => setTimeout(r, 1500)); }
  }
}
const guard = fn => async (...a) => { try { await fn(...a); } catch (e) { toast(e.message); } };

function ask({ title, text, value, ok }) {
  return new Promise(resolve => {
    const input = value !== undefined && h("input", { type: "text", value, maxLength: 100, "aria-label": title });
    const d = $("#dialog");
    d.replaceChildren(h("form", { method: "dialog" }, h("h2", {}, title), text && h("p", {}, text), input,
      h("div", { className: "row" }, h("button", { value: "ok", className: "primary" }, ok), h("button", { value: "", formNoValidate: true }, "Cancel"))));
    d.onclose = () => { resolve(d.returnValue === "ok" ? (input ? input.value.trim() || null : true) : null); };
    d.returnValue = ""; d.showModal(); input && input.select();
  });
}

// ---------- state ----------
const SIZE = { "9:16": [1080, 1920], "4:5": [1080, 1350], "1:1": [1080, 1080], "16:9": [1920, 1080] };
const COLORS = ["#ffb454", "#7cc7ff", "#9fe08a", "#f59ac0", "#c9a7ff", "#6fe0d0"];
let status, voices = [], P = null, tab = "voices", selected = null, busy = {}, uploads = [];
let undoStack = [], lastSaved = "", saveTimer;
let time = 0, playing = false, clock0 = 0;

const voiceOf = id => voices.find(v => v.id === id);
const colorOf = id => { const i = voices.findIndex(v => v.id === id); return i < 0 ? "#8a91a0" : COLORS[(voices.length - 1 - i) % COLORS.length]; };
const segLen = s => s.duration / s.speed;
const recipe = s => [s.voice_id, s.expression, s.take, s.text].join("|");
const stale = s => s.audio && s.made_from !== recipe(s);
const fileURL = f => `/api/projects/${P.id}/files/${f}`;
const total = () => Math.max(0, P.visuals.reduce((a, v) => a + v.length, 0), ...P.segments.filter(s => s.audio).map(s => s.start + segLen(s)));

// Call after every change. "all" redraws the side panel too; leave it out while typing.
function changed(all = true) {
  for (const v of P.visuals) if (v.kind === "video") v.length = clamp(v.length, 0.1, Math.max(0.1, v.source_duration - v.trim));
  const now = JSON.stringify(P);
  if (now !== lastSaved) {
    if (lastSaved && !saveTimer) undoStack.push(lastSaved);
    if (undoStack.length > 50) undoStack.shift();
    $("#saved").textContent = "Saving…";
    clearTimeout(saveTimer); saveTimer = setTimeout(() => flush().catch(e => toast(e.message)), 500);
  }
  if (all) drawPanel();
  drawTimeline(); syncStage(); paint();
}
async function flush() {
  clearTimeout(saveTimer); saveTimer = null;
  const body = JSON.stringify(P);
  if (body === lastSaved) { $("#saved").textContent = "Saved"; return; }
  lastSaved = body;
  try { await api("/projects/" + P.id, "PUT", JSON.parse(body)); $("#saved").textContent = "Saved"; }
  catch (e) { lastSaved = " "; $("#saved").textContent = "Not saved"; throw e; }
}
const undo = guard(async () => {
  if (saveTimer) await flush();
  if (!undoStack.length) return toast("Nothing to undo.");
  P = JSON.parse(undoStack.pop()); lastSaved = JSON.stringify(P);
  await api("/projects/" + P.id, "PUT", P); showProject();
});

// ---------- projects ----------
async function loadProjects(openId) {
  let list = await api("/projects");
  if (!list.length) { await api("/projects", "POST", { name: "My first reel" }); list = await api("/projects"); }
  const id = openId || list[0].id;
  $("#projects").replaceChildren(...list.map(p => h("option", { value: p.id, selected: p.id === id }, p.name)));
  pause(); P = await api("/projects/" + id); lastSaved = JSON.stringify(P); undoStack = []; time = 0; selected = null;
  showProject();
}
function showProject() {
  const opt = [...$("#projects").options].find(o => o.value === P.id); if (opt) opt.textContent = P.name;
  $("#aspect").value = P.aspect; drawPanel(); drawTimeline(); syncStage(); paint();
}
$("#projects").onchange = guard(async e => { const id = e.target.value; if (saveTimer) await flush(); await loadProjects(id); });
$("#newProject").onclick = guard(async () => {
  const name = await ask({ title: "New project", value: "Untitled reel", ok: "Create project" });
  if (name) { if (saveTimer) await flush(); await loadProjects((await api("/projects", "POST", { name })).id); }
});
$("#renameProject").onclick = guard(async () => {
  const name = await ask({ title: "Rename project", value: P.name, ok: "Rename" });
  if (name) { P.name = name; changed(); showProject(); }
});
$("#deleteProject").onclick = guard(async () => {
  if (!await ask({ title: `Delete “${P.name}”?`, text: "Its clips, voice lines and exported videos are deleted from this computer. This can't be undone.", ok: "Delete project" })) return;
  clearTimeout(saveTimer); saveTimer = null; await api("/projects/" + P.id, "DELETE"); await loadProjects();
});
$("#aspect").onchange = e => { P.aspect = e.target.value; changed(); };

// ---------- side panel ----------
document.querySelectorAll("nav button").forEach(b => b.onclick = () => { tab = b.dataset.tab; drawPanel(); });
function drawPanel() {
  document.querySelectorAll("nav button").forEach(b => b.setAttribute("aria-selected", b.dataset.tab === tab));
  const panel = $("#panel"), top = panel.scrollTop;
  // Keep the record form alive so a redraw never loses a recording.
  panel.replaceChildren(...{ voices: voicesPanel, script: scriptPanel, media: mediaPanel, captions: captionsPanel }[tab]().filter(Boolean));
  panel.scrollTop = top;
}
function slider(label, obj, key, min, max, step, show, all = false) {
  const out = h("output", {}, show(obj[key]));
  return h("label", { className: "field" }, h("span", {}, label),
    h("input", { type: "range", min, max, step, value: obj[key], oninput: e => { obj[key] = +e.target.value; out.textContent = show(obj[key]); changed(all); }, onchange: () => drawPanel() }), out);
}
const check = (label, obj, key) => h("label", { className: "check" }, h("input", { type: "checkbox", checked: obj[key], onchange: e => { obj[key] = e.target.checked; changed(); } }), h("span", {}, label));
const pct = v => Math.round(v * 100) + "%";

// Voices
let sampleFile = null, recorder = null, voiceForm = null, player = new Audio();
function voicesPanel() {
  voiceForm ||= makeVoiceForm();
  return [
    voices.length && h("h2", {}, "Your voices"),
    ...voices.map(v => h("div", { className: "card", style: `--c:${colorOf(v.id)}` },
      h("strong", { className: "name" }, v.name),
      h("div", { className: "dim" }, `${status.languages[v.language]} · ${v.engine === "local" ? "This computer" : "ElevenLabs"} · ${v.sample_duration.toFixed(0)} s sample`),
      h("div", { className: "row" },
        h("button", { onclick: () => { player.src = `/api/voices/${v.id}/sample`; player.play(); } }, "Play sample"),
        h("button", { className: "quiet", onclick: guard(async () => {
          if (!await ask({ title: `Delete the voice “${v.name}”?`, text: "The sample is deleted and no new lines can be made with it. Lines you already generated stay in your projects.", ok: "Delete voice" })) return;
          await api("/voices/" + v.id, "DELETE"); voices = await api("/voices"); drawPanel(); drawTimeline();
        }) }, "Delete")))),
    h("h2", {}, "Clone a voice"), voiceForm];
}
function makeVoiceForm() {
  const state = h("p", { className: "dim" }, "No sample yet.");
  const audio = h("audio", { controls: true, hidden: true, style: "width:100%" });
  const setSample = (blob, name) => { sampleFile = { blob, name }; audio.src = URL.createObjectURL(blob); audio.hidden = false; state.textContent = name; };
  const rec = h("button", { type: "button", onclick: guard(async () => {
    if (recorder) return recorder.stop();
    pause(); if (navigator.audioSession) navigator.audioSession.type = "auto";
    let stream;
    try { stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: false, noiseSuppression: false } }); }
    catch { throw Error("The microphone is not available. Allow it in your browser, or choose a file instead."); }
    const parts = [], began = Date.now(); recorder = new MediaRecorder(stream);
    const tick = setInterval(() => { state.textContent = `Recording… ${Math.floor((Date.now() - began) / 1000)} s`; }, 250);
    recorder.ondataavailable = e => parts.push(e.data);
    recorder.onstop = () => { clearInterval(tick); stream.getTracks().forEach(t => t.stop()); setSample(new Blob(parts, { type: recorder.mimeType }), "Your recording"); recorder = null; rec.textContent = "Record again"; };
    recorder.start(); rec.textContent = "Stop recording";
  }) }, "Record");
  const file = h("input", { type: "file", accept: "audio/*,video/*", hidden: true, onchange: e => e.target.files[0] && setSample(e.target.files[0], e.target.files[0].name) });
  const name = h("input", { type: "text", maxLength: 60, required: true });
  const lang = h("select", {}, Object.entries(status.languages).map(([k, v]) => h("option", { value: k }, v)));
  const note = h("p", { className: "dim" });
  const engine = h("select", { onchange: () => showNote() }, h("option", { value: "local" }, "This computer (Chatterbox)"), h("option", { value: "elevenlabs" }, "ElevenLabs"));
  const showNote = () => { const e = status.engines[engine.value]; note.textContent = e.note; note.className = e.available ? "dim" : "bad"; };
  if (!status.engines.local.available && status.engines.elevenlabs.available) engine.value = "elevenlabs";
  showNote();
  const consent = h("input", { type: "checkbox", required: true });
  const go = h("button", { className: "primary" }, "Clone voice");
  return h("form", { onsubmit: guard(async e => {
    e.preventDefault();
    if (!sampleFile) throw Error("Record or choose a voice sample first.");
    const f = new FormData();
    f.append("name", name.value.trim()); f.append("engine", engine.value); f.append("language", lang.value);
    f.append("consent", consent.checked); f.append("sample", sampleFile.blob, "sample");
    go.disabled = true; go.textContent = "Saving voice…";
    try {
      const v = await api("/voices", "POST", f);
      voices = await api("/voices"); sampleFile = null; voiceForm = null;
      P.segments.forEach(s => { s.voice_id ||= v.id; });
      if (!P.segments.length) addLine("");
      tab = "script"; changed(); toast(`“${v.name}” is ready. Write a line and generate it.`);
    } finally { go.disabled = false; go.textContent = "Clone voice"; }
  }) },
    h("p", {}, "Give it 10 to 30 seconds of one person speaking, in a quiet room with no music. You can read this aloud:"),
    h("p", { className: "prompt" }, "“I'm recording this in my normal voice, at the pace I'd use with a friend. Some days I talk fast, some days I slow right down. Today I want it clear and easy, so anyone watching can follow along. Does that sound natural? Good. Then let's get started.”"),
    h("div", { className: "row" }, rec, h("button", { type: "button", onclick: () => file.click() }, "Choose a file"), file), state, audio,
    h("label", { className: "stack" }, "Voice name", name), h("label", { className: "stack" }, "Language", lang), h("label", { className: "stack" }, "Make it with", engine), note,
    h("label", { className: "check" }, consent, h("span", {}, "This is my own voice, or the speaker has given me permission to clone it.")), go);
}

// Script
function addLine(text, after) {
  const prev = after || P.segments.at(-1);
  const s = { id: newId(), text, voice_id: prev?.voice_id || voices[0]?.id || null, start: 0, placed: false, speed: prev?.speed || 1, volume: 1, expression: prev?.expression ?? 0.5, take: 0, audio: null, duration: 0, made_from: "" };
  P.segments.splice(after ? P.segments.indexOf(after) + 1 : P.segments.length, 0, s);
  selected = s.id; return s;
}
function place(s) {
  // A new line goes after the one before it. Later lines move only if they would overlap.
  const i = P.segments.indexOf(s), ready = x => x.audio && x.placed;
  if (!s.placed) { const p = P.segments.slice(0, i).filter(ready).at(-1); s.start = p ? p.start + segLen(p) + 0.3 : 0; s.placed = true; }
  let end = s.start + segLen(s);
  for (const n of P.segments.slice(i + 1).filter(ready)) { if (n.start >= end || n.start < s.start) break; n.start = end + 0.3; end = n.start + segLen(n); }
}
async function generate(s, retake) {
  if (busy[s.id]) return;
  if (!s.text.trim()) throw Error("Write something for this line first.");
  if (!voiceOf(s.voice_id)) throw Error("Choose a voice for this line first.");
  if (retake) s.take++;
  const project = P.id, made = recipe(s); busy[s.id] = "Waiting"; drawPanel();
  try {
    const job = await api(`/projects/${P.id}/speak`, "POST", { text: s.text, voice_id: s.voice_id, expression: s.expression, take: s.take });
    const r = await follow(job, j => { if (busy[s.id] !== j.message) { busy[s.id] = j.message; const el = document.getElementById("busy" + s.id); if (el) el.textContent = j.message + "…"; } });
    const live = P.id === project && P.segments.find(x => x.id === s.id); // undo or a project switch may have replaced it
    if (live) { Object.assign(live, r, { made_from: made }); place(live); }
  } finally { delete busy[s.id]; if (P.id === project) typing() ? changed(false) : changed(); }
}
const typing = () => document.activeElement?.matches("#panel textarea, #panel input[type=text]");
function scriptPanel() {
  if (!voices.length) return [h("p", {}, "Clone a voice first, then write what it should say."), h("button", { className: "primary", onclick: () => { tab = "voices"; drawPanel(); } }, "Clone a voice")];
  const todo = P.segments.filter(s => s.text.trim() && (!s.audio || stale(s)) && !busy[s.id]);
  return [
    h("div", { className: "row" },
      h("button", { onclick: () => { addLine(""); changed(); $("#panel .sel textarea")?.focus(); } }, "Add line"),
      h("button", { onclick: pasteScript }, "Paste script"),
      h("button", { className: "primary", disabled: !todo.length, onclick: async () => {
        const errors = (await Promise.allSettled(todo.map(s => generate(s)))).filter(r => r.status === "rejected"); if (errors.length) toast(errors[0].reason.message);
      } }, todo.length ? `Generate ${todo.length} ${todo.length === 1 ? "line" : "lines"}` : "All generated")),
    !P.segments.length && h("p", { className: "dim" }, "Each line becomes a block on the timeline that you can move, retake or speed up."),
    ...P.segments.map(lineCard),
    P.segments.filter(s => s.audio).length > 1 && h("button", { onclick: () => { let t = 0; P.segments.filter(s => s.audio).forEach(s => { s.start = t; t += segLen(s) + 0.3; }); changed(); } }, "Close gaps between lines")];
}
function lineCard(s) {
  const info = h("span", { className: "dim grow", id: "busy" + s.id });
  const button = h("button", { onclick: guard(() => generate(s, s.audio && !stale(s))) });
  const describe = () => {
    info.textContent = busy[s.id] ? busy[s.id] + "…" : !s.audio ? "Not generated" : stale(s) ? "Changed since last take" : `${segLen(s).toFixed(1)} s`;
    button.textContent = s.audio && !stale(s) ? "New take" : "Generate"; button.disabled = !!busy[s.id];
  };
  describe();
  return h("div", { className: "card" + (s.id === selected ? " sel" : ""), style: `--c:${colorOf(s.voice_id)}`, "data-id": s.id, onfocusin: e => { if (selected !== s.id) { selected = s.id; document.querySelectorAll("#panel .card").forEach(c => c.classList.toggle("sel", c.dataset.id === s.id)); drawTimeline(); } } },
    h("textarea", { value: s.text, maxLength: 1000, "aria-label": "Line text", placeholder: "What should the voice say?", oninput: e => { s.text = e.target.value; describe(); changed(false); }, onblur: () => setTimeout(() => typing() || drawPanel(), 150) }),
    h("div", { className: "row" },
      h("select", { "aria-label": "Voice", className: "grow", onchange: e => { s.voice_id = e.target.value; changed(); } },
        !voiceOf(s.voice_id) && h("option", { value: "", selected: true, disabled: true }, "Choose a voice"),
        voices.map(v => h("option", { value: v.id, selected: v.id === s.voice_id }, v.name))), info, button),
    h("details", { open: openDetails.has(s.id), ontoggle: e => e.target.open ? openDetails.add(s.id) : openDetails.delete(s.id) }, h("summary", {}, "Adjust"),
      slider("Expression", s, "expression", 0, 1, 0.05, pct), slider("Speed", s, "speed", 0.5, 2, 0.05, v => v.toFixed(2) + "×"), slider("Volume", s, "volume", 0, 2, 0.05, pct),
      h("div", { className: "row" },
        h("button", { className: "quiet", onclick: () => { addLine("", s); changed(); } }, "Add line below"),
        h("button", { className: "quiet", onclick: () => { P.segments.splice(P.segments.indexOf(s), 1); changed(); } }, "Remove line"))));
}
const openDetails = new Set();
function pasteScript() {
  const box = h("textarea", { rows: 9, "aria-label": "Script" }), d = $("#dialog");
  d.replaceChildren(h("form", { method: "dialog" }, h("h2", {}, "Paste script"), h("p", { className: "dim" }, "Each sentence becomes its own line, so you can retake one without redoing the rest."), box,
    h("div", { className: "row" }, h("button", { value: "ok", className: "primary" }, "Add lines"), h("button", { value: "" }, "Cancel"))));
  d.onclose = () => {
    if (d.returnValue !== "ok") return;
    const sentences = box.value.split(/\n+|(?<=[.!?])\s+|(?<=[。!?])/).map(t => t.trim()).filter(Boolean).flatMap(t => t.match(/[^]{1,1000}/g));
    if (P.segments.length + sentences.length > 200) return toast("A project can hold 200 lines. Split this script into parts.");
    P.segments = P.segments.filter(s => s.text.trim() || s.audio); sentences.forEach(t => addLine(t)); changed();
  };
  d.returnValue = ""; d.showModal(); box.focus();
}

// Media
async function upload(files, kind) {
  const project = P.id; let turn = Promise.resolve(); // files prepare side by side but join in the order chosen
  await Promise.all([...files].map(async file => {
    const before = turn; let done; turn = new Promise(r => { done = r; });
    const u = { name: file.name, text: "Uploading", value: 0 }; uploads.push(u); refresh();
    try {
      const f = new FormData(); f.append("kind", kind); f.append("file", file);
      const r = await follow(await api(`/projects/${project}/media`, "POST", f), j => { u.text = "Preparing"; u.value = j.progress; refresh(); });
      await before;
      if (P.id !== project) return;
      if (kind === "music") P.music = { ...r, volume: 0.35, duck: true };
      else P.visuals.push({ ...r, trim: 0, volume: 1 });
      changed();
    } catch (e) { toast(`${file.name}: ${e.message}`); }
    finally { done(); uploads.splice(uploads.indexOf(u), 1); refresh(); }
  }));
  function refresh() { if (tab === "media") drawPanel(); }
}
function picker(label, accept, kind, multiple) {
  const input = h("input", { type: "file", accept, multiple, hidden: true, onchange: e => upload(e.target.files, kind) });
  return h("div", { className: "drop", ondragover: e => { e.preventDefault(); e.currentTarget.classList.add("over"); }, ondragleave: e => e.currentTarget.classList.remove("over"),
    ondrop: e => { e.preventDefault(); upload(multiple ? e.dataTransfer.files : [...e.dataTransfer.files].slice(0, 1), kind); } },
    h("button", { onclick: () => input.click() }, label), input, h("div", { className: "dim" }, "or drop here"));
}
function mediaPanel() {
  const move = (i, by) => { const [v] = P.visuals.splice(i, 1); P.visuals.splice(i + by, 0, v); changed(); };
  return [
    h("h2", {}, "Clips"), picker("Add videos or pictures", "video/*,image/*", "visual", true),
    ...uploads.map(u => h("div", { className: "card" }, h("div", { className: "name" }, u.name), h("div", { className: "dim" }, u.text), h("progress", u.value ? { max: 1, value: u.value } : {}))),
    ...P.visuals.map((v, i) => h("div", { className: "card" + (v.id === selected ? " sel" : ""), "data-id": v.id },
      h("div", { className: "row", style: "margin-top:0" }, h("strong", { className: "name grow" }, v.name || "Clip"), h("span", { className: "dim" }, v.length.toFixed(1) + " s")),
      v.kind === "video" ? [
        slider("Start at", v, "trim", 0, Math.max(0, v.source_duration - 0.1), 0.05, x => x.toFixed(1) + " s"),
        slider("Length", v, "length", 0.1, v.source_duration, 0.05, x => x.toFixed(1) + " s"),
        v.has_audio && slider("Clip sound", v, "volume", 0, 1, 0.05, pct)] : slider("Show for", v, "length", 0.5, 30, 0.1, x => x.toFixed(1) + " s"),
      h("div", { className: "row" },
        h("button", { className: "quiet", disabled: !i, onclick: () => move(i, -1) }, "Move earlier"),
        h("button", { className: "quiet", disabled: i === P.visuals.length - 1, onclick: () => move(i, 1) }, "Move later"),
        h("button", { className: "quiet", onclick: () => { P.visuals.splice(i, 1); changed(); } }, "Remove")))),
    h("div", { className: "row" }, h("label", {}, "Fit ", h("select", { onchange: e => { P.fit = e.target.value; changed(); } },
      h("option", { value: "cover", selected: P.fit === "cover" }, "Fill the frame"), h("option", { value: "contain", selected: P.fit === "contain" }, "Show whole clip"))),
      h("label", { className: "row" }, "Background", h("input", { type: "color", value: P.background, oninput: e => { P.background = e.target.value; changed(false); } }))),
    h("h2", {}, "Music"),
    P.music ? h("div", { className: "card" }, h("strong", { className: "name" }, P.music.name), slider("Volume", P.music, "volume", 0, 1, 0.05, pct),
      check("Lower the music while a voice speaks", P.music, "duck"), h("button", { className: "quiet", onclick: () => { P.music = null; changed(); } }, "Remove"))
      : picker("Add music", "audio/*", "music", false)];
}
function captionsPanel() {
  const c = P.captions;
  return [check("Show captions", c, "enabled"),
    h("div", { className: "row" }, h("label", {}, "Show ", h("select", { onchange: e => { c.style = e.target.value; changed(); } },
      h("option", { value: "phrase", selected: c.style === "phrase" }, "A few words at a time"), h("option", { value: "line", selected: c.style === "line" }, "The whole line")))),
    slider("Size", c, "size", 2, 9, 0.25, v => v + "%"), slider("Height", c, "position", 8, 95, 1, v => v + "%"),
    h("div", { className: "row" }, h("label", { className: "row" }, "Colour", h("input", { type: "color", value: c.color, oninput: e => { c.color = e.target.value; changed(false); } }))),
    check("Dark box behind the words", c, "box"),
    h("p", { className: "dim" }, "Caption timing within a line is estimated from word length."),
    h("h2", {}, "Disclosure"), check("Show “AI-generated voice” in the corner", P, "disclosure"),
    h("p", { className: "dim" }, "Social platforms have their own rules on labelling realistic AI audio. Check them before you turn this off.")];
}

// ---------- timeline ----------
let pxPerSec = 40, dragging = false; // the scale stays fixed during a drag
function drawTimeline() {
  const room = $("#scroll").clientWidth - 16, shown = Math.max(total(), 5);
  if (!dragging) pxPerSec = room / shown * +$("#zoom").value;
  $("#tracks").style.width = shown * pxPerSec + 16 + "px";
  const step = [0.5, 1, 2, 5, 10, 15, 30, 60, 120, 300, 600].find(s => s * pxPerSec > 55) || 900;
  $("#ruler").replaceChildren(...Array.from({ length: Math.floor(shown / step) + 1 }, (_, i) => h("span", { style: `left:${i * step * pxPerSec}px` }, step < 1 ? (i * step).toFixed(1) + "s" : mmss(i * step).slice(0, -2))));
  let at = 0;
  $("#tVisual").replaceChildren(...P.visuals.map(v => {
    const b = h("button", { className: "block clip" + (v.id === selected ? " sel" : ""), title: v.name, style: `left:${at * pxPerSec}px;width:${v.length * pxPerSec}px`, onclick: () => pick(v.id, "media") }, v.name || "Clip");
    const grip = h("i"); drag(grip, () => v.length, (from, dx) => { v.length = clamp(from + dx, 0.1, v.kind === "video" ? v.source_duration - v.trim : 600); }); b.append(grip);
    at += v.length; return b;
  }));
  $("#tVoice").replaceChildren(...P.segments.filter(s => s.audio).map(s => {
    const b = h("button", { className: "block" + (s.id === selected ? " sel" : "") + (stale(s) ? " stale" : ""), title: s.text, style: `--c:${colorOf(s.voice_id)};left:${s.start * pxPerSec}px;width:${segLen(s) * pxPerSec}px`,
      onclick: () => pick(s.id, "script"), onkeydown: e => { const d = { ArrowLeft: -0.1, ArrowRight: 0.1 }[e.key]; if (d) { e.preventDefault(); s.start = Math.max(0, s.start + d); selected = s.id; changed(); $("#tVoice .sel")?.focus(); } } }, s.text);
    drag(b, () => s.start, (from, dx) => { s.start = clamp(from + dx, 0, 3600); }); return b;
  }));
  $("#tMusic").replaceChildren(...(P.music ? [h("div", { className: "block clip", style: `left:0;width:${total() * pxPerSec}px`, onclick: () => pick(null, "media") }, P.music.name)] : []));
  movePlayhead();
}
function pick(id, t) { selected = id; tab = t; drawPanel(); drawTimeline(); $("#panel .sel")?.scrollIntoView({ block: "nearest" }); }
function drag(el, read, write) {
  el.addEventListener("pointerdown", e => {
    if (e.button) return;
    e.stopPropagation();
    const x = e.clientX, from = read(), scale = pxPerSec; let moved = false;
    const move = m => { if (!moved && Math.abs(m.clientX - x) < 4) return; moved = dragging = true; write(from, (m.clientX - x) / scale); changed(false); };
    const up = () => { removeEventListener("pointermove", move); removeEventListener("pointerup", up); removeEventListener("pointercancel", up); dragging = false; if (moved) { drawPanel(); drawTimeline(); addEventListener("click", stop, { capture: true, once: true }); setTimeout(() => removeEventListener("click", stop, true)); } };
    const stop = c => { c.stopPropagation(); c.preventDefault(); };
    addEventListener("pointermove", move); addEventListener("pointerup", up); addEventListener("pointercancel", up);
  });
}
function movePlayhead() { $("#playhead").style.left = time * pxPerSec + "px"; $("#clock").textContent = `${mmss(time)} / ${mmss(total())}`; }
$("#ruler").onpointerdown = e => {
  const go = m => seek((m.clientX - $("#ruler").getBoundingClientRect().left) / pxPerSec); go(e);
  const up = () => { removeEventListener("pointermove", go); removeEventListener("pointerup", up); };
  addEventListener("pointermove", go); addEventListener("pointerup", up);
};
$("#zoom").oninput = drawTimeline; addEventListener("resize", () => P && drawTimeline());

// ---------- preview ----------
// Pictures come from page elements; all sound goes through Web Audio, because iPhones ignore
// the volume of media elements and refuse to start several of them from one tap.
const nodes = new Map(), sounds = new Map();
let ctx = null, sources = [], plan = "", starting = 0, replan;
function syncStage() {
  const [w, hh] = SIZE[P.aspect], stage = $("#stage"), c = P.captions;
  stage.style.setProperty("--w", w); stage.style.setProperty("--h", hh); stage.style.background = P.background;
  $("#tag").hidden = !P.disclosure;
  Object.assign($("#caption").style, { top: c.position + "%", fontSize: c.size + "cqh", color: c.color }); $("#caption").classList.toggle("box", c.box);
  const want = new Map(P.visuals.map(v => [v.id, v]));
  for (const [id, el] of nodes) if (!want.has(id)) { el.pause?.(); el.remove(); nodes.delete(id); }
  for (const v of P.visuals) {
    if (!nodes.has(v.id)) {
      // "#t=" makes Safari show the first frame before anything has played.
      const el = v.kind === "image" ? h("img", { src: fileURL(v.file), alt: "" }) : h("video", { src: fileURL(v.file) + "#t=0.001", preload: "auto", playsInline: true, muted: true });
      nodes.set(v.id, el); $("#clips").append(el);
    }
    nodes.get(v.id).style.objectFit = P.fit;
  }
  if ((playing || starting) && JSON.stringify(soundPlan()) !== plan) { clearTimeout(replan); replan = setTimeout(() => (playing || starting) && play(), 200); }
}
function soundPlan() {
  const out = []; let at = 0;
  for (const v of P.visuals) { if (v.has_audio && v.volume) out.push({ url: fileURL(v.file.replace(".mp4", ".m4a")), at, from: v.trim, length: v.length, gain: v.volume }); at += v.length; }
  for (const s of P.segments) if (s.audio) out.push({ url: fileURL(s.audio) + (s.speed === 1 ? "" : "?speed=" + s.speed), at: s.start, from: 0, length: segLen(s), gain: s.volume, voice: true });
  if (P.music) out.push({ url: fileURL(P.music.file.replace(".wav", ".m4a")), at: 0, from: 0, length: total(), gain: P.music.volume, music: true, duck: P.music.duck });
  return out;
}
function loadSound(url) {
  if (!sounds.has(url)) sounds.set(url, fetch(url).then(r => { if (!r.ok) throw Error(); return r.arrayBuffer(); }).then(b => ctx.decodeAudioData(b)).catch(() => { sounds.delete(url); throw Error("Some sound could not be loaded. Check your connection and press Play again."); }));
  return sounds.get(url);
}
function silence() { for (const s of sources) try { s.stop(); } catch {} sources = []; }
function schedule(items, buffers) {
  const t0 = ctx.currentTime + 0.06; clock0 = t0 - time;
  items.forEach((x, i) => {
    const late = Math.max(0, time - x.at), left = x.length - late; if (left <= 0) return;
    const src = ctx.createBufferSource(), gain = ctx.createGain(), begin = clock0 + x.at + late, buffer = buffers[i];
    src.buffer = buffer; src.connect(gain).connect(ctx.destination); gain.gain.setValueAtTime(x.gain, t0);
    if (x.music) {
      src.loop = true;
      if (x.duck) for (const v of items.filter(v => v.voice && v.at + v.length > time)) { // roughly what the export's compressor does
        gain.gain.setTargetAtTime(x.gain * 0.3, Math.max(t0, clock0 + v.at), 0.03); gain.gain.setTargetAtTime(x.gain, Math.max(t0, clock0 + v.at + v.length), 0.2);
      }
    }
    src.start(begin, x.music ? late % buffer.duration : x.from + late); src.stop(begin + left); sources.push(src);
  });
}
function paint() {
  let at = 0, words = "";
  for (const v of P.visuals) {
    const el = nodes.get(v.id), on = time >= at && time < at + v.length; el.classList.toggle("on", on);
    if (v.kind === "video") {
      const want = v.trim + time - at;
      if (on && Math.abs(el.currentTime - want) > (playing ? 0.2 : 0.02) && !el.seeking) el.currentTime = want;
      if (on && playing && el.paused) el.play().catch(() => {}); else if (!(on && playing) && !el.paused) el.pause();
    }
    at += v.length;
  }
  for (const s of P.segments) {
    const f = (time - s.start) / segLen(s);
    if (s.audio && f >= 0 && f < 1) { const c = captionChunks(s.text, P.captions.style).find(c => f >= c[1] && f < c[2]); if (c) words = c[0]; }
  }
  const span = $("#caption span"); words = P.captions.enabled ? words : ""; if (span.textContent !== words) span.textContent = words;
  $("#caption").style.visibility = words ? "visible" : "hidden"; movePlayhead();
}
// Must stay identical to chunks() in app/media.py so the preview matches the export.
function captionChunks(text, style) {
  text = text.replace(/\s+/g, " ").trim(); if (!text) return [];
  if (style === "line") return [[text, 0, 1]];
  const C = "\\u3040-\\u30ff\\u3400-\\u9fff\\uac00-\\ud7af", groups = []; let cur = "";
  for (const w of text.match(new RegExp(`[${C}]|[^\\s${C}]+\\s*|\\s+`, "gu"))) {
    if (cur && ([...cur].length + [...w.trim()].length > 22 || /[.!?,;:。!?,]\s*$/.test(cur))) { groups.push(cur); cur = ""; }
    cur += w;
  }
  groups.push(cur);
  const len = s => [...s].length, size = groups.reduce((a, g) => a + len(g), 0); let at = 0;
  return groups.map(g => { const c = [g.trim(), at / size, (at + len(g)) / size]; at += len(g); return c; }).filter(c => c[0]);
}
function loop() { if (!playing) return; time = Math.max(0, ctx.currentTime - clock0); if (time >= total()) { time = total(); pause(); return; } paint(); requestAnimationFrame(loop); }
async function play() {
  if (!total()) return toast("Nothing to play yet. Generate a line or add a clip.");
  if (time >= total() - 0.05) time = 0;
  // Everything a phone only allows during a tap has to happen before the first await.
  if (navigator.audioSession) navigator.audioSession.type = "playback"; // play even with the silent switch on
  if (!ctx) { ctx = new AudioContext(); ctx.onstatechange = () => { if (ctx.state !== "running" && playing) pause(); }; }
  const awake = ctx.resume();
  for (const el of nodes.values()) if (el.tagName === "VIDEO" && el.paused) el.play().catch(() => {});
  playing = false; silence(); const run = starting = Date.now() + Math.random(), items = soundPlan(); plan = JSON.stringify(items);
  $("#play").textContent = "Loading…";
  try {
    const buffers = await Promise.all(items.map(x => loadSound(x.url))); await awake;
    if (run !== starting) return;
    starting = 0; schedule(items, buffers); playing = true; $("#play").textContent = "Pause"; loop();
  } catch (e) { if (run === starting) { pause(); toast(e.message); } }
}
function pause() { playing = false; starting = 0; silence(); $("#play").textContent = "Play"; if (P) paint(); }
function seek(t) { time = clamp(t, 0, total()); if (playing) { clearTimeout(replan); playing = false; silence(); starting = 1; replan = setTimeout(() => starting && play(), 150); } paint(); }
$("#play").onclick = () => playing || starting ? pause() : play(); $("#toStart").onclick = () => seek(0);
addEventListener("keydown", e => {
  if (e.target.matches("input,textarea,select") || $("#dialog").open) return;
  if (e.code === "Space" && !e.target.matches("button,summary")) { e.preventDefault(); playing || starting ? pause() : play(); }
  if ((e.ctrlKey || e.metaKey) && !e.shiftKey && e.key.toLowerCase() === "z") { e.preventDefault(); undo(); }
});

// ---------- export ----------
$("#export").onclick = guard(async () => {
  if (!total()) throw Error("Nothing to export yet. Generate a line or add a clip first.");
  const old = P.segments.filter(s => s.text.trim() && (!s.audio || stale(s))).length;
  if (old && !await ask({ title: "Export with unfinished lines?", text: `${old} ${old === 1 ? "line has" : "lines have"} no up-to-date voice. Lines without a voice are left out, and changed lines use the old take with the new caption.`, ok: "Export anyway" })) return;
  pause(); await flush();
  const id = P.id, d = $("#dialog"), bar = h("progress", { max: 1, value: 0 }); d.onclose = null;
  d.replaceChildren(h("h2", {}, "Exporting"), bar, h("p", { className: "dim" }, "You can close this. The export keeps going, but the download links appear here.")); d.showModal();
  try {
    const r = await follow(await api(`/projects/${id}/export`, "POST"), j => { bar.value = j.progress; });
    const url = f => `/api/projects/${id}/exports/${f}`, dl = (f, t, c = "") => h("a", { className: "btn " + c, href: url(f) + "?download=true" }, t);
    d.replaceChildren(h("h2", {}, "Your video is ready"), h("video", { src: url(r.video), controls: true, playsInline: true }),
      h("div", { className: "row" }, dl(r.video, "Download video", "primary"), dl(r.voice, "Voice only (WAV)"), dl(r.captions, "Captions (SRT)")),
      h("p", { className: "dim" }, "Use the WAV and SRT to keep editing in CapCut, Premiere or DaVinci Resolve."), h("button", { onclick: () => d.close() }, "Close"));
    if (!d.open) d.showModal();
    // On a phone, the share sheet is the way into Photos and Instagram. The file has to be ready before the tap.
    if (matchMedia("(pointer: coarse)").matches && navigator.canShare) {
      const file = new File([await (await fetch(url(r.video))).blob()], r.video, { type: "video/mp4" });
      if (navigator.canShare({ files: [file] })) d.querySelector(".row").prepend(h("button", { className: "primary", onclick: () => navigator.share({ files: [file] }).catch(e => { if (e.name !== "AbortError") toast("Sharing did not work. Use Download video instead."); }) }, "Save or share"));
    }
  } catch (e) { d.close(); throw e; }
});
addEventListener("beforeunload", e => { if (saveTimer) e.preventDefault(); });

guard(async () => { status = await api("/status"); voices = await api("/voices"); if (voices.length) tab = "script"; await loadProjects(); })();
