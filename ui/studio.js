"use strict";
/* Master Studio form. submit hands the values to Python (web_studio.py), which
   runs the selection/handshake path with Resolve. */
let api, init;
const V = {};                       // current form values, same keys as web_studio
const NUMBERS = [
  ["max_chars", "Max characters", "chars", 8, 60],
  ["max_lines", "Lines per cue", "lines", 1, 4],
  ["min_secs", "Min length", "sec", 0, 4],
  ["max_secs", "Max length", "sec", 1, 12],
  ["cps", "Reading speed", "cps", 8, 30],
  ["words_per", "Max words", "0 = off", 0, 12],
];
let pending = null;                 // action waiting for an API key

/* ── small builders ──────────────────────────────────────── */
function fillSelect(sel, values, current) {
  const list = [...values];
  if (current && !list.includes(current)) list.unshift(current);
  sel.replaceChildren(...list.map((v) => new Option(v, v)));
  if (current !== undefined) sel.value = current;
}
function buildNumbers() {
  $("numGrid").replaceChildren(...NUMBERS.map(([key, label, unit, lo, hi]) => {
    const wrap = document.createElement("label");
    wrap.className = "fld";
    wrap.innerHTML = `<span>${label}</span><div class="num" data-num="${key}"><input data-key="${key}" inputmode="decimal" spellcheck="false"><span class="unit">${unit}</span><span class="rail"><em></em></span></div>`;
    wrap.querySelector(".num").dataset.range = lo + "," + hi;
    return wrap;
  }));
}
function moveThumb(seg) {
  const active = seg.querySelector("button.active");
  const thumb = seg.querySelector(".seg-thumb");
  if (!active || !thumb) return;
  thumb.style.width = active.offsetWidth + "px";
  thumb.style.transform = `translateX(${active.offsetLeft - thumb.offsetLeft}px)`;
}

/* ── value plumbing ──────────────────────────────────────── */
const frame = () => init.frames[V.aspect] || init.frames.Reel;
function set(key, value, quiet) {
  V[key] = value;
  if (!quiet) render();
}

function bindControls() {
  document.querySelectorAll("[data-key]").forEach((el) => {
    const key = el.dataset.key;
    if (el.type === "checkbox") el.onchange = () => set(key, el.checked ? 1 : 0);
    else if (el.tagName === "SELECT") el.onchange = () => set(key, el.value);
    else el.oninput = () => set(key, el.value);
  });
  document.querySelectorAll("#taskSeg button").forEach((b) => b.onclick = () => set("task", b.dataset.task));
  document.querySelectorAll("[data-browse]").forEach((b) => b.onclick = async (e) => {
    e.preventDefault();
    const path = await api.pick_file(b.dataset.browse);
    if (path) set(b.dataset.browse === "script" ? "ref_script" : "sync_srt", path);
  });
  document.querySelectorAll("#scriptSeg button").forEach((b) => b.onclick = () => {
    set("script_mode", b.dataset.mode);
    if (b.dataset.mode === "paste") $("refText").focus();
  });
  $("pasteClear").onclick = () => { set("ref_text", ""); $("refText").value = ""; $("refText").focus(); };

  window.addEventListener("resize", () => document.querySelectorAll(".segments, .mini-seg").forEach(moveThumb));
}

/* ── render ──────────────────────────────────────────────── */
function render() {
  document.querySelectorAll("[data-key]").forEach((el) => {
    const v = V[el.dataset.key];
    if (el.type === "checkbox") el.checked = !!Number(v);
    else if (el.tagName === "SELECT") { if (v && ![...el.options].some((o) => o.value === v)) el.add(new Option(v, v), 0); el.value = v; }
    else if (document.activeElement !== el) el.value = v ?? "";
  });
  const sync = V.task === "Sync Existing";
  document.querySelectorAll("#taskSeg button").forEach((b) => b.classList.toggle("active", b.dataset.task === V.task));
  document.querySelectorAll(".segments, .mini-seg").forEach(moveThumb);
  // Each task shows only its own input: Generate takes a reference script,
  // Sync takes the SRT to re-time (the sync worker never reads a script).
  $("syncField").hidden = !sync;
  $("syncField").querySelectorAll("input, button").forEach((el) => el.disabled = !sync);
  renderScript();
  $("goText").textContent = sync ? "Sync timing" : "Generate captions";
  $("pageLead").textContent = sync ? "Keep your words. Rebuild the timing from the audio." : "Your audio. Clear, readable captions.";

  document.querySelectorAll("[data-num]").forEach((box) => {
    const [lo, hi] = box.dataset.range.split(",").map(Number);
    const n = parseFloat(String(V[box.dataset.num] ?? "").trim());
    box.querySelector("em").style.width = (Number.isFinite(n) ? Math.max(0, Math.min(1, (n - lo) / (hi - lo))) * 100 : 0) + "%";
    box.classList.toggle("bad", String(V[box.dataset.num] ?? "").trim() !== "" && !Number.isFinite(n));
  });
  renderComfort();
  renderSummary();
  renderBack();
  Dropdown.syncAll();
}

/* ── back from review ────────────────────────────────────── */
/* Back from the review keeps the transcript. Timing values re-cut it locally
   on Continue; the settings the worker itself reads need a fresh transcription
   (Regenerate). Resolve read the track once, so the track, the task and the
   review switch stay as they were for this run. */
const TRANSCRIBE_KEYS = ["lang", "model", "punct", "diarize", "ref_script", "ref_text", "script_mode"];
const SPLIT_KEYS = ["max_chars", "max_lines", "max_secs", "cps", "min_secs", "words_per"];
const pick = (keys) => Object.fromEntries(keys.map((k) => [k, String(V[k] ?? "").trim()]));
// The script the worker would use: the file in Browse mode, the text in Paste
// mode. Switching modes alone, with the other side empty, changes nothing.
const scriptOf = (v) => {
  const paste = v.script_mode === "paste";
  const s = String((paste ? v.ref_text : v.ref_script) ?? "").trim();
  return s ? (paste ? "paste:" : "file:") + s : "";
};
const Back = {
  active: false, ran: {}, split: {},
  changed() {
    return ["lang", "model", "punct", "diarize"].some((k) => String(V[k] ?? "").trim() !== this.ran[k])
      || scriptOf(V) !== scriptOf(this.ran);
  },
};

function renderScript() {
  const paste = V.script_mode === "paste", sync = V.task === "Sync Existing";
  $("scriptField").hidden = sync;
  $("scriptNoteText").textContent = sync
    ? "Sync keeps every word of this SRT and rebuilds only its timings from the audio."
    : "A script keeps names, spellings and punctuation exact. Accepts .docx, .txt or .srt.";
  document.querySelectorAll("#scriptSeg button").forEach((b) => b.classList.toggle("active", b.dataset.mode === (paste ? "paste" : "file")));
  moveThumb($("scriptSeg"));
  $("scriptFile").hidden = paste;
  $("scriptPaste").hidden = !paste;
  $("scriptNote").hidden = paste && !sync;
  $("scriptField").classList.toggle("pasting", paste);
  const text = String(V.ref_text || "").trim();
  const words = text ? text.split(/\s+/).length : 0;
  $("pasteCount").textContent = words ? words.toLocaleString() + (words === 1 ? " word" : " words") : "Empty";
  $("pasteClear").disabled = !text;
}

function renderBack() {
  document.body.classList.toggle("from-review", Back.active);
  document.querySelectorAll("[data-lock]").forEach((el) => el.inert = Back.active);
  $("undoBtn").hidden = Back.active;
  $("altBtn").hidden = !Back.active;
  $("pageTitle").textContent = Back.active ? "Settings" : "Caption studio";
  if (!Back.active) return;
  const changed = Back.changed();
  $("pageLead").textContent = changed
    ? "Language, model, punctuation, speakers or script changed. Regenerate to transcribe again."
    : "Your transcript is kept. Change the timing and continue, or regenerate it. The track stays the same for this run.";
  $("goText").textContent = changed ? "Regenerate captions" : "Continue to review";
  $("altBtn").innerHTML = changed ? UI.icon("undo") + "Keep transcript" : UI.icon("refresh") + "Regenerate";
  $("altBtn").title = changed
    ? "Undo the language, punctuation, speaker and script changes and go back to the same transcript"
    : "Transcribe the audio again with these settings (a new API call)";
  $("summary").textContent = changed ? "Regenerating uses your API credits again" : "Timing changes re-cut the same transcript · no API call";
}

function renderComfort() {
  const cps = parseFloat(V.cps);
  let verdict = "—", col = "var(--dim)", frac = 0;
  if (Number.isFinite(cps)) {
    frac = Math.min(1, Math.max(0, cps) / 40);
    [verdict, col] = cps <= 0 ? ["No limit", "var(--muted)"] : cps <= 17 ? ["Very relaxed", "var(--green)"]
      : cps <= 25 ? ["Comfortable", "var(--green)"] : cps <= 32 ? ["Brisk", "var(--gold)"] : ["Too fast", "var(--red)"];
  }
  $("comfortVerdict").textContent = verdict;
  $("comfortVerdict").style.color = col;
  $("comfortBar").style.width = frac * 100 + "%";
  $("comfortBar").style.background = col;
}

/* The review screen's preview of the selected cue. Resolve's scripting API
   cannot style subtitle cues, so it draws Resolve's own default look at the
   timeline's frame, rather than a font or position that would never arrive. */
function fitFrame(box, f, padW, padH) {
  // Largest frame of the timeline's aspect inside the box.
  const w = box.clientWidth - padW, h = box.clientHeight - padH, aspect = frame().aspect;
  let fw = w, fh = w / aspect;
  if (fh > h) { fh = h; fw = h * aspect; }
  f.style.width = Math.max(40, fw) + "px";
  f.style.height = Math.max(40, fh) + "px";
  const portrait = aspect < 1;
  f.classList.toggle("reel", portrait);
  f.classList.toggle("hd", !portrait);
}

function paintCaption(f, cap, text, color) {
  // The cue at the frame's default caption height, in its speaker's colour
  // when it has one, else plain white.
  cap.textContent = text;
  cap.style.bottom = frame().srt_posy * 100 + "%";
  const fh = parseFloat(f.style.height) || 300, fw = parseFloat(f.style.width) || 170;
  const tlH = (init.timelineRes && init.timelineRes[1]) || 1080;
  // Enlarged for legibility, as the Tk illustration was.
  cap.style.fontSize = Math.max(10, Math.min(fw * 0.085, fh * (55 / tlH) * 1.6)) + "px";
  cap.style.color = color || "#fff";
  cap.style.textShadow = "0 2px 6px #000c";
}

function renderSummary() {
  const base = (p) => p.split(/[\\/]/).pop();
  const bits = [];
  if (V.task === "Sync Existing") {
    const srt = String(V.sync_srt || "").trim();
    bits.push(srt ? `Re-time ${base(srt)} against ${V.chosen}` : `Choose the SRT to re-time against ${V.chosen}`);
  } else bits.push(`${V.chosen} · ${V.lang} · ${V.model || "Scribe v2"} → a subtitle track`);
  if (V.task !== "Sync Existing" && scriptOf(V)) bits.push(V.script_mode === "paste" ? "pasted script" : "script " + base(String(V.ref_script).trim()));
  bits.push(Number(V.review) ? "review first" : "applied straight away");
  $("summary").textContent = bits.join("  ·  ");
}

/* ── dropdowns ───────────────────────────────────────────── */
/* A styled button and list over each native select. The select stays in the
   page (hidden) and keeps the value, so binding and render are
   unchanged; the dropdown only mirrors it. */
const Dropdown = {
  native: { Assamese: "অসমীয়া", Bengali: "বাংলা", Gujarati: "ગુજરાતી", Hindi: "हिन्दी", Kannada: "ಕನ್ನಡ", Malayalam: "മലയാളം",
    Marathi: "मराठी", Nepali: "नेपाली", Odia: "ଓଡ଼ିଆ", Punjabi: "ਪੰਜਾਬੀ", Tamil: "தமிழ்", Telugu: "తెలుగు" },
  icons: {
    trackSel: '<path d="M3 12h2m3-5v10m4-13v16m4-11v6m4-3h1"/>',
    langSel: '<circle cx="12" cy="12" r="9"/><path d="M3 12h18M12 3a14 14 0 0 1 0 18M12 3a14 14 0 0 0 0 18"/>',
    modelSel: '<rect x="9" y="3" width="6" height="11" rx="3"/><path d="M5 11a7 7 0 0 0 14 0M12 18v3"/>',
  },
  all: [], close: null,

  label(sel, o) {
    if (!o) return "";
    const span = document.createElement("span");
    span.textContent = o.text;
    const native = sel.id === "langSel" && this.native[o.value];
    return span.innerHTML + (native ? `<small>${native}</small>` : "");
  },

  enhance(sel) {
    const svg = (d) => `<svg viewBox="0 0 24 24">${d}</svg>`;
    const lang = sel.id === "langSel";
    const dd = document.createElement("div");
    dd.className = "dd";
    sel.parentNode.insertBefore(dd, sel);
    dd.append(sel);
    sel.tabIndex = -1;
    dd.insertAdjacentHTML("beforeend",
      `<button type="button" class="dd-btn"><span class="dd-ico">${svg(this.icons[sel.id])}</span><span class="dd-label"></span><span class="dd-chev">${svg('<path d="m6 9 6 6 6-6"/>')}</span></button>` +
      `<div class="dd-pop">${lang ? `<label class="dd-search">${svg('<circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/>')}<input placeholder="Search languages…" spellcheck="false"></label>` : ""}<div class="dd-list" role="listbox"></div></div>`);
    const btn = dd.querySelector(".dd-btn"), list = dd.querySelector(".dd-list"), search = dd.querySelector(".dd-search input");
    const tick = svg('<path d="m5 12 4 4L19 6"/>');

    const sync = () => {
      const o = sel.options[sel.selectedIndex];
      dd.querySelector(".dd-label").innerHTML = this.label(sel, o) || "—";
      btn.title = o ? o.text : "";          // full name when the label is cut short
    };
    const choose = (o) => { sel.value = o.value; sel.dispatchEvent(new Event("change")); close(); sync(); btn.focus(); };
    const build = () => {
      const q = (search ? search.value : "").trim().toLowerCase();
      list.replaceChildren();
      [...sel.options].forEach((o, i) => {
        if (q && !(o.text + " " + (this.native[o.value] || "")).toLowerCase().includes(q)) return;
        if (lang && i === 1 && !q) list.insertAdjacentHTML("beforeend", '<div class="dd-sep"></div>');
        const row = document.createElement("div");
        row.className = "dd-opt" + (o.value === sel.value ? " sel" : "") + (o.disabled ? " dis" : "");
        row.innerHTML = `<span>${this.label(sel, o)}</span>${lang && i === 0 ? '<span class="tag">AUTO</span>' : ""}<span class="tick">${tick}</span>`;
        row.onclick = () => choose(o);
        row.option = o;
        list.append(row);
      });
      if (!list.children.length) list.innerHTML = '<div class="dd-empty">No match</div>';
    };
    const rows = () => [...list.querySelectorAll(".dd-opt:not(.dis)")];
    const highlight = (step) => {
      const r = rows();
      if (!r.length) return;
      const cur = r.findIndex((x) => x.classList.contains("hi"));
      const start = cur >= 0 ? cur : r.findIndex((x) => x.classList.contains("sel"));
      const next = r[Math.max(0, Math.min(r.length - 1, (start < 0 ? -1 : start) + step))];
      r.forEach((x) => x.classList.toggle("hi", x === next));
      next.scrollIntoView({ block: "nearest" });
    };
    function close() { dd.classList.remove("open"); if (Dropdown.close === close) Dropdown.close = null; }
    const open = () => {
      if (this.close) this.close();
      if (search) search.value = "";
      build();
      const r = dd.getBoundingClientRect();
      dd.classList.toggle("up", window.innerHeight - r.bottom < 300 && r.top > 300);
      dd.classList.add("open");
      this.close = close;
      if (search) setTimeout(() => search.focus(), 30);
      list.querySelector(".sel")?.scrollIntoView({ block: "nearest" });
    };
    btn.onclick = (e) => { e.stopPropagation(); dd.classList.contains("open") ? close() : open(); };
    dd.querySelector(".dd-pop").onclick = (e) => e.stopPropagation();
    dd.addEventListener("keydown", (e) => {
      const isOpen = dd.classList.contains("open");
      if (!isOpen && (e.key === "ArrowDown" || e.key === "ArrowUp") && e.target === btn) { e.preventDefault(); open(); return; }
      if (!isOpen) return;
      if (e.key === "ArrowDown" || e.key === "ArrowUp") { e.preventDefault(); highlight(e.key === "ArrowDown" ? 1 : -1); }
      else if (e.key === "Enter") {
        // Never let Enter reach the page's Generate shortcut from inside the list.
        e.preventDefault(); e.stopPropagation();
        const hi = list.querySelector(".dd-opt.hi") || (search && rows()[0]);
        if (hi) choose(hi.option);
      } else if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); close(); btn.focus(); }
      else if (e.key === "Tab") close();
    });
    if (search) search.oninput = build;
    new MutationObserver(sync).observe(sel, { childList: true });
    sync();
    this.all.push(sync);
  },

  syncAll() { this.all.forEach((sync) => sync()); },
};
document.addEventListener("click", () => Dropdown.close && Dropdown.close());

/* ── submit ──────────────────────────────────────────────── */
const actionButtons = () => [$("goBtn"), $("undoBtn"), $("cancelBtn"), $("altBtn")];
function releaseActions() {
  actionButtons().forEach((b) => b.disabled = false);
  $("goBtn").classList.remove("working");
}

async function submit(action) {
  if (action === "continue") { Review.resume(); return; }
  actionButtons().forEach((b) => b.disabled = true);
  const go = action !== "undo";
  if (go) { $("goBtn").classList.add("working"); $("goText").textContent = "Starting…"; }
  const r = action === "regenerate" ? await api.regenerate({ ...V }) : await api.submit(action, { ...V });
  if (r.ok && (r.running || action === "regenerate")) { Back.active = false; renderBack(); Run.enter(); return; }
  if (r.ok) return;                                   // window is closing
  releaseActions();
  render();
  if (r.needKey) { pending = action; UI.openModal("keyModal"); }
  UI.toast(r.message, r.needKey ? "" : "err");
}
function primaryAction() {
  if (Back.active) return Back.changed() ? "regenerate" : "continue";
  return V.task === "Sync Existing" ? "sync" : "generate";
}

function wirePresets() {
  const list = $("presetList"), name = $("presetName"), status = $("presetStatus");
  const load = $("loadPreset"), save = $("savePreset");
  let presets = init.presets || [], working = false;

  function refreshActions() {
    const draft = name.value.trim().toLowerCase();
    const exists = presets.some((preset) => preset.toLowerCase() === draft);
    save.textContent = exists ? "Update preset" : "Save preset";
    save.disabled = working || !draft;
    load.disabled = working || !list.value;
  }
  function refreshList(selected) {
    list.replaceChildren(new Option(presets.length ? "Choose a preset" : "No saved presets", ""),
      ...presets.map((preset) => new Option(preset, preset)));
    list.value = presets.includes(selected) ? selected : "";
    list.disabled = !presets.length;
    refreshActions();
  }
  async function run(operation) {
    working = true;
    UI.setStatus(status, "");
    refreshActions();
    try {
      await operation();
    } catch {
      UI.setStatus(status, "The preset could not be opened or saved. Try again.", "err");
    } finally {
      working = false;
      refreshActions();
    }
  }
  $("openPresets").onclick = () => {
    refreshList(list.value);
    UI.setStatus(status, "");
    UI.openModal("presetModal");
  };
  $("presetModal").onclose = () => $("openPresets").focus();
  list.onchange = refreshActions;
  name.oninput = refreshActions;
  load.onclick = () => run(async () => {
    const r = await api.load_preset(list.value);
    if (!r.ok) { UI.setStatus(status, r.message, "err"); return; }
    Object.assign(V, r.values);
    render();
    UI.closeModal("presetModal");
  });
  $("savePresetForm").onsubmit = (event) => {
    event.preventDefault();
    if (save.disabled) return;
    run(async () => {
      const draft = name.value.trim();
      const target = presets.find((preset) => preset.toLowerCase() === draft.toLowerCase()) || draft;
      const r = await api.save_preset(target, { ...V });
      if (!r.ok) { UI.setStatus(status, r.message, "err"); return; }
      presets = r.presets;
      refreshList(target);
      UI.setStatus(status, "Saved " + target + ".", "ok");
    });
  };
}

function wireActions() {
  $("goBtn").onclick = () => submit(primaryAction());
  $("undoBtn").onclick = () => submit("undo");
  $("altBtn").onclick = () => {
    if (!Back.changed()) { submit("regenerate"); return; }
    Object.assign(V, Back.ran);                       // Keep transcript: drop those changes
    submit("continue");
  };
  $("cancelBtn").onclick = () => api.cancel();
  $("close").onclick = () => (Run.phase === "done" ? api.close_done() : api.cancel());
  $("runCancel").onclick = () => { $("runCancel").disabled = true; api.cancel(); };
  $("doneClose").onclick = () => api.close_done();
  $("doneDetails").addEventListener("toggle", () => {
    $("doneDetails").querySelector("summary").textContent = $("doneDetails").open ? "Hide details" : "Show details";
  });
  $("doneCopy").onclick = async () => {
    try {
      await navigator.clipboard.writeText($("doneDetailsText").textContent);
      $("doneCopy").textContent = "Copied";
    } catch {
      const range = document.createRange();
      range.selectNodeContents($("doneDetailsText"));
      getSelection().removeAllRanges(); getSelection().addRange(range);
      UI.toast("Details selected. Press Ctrl+C to copy them.");
    }
  };
  $("doneSave").onclick = () => UI.busy($("doneSave"), async () => {
    const r = await api.save_srt();
    if (r.ok) {
      $("doneSave").querySelector(".lbl").textContent = "Save again…";
      const note = $("doneSavedTo");
      note.textContent = "SRT saved to " + r.path;
      note.hidden = false;
    } else if (!r.cancelled) UI.toast(r.message, "err");
  });
  $("versionPill").onclick = () => (UI.state.update ? UI.showUpdate() : UI.checkUpdates());
  document.addEventListener("keydown", (e) => {
    if (UI.modalOpen() || e.defaultPrevented) return;
    if (Run.phase === "done") {
      if (e.key === "Escape" || (e.key === "Enter" && document.activeElement !== $("doneSave"))) api.close_done();
      return;
    }
    if (Run.phase && !Back.active) return;            // no shortcuts while a job runs
    const tag = document.activeElement?.tagName;
    if (e.key === "Escape") api.cancel();
    else if (e.key === "Enter" && tag !== "SELECT" && tag !== "BUTTON" && tag !== "TEXTAREA") submit(primaryAction());
  });
}

function renderUpdate(r) {
  const pill = $("versionPill");
  if (r.checking) { pill.textContent = "Checking…"; pill.className = "pill"; return; }
  pill.className = "pill" + (r.available ? " warn" : "");
  pill.textContent = r.available ? "Update v" + r.version : "v" + (init.version || r.version || "");
  pill.title = r.message || "Check for updates";
}

/* ── progress and done ───────────────────────────────────── */
const Run = {
  phase: null, target: 0, shown: 0, timer: null, stagesKey: "",

  enter() {
    this.phase = "progress";
    this.shown = this.target = 0;                     // a Regenerate starts the ring again
    $("formView").hidden = true;
    $("runView").hidden = false;
    $("runView").classList.add("entering");
    this.poll();
    this.timer = setInterval(() => this.poll(), 200);
    requestAnimationFrame(() => this.animate());
  },

  resume() {
    // Back from review: the same progress card, now for the import.
    this.phase = "progress";
    this.shown = 0;
    $("runView").hidden = false;
    $("progressCard").hidden = false;
    $("runCancel").disabled = false;
    this.timer = setInterval(() => this.poll(), 200);
    requestAnimationFrame(() => this.animate());
  },

  async poll() {
    const s = await api.run_state();
    if (!s || this.phase === "done" || this.phase === "review") return;
    if (s.phase === "review") {
      this.phase = "review";
      clearInterval(this.timer);
      Review.enter();
      return;
    }
    $("runTitle").textContent = s.title || "Working";
    $("runKicker").textContent = s.title === "Undoing" ? "UNDO" : V.task === "Sync Existing" ? "SYNC" : "CAPTIONS";
    $("runMsg").textContent = s.msg || "";
    $("runElapsed").textContent = fmtTime(s.elapsed);
    this.target = s.pct;
    this.stages(s.stages || [], s.pct);
    if (s.phase === "done") this.done(s);
  },

  animate() {
    // Ease the visible bar toward the reported percentage, as the Tk bar did.
    if (this.phase !== "progress") return;
    const gap = this.target - this.shown;
    this.shown = gap > 0 ? Math.min(this.target, this.shown + Math.max(0.25, gap * 0.12)) : this.target;
    $("runRing").style.strokeDashoffset = 465 * (1 - this.shown / 100);
    $("runPct").textContent = Math.round(this.shown) + "%";
    requestAnimationFrame(() => this.animate());
  },

  stages(list, pct) {
    const key = list.map((x) => x[0]).join("|");
    if (key !== this.stagesKey) {
      this.stagesKey = key;
      $("runStages").replaceChildren(...list.map(([name]) => {
        const li = document.createElement("li");
        li.innerHTML = `<span></span><em></em>`;
        li.firstChild.textContent = name;
        return li;
      }));
    }
    [...$("runStages").children].forEach((li, i) => {
      const start = list[i][1], end = i + 1 < list.length ? list[i + 1][1] : 100;
      const state = pct >= end ? "done" : pct >= start ? "now" : "todo";
      li.className = state;
      li.querySelector("em").textContent = state === "now" ? "running" : "";
    });
  },

  done(s) {
    this.phase = "done";
    clearInterval(this.timer);
    $("progressCard").hidden = true;
    $("doneCard").hidden = false;
    $("doneMark").classList.toggle("failed", !!s.failed);
    $("doneTitle").textContent = s.failed ? "One more step" : "Done";
    $("doneSave").hidden = !s.can_save;
    $("doneSavedTo").hidden = true;
    $("doneSteps").hidden = $("doneDetails").hidden = true;
    if (s.failed && s.notice) { this.notice(s); return; }
    const lines = String(s.message || "").split(/\r?\n/).map((l) => l.trim()).filter(Boolean);
    $("doneHeadline").textContent = lines[0] || "Done.";
    const body = [], meta = [];
    let saved = false;
    for (const ln of lines.slice(1)) {
      if (ln.replace(/\.$/, "").toLowerCase() === "project saved") { saved = true; continue; }
      const kv = doneMeta(ln);
      if (kv) meta.push(kv); else body.push(ln);
    }
    $("doneBody").replaceChildren(...body.map((ln) => {
      const li = document.createElement("li");
      const low = ln.toLowerCase();
      if (low.includes("could not") || low.includes("unavailable") || low.includes("never reported")) li.className = "warn";
      if (ln.startsWith("(")) li.className = "detail";
      li.textContent = ln;
      return li;
    }));
    const tiles = doneTiles(lines[0] || "", meta, saved, s.failed);
    $("doneTiles").replaceChildren(...tiles.map(([value, label, tone]) => {
      const t = document.createElement("div"), b = document.createElement("b"), sp = document.createElement("span");
      t.className = "done-tile" + (tone ? " " + tone : "");
      b.textContent = value; sp.textContent = label;
      t.append(b, sp);
      return t;
    }));
    if (tiles.length) { meta.splice(0, meta.length, ...meta.filter(([label]) => label !== "Timeline")); saved = false; }
    const dl = $("doneMeta");
    dl.replaceChildren();
    for (const [label, value] of meta) {
      const dt = document.createElement("dt"), dd = document.createElement("dd");
      dt.textContent = label; dd.textContent = value;
      dl.append(dt, dd);
    }
    if (saved) dl.insertAdjacentHTML("beforeend", `<div class="saved">${UI.icon("check")}Project saved</div>`);
    $("doneElapsed").textContent = (s.failed ? "Paused after " : "Finished in ") + fmtTime(s.elapsed_final ?? s.elapsed);
    setTimeout(() => $("doneClose").focus(), 300);
  },

  // A run that stopped: a calm heading that names the next step, what to do,
  // and the raw report folded away under "Show details".
  notice(s) {
    const n = s.notice;
    $("doneTitle").textContent = n.title;
    $("doneHeadline").textContent = n.message;
    $("doneTiles").replaceChildren();
    $("doneBody").replaceChildren();
    $("doneMeta").replaceChildren();
    $("doneStepList").replaceChildren(...(n.steps || []).map((step) => {
      const li = document.createElement("li");
      li.textContent = step;
      return li;
    }));
    $("doneSteps").hidden = !(n.steps || []).length;
    $("doneDetailsText").textContent = n.details || "";
    $("doneDetails").open = false;
    $("doneDetails").hidden = !n.details;
    $("doneCopy").textContent = "Copy details";
    $("doneElapsed").textContent = "Paused after " + fmtTime(s.elapsed_final ?? s.elapsed);
    setTimeout(() => $("doneClose").focus(), 300);
  },
};

function doneTiles(head, meta, saved, failed) {
  // Three summary tiles for a finished import: count, track, saved. Any other
  // report (undo, errors) keeps the plain lines.
  const m = !failed && head.match(/^(\d+) subtitle cues (re-timed and )?imported/);
  if (!m) return [];
  const track = head.match(/subtitle track (\d+)/);
  const timeline = (meta.find(([label]) => label === "Timeline") || [])[1];
  const tiles = [[m[1], m[2] ? "captions re-timed" : "captions imported", "gold"]];
  if (track) tiles.push(["Track " + track[1], timeline ? "on " + timeline : "subtitle track"]);
  else if (timeline) tiles.push([timeline, "timeline"]);
  if (saved) tiles.push(["Saved", "project saved", "green"]);
  return tiles;
}
function doneMeta(line) {
  // "Label: value" rows from Resolve's report, as App._done_meta reads them.
  const i = line.indexOf(":");
  if (i < 0) return null;
  const label = line.slice(0, i).trim(), value = line.slice(i + 1).trim();
  if (!label || !value || label.length > 18 || value.length > 80 || !/^\p{L}/u.test(label)) return null;
  if (/[.,;()]/.test(label)) return null;
  return [label, value];
}
function fmtTime(sec) {
  sec = Math.max(0, Math.round(Number(sec) || 0));
  return sec < 60 ? sec + "s" : Math.floor(sec / 60) + "m " + String(sec % 60).padStart(2, "0") + "s";
}

/* ── start ───────────────────────────────────────────────── */
window.addEventListener("pywebviewready", async () => {
  api = window.pywebview.api;
  init = await api.initial();
  Object.assign(V, init.values);
  UI.init(api, {
    onUpdate: renderUpdate,
    onKeyClosed: (hasKey) => { if (pending && hasKey) { const a = pending; pending = null; submit(a); } else pending = null; },
  }, init.hasKey);
  $("crumb").textContent = init.crumb ? "·  " + init.crumb : "";
  $("versionPill").textContent = "v" + init.version;
  buildNumbers();
  fillSelect($("trackSel"), init.items.length ? init.items : [""], V.chosen);
  fillSelect($("langSel"), init.languages, V.lang);
  fillSelect($("modelSel"), init.models || ["Scribe v2"], V.model || "Scribe v2");
  ["trackSel", "langSel", "modelSel"].forEach((id) => Dropdown.enhance($(id)));
  UI.hydrateIcons();
  bindControls();
  wirePresets();
  wireActions();
  render();
  document.body.classList.add("ready");
  if (init.needsKey && !init.hasKey) UI.openModal("keyModal");
  UI.checkUpdates();
});
