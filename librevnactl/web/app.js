"use strict";
(() => {
  const { XYChart, SmithChart, fmtFreq, sanitizeName, localStamp, markerColor, interpPair, series, el } = Charts;
  const $ = (id) => document.getElementById(id);

  // Key order mirrors TUI keys 1..9!
  const CHARTS = {
    smith: { key: "1", label: "Smith", title: "Smith · S11 / S22" },
    s11_db: { key: "2", label: "S11", title: "S11 · Return Loss (dB)", unit: " dB", dataKey: "s11db", limit: true, isDb: true },
    swr: { key: "3", label: "SWR", title: "SWR · S11", dataKey: "swr", fixedY: (lo, hi) => [1, Math.min(Math.max(hi, 2.5), 10)], fy: (v) => v.toFixed(2) },
    s21_db: { key: "4", label: "S21", title: "S21 · Transmission (dB)", unit: " dB", dataKey: "s21db", isDb: true },
    s22_db: { key: "5", label: "S22", title: "S22 · Port 2 Return Loss (dB)", unit: " dB", dataKey: "s22db", limit: true, isDb: true },
    s12_db: { key: "6", label: "S12", title: "S12 · Reverse Transmission (dB)", unit: " dB", dataKey: "s12db", isDb: true },
    impedance: { key: "7", label: "Imp", title: "Impedance S11 (Ω · R solid, X dashed)", unit: " Ω", keys: ["r", "x"] },
    group_delay: { key: "8", label: "Delay", title: "S21 Group Delay (ns)", unit: " ns", dataKey: "gd" },
    tdr: { key: "9", label: "TDR", title: "TDR · S11" },
    s11_phase: { key: "", label: "S11°", title: "S11 Phase (°)", unit: "°", dataKey: "s11ph" },
    s21_phase: { key: "", label: "S21°", title: "S21 Phase (°)", unit: "°", dataKey: "s21ph" },
  };
  const DEFAULT_CHARTS = ["smith", "s11_db", "s21_db", "swr"];

  const CAL_STEPS = [
    ["Open · Port 1", "Open", { port: 1 }],
    ["Short · Port 1", "Short", { port: 1 }],
    ["Load · Port 1", "Load", { port: 1 }],
    ["Open · Port 2", "Open", { port: 2 }],
    ["Short · Port 2", "Short", { port: 2 }],
    ["Load · Port 2", "Load", { port: 2 }],
    ["Through · Port 1 ↔ Port 2 (SOLT/SOLR)", "Through", { port1: 1, port2: 2 }],
    ["Isolation (optional · loads on P1 & P2)", "Isolation", {}],
    ["Reflect · Port 1 (TRL)", "Reflect", { port: 1 }],
    ["Reflect · Port 2 (TRL)", "Reflect", { port: 2 }],
    ["Line · Port 1 ↔ Port 2 (TRL)", "Line", { port1: 1, port2: 2 }],
  ];

  const NUMBER_RE = /^[+-]?(?:\d+(?:\.\d*)?|\.\d+)$/;

  const app = {
    actor: localStorage.getItem("librevna.actor") || `web-${Math.random().toString(36).slice(2, 6)}`,
    theme: ["dark", "light", "system"].includes(localStorage.getItem("librevna.theme")) ? localStorage.getItem("librevna.theme") : "dark",
    lock: sessionStorage.getItem("librevna.lock"),
    state: null, sweep: null, client: null, derived: null,
    charts: JSON.parse(localStorage.getItem("librevna.charts") || "null") || [...DEFAULT_CHARTS],
    showControls: localStorage.getItem("librevna.controls") !== "0",
    showActivity: localStorage.getItem("librevna.activity") === "1",
    maximizedId: null,
    focusedChartId: null,
    activeMarkerId: 1,
    yLocked: false,
    zoomX: null,
    hoverFreq: null,
    scanFreq: null,
    holdEnabled: false,
    holdKey: null,
    holdS11: null,
    holdS21: null,
    cards: {}, presets: [], cals: [], calkits: [],
    memories: new Map(), shown: new Map(), tdr: null, tdrBusy: false,
    // Sweep form dirty / auto-apply state
    swDirty: false,
    swValid: true,
    swApplying: false,
    // Modals
    calModalOpen: false,
    calTab: "load",
    calLoadIdx: 0,
    calStepIdx: 0,
    calKitIdx: 0,
    calBusy: false,
    lcStatus: null,
    markerModalOpen: false,
    markerModalIdx: 0,
    devInfoOpen: false,
    valModal: null,
    helpOpen: false,
  };
  localStorage.setItem("librevna.actor", app.actor);

  function toast(msg, err = false) {
    const b = $("toast");
    b.textContent = msg;
    b.className = `show${err ? " error" : ""}`;
    clearTimeout(toast.t);
    toast.t = setTimeout(() => { b.className = ""; }, err ? 6000 : 2500);
  }

  async function op(name, params = {}, { quiet = false } = {}) {
    const res = await fetch("/api/op", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ op: name, params, actor: app.actor, lock: app.lock || undefined }),
    });
    const body = await res.json().catch(() => ({ error: { code: "http", message: res.statusText } }));
    if (body.error) {
      if (!quiet) toast(`${name}: ${body.error.message}`, true);
      throw new Error(body.error.message);
    }
    return body.result;
  }

  const run = (name, params, msg) => op(name, params).then((r) => { if (msg) toast(msg); return r; }).catch(() => null);

  function syncInput(inp, val, force = false) {
    const text = val === null || val === undefined ? "" : String(val);
    if (force || (document.activeElement !== inp && inp.dataset.last !== text)) {
      inp.value = text;
      inp.dataset.last = text;
    }
  }

  function options(sel, items, selected) {
    const cur = sel.value;
    sel.replaceChildren(...items.map(([v, label]) => { const o = el("option", "", label); o.value = v; return o; }));
    sel.value = selected !== undefined ? selected : cur;
  }

  function parseFreq(raw) {
    const s = String(raw || "").trim().replace(/\s+/g, "").replace(/hz$/i, "");
    const m = /^([+-]?(?:\d+(?:\.\d*)?|\.\d+))([kmg])?$/i.exec(s);
    if (!m) return null;
    const mult = { k: 1e3, m: 1e6, g: 1e9 }[(m[2] || "").toLowerCase()] || 1;
    const hz = Number(m[1]) * mult;
    return Number.isFinite(hz) && hz >= 0 ? Math.round(hz) : null;
  }

  function fmtCompactFreq(hz) {
    if (!Number.isFinite(hz)) return "";
    const abs = Math.abs(hz);
    const trim = (v, d) => v.toFixed(d).replace(/\.?0+$/, "");
    if (abs >= 1e9) return `${trim(hz / 1e9, 6)}G`;
    if (abs >= 1e6) return `${trim(hz / 1e6, 4)}M`;
    if (abs >= 1e3) return `${trim(hz / 1e3, 3)}k`;
    return `${Math.round(hz)}`;
  }

  function getLimits(harmonicOverride = null) {
    const lim = app.state?.device?.limits || {
      min_hz: 0, max_hz: 6_000_000_000, max_harmonic_hz: 18_000_000_000,
      min_ifbw_hz: 6, max_ifbw_hz: 50_000, min_power_dbm: -40, max_power_dbm: 0,
    };
    const harm = harmonicOverride !== null ? harmonicOverride : !!$("sw-harm")?.checked;
    return { ...lim, effective_max_hz: harm ? lim.max_harmonic_hz : lim.max_hz };
  }

  const themeMedia = window.matchMedia ? window.matchMedia("(prefers-color-scheme: light)") : null;
  function applyTheme(theme) {
    app.theme = ["dark", "light", "system"].includes(theme) ? theme : "dark";
    const resolved = app.theme === "system" ? (themeMedia?.matches ? "light" : "dark") : app.theme;
    document.documentElement.dataset.theme = resolved;
    localStorage.setItem("librevna.theme", app.theme);
    const sel = $("theme-select");
    if (sel) sel.value = app.theme;
    renderToolbar();
    if (app.derived) redraw();
    else for (const c of Object.values(app.cards)) c.draw();
  }
  if (themeMedia) {
    themeMedia.addEventListener("change", () => { if (app.theme === "system") applyTheme("system"); });
  }

  function applyLayoutClasses() {
    const layout = $("layout");
    layout.classList.toggle("hide-controls", !app.showControls);
    layout.classList.toggle("show-activity", app.showActivity);
    $("toggle-controls").classList.toggle("active", app.showControls);
    $("toggle-activity").classList.toggle("active", app.showActivity);
    localStorage.setItem("librevna.controls", app.showControls ? "1" : "0");
    localStorage.setItem("librevna.activity", app.showActivity ? "1" : "0");
  }

  // -- Sweep & Regime coupled validation, dirty indicator, and seamless auto-apply ---------

  function syncSweepFormFromState(force = false) {
    const s = app.state?.settings;
    if (!s || s.start_hz === undefined) return;
    if (app.swDirty && !force) return;
    syncInput($("sw-start"), fmtCompactFreq(s.start_hz), force);
    syncInput($("sw-stop"), fmtCompactFreq(s.stop_hz), force);
    syncInput($("sw-center"), fmtCompactFreq(Math.round((s.start_hz + s.stop_hz) / 2)), force);
    syncInput($("sw-span"), fmtCompactFreq(s.stop_hz - s.start_hz), force);
    syncInput($("sw-points"), s.points, force);
    syncInput($("sw-ifbw"), fmtCompactFreq(s.ifbw_hz), force);
    syncInput($("sw-power"), s.power_dbm, force);
    syncInput($("sw-avg"), s.averaging || 1, force);
    syncInput($("sw-ports"), (s.excited_ports || [1, 2]).join(","), force);
    syncInput($("sw-refin"), s.ref_in || "internal", force);
    $("sw-log").checked = !!s.log_sweep;
    $("sw-harm").checked = !!s.harmonic;
    const step = (s.stop_hz - s.start_hz) / Math.max(1, s.points - 1);
    $("sw-note").textContent = `step ${fmtFreq(step, 3)} · ${s.points} pts`;
    clearSweepInvalidMarks();
    setSweepDirty(false, true);
  }

  function clearSweepInvalidMarks() {
    for (const id of ["sw-start", "sw-stop", "sw-center", "sw-span", "sw-points", "sw-ifbw", "sw-power", "sw-avg"]) {
      $(id).classList.remove("invalid", "dirty");
    }
    const msg = $("sw-range-msg");
    msg.textContent = "";
    msg.classList.remove("err");
  }

  function clampFrequencyRange(start, stop, anchor, prevSpan, lim) {
    const minF = lim.min_hz;
    const maxF = lim.effective_max_hz;
    const minSpan = 1000;
    let f0 = start, f1 = stop;
    if (anchor === "start") {
      f0 = Math.max(minF, Math.min(maxF - minSpan, f0));
      if (!(f1 > f0)) f1 = Math.min(maxF, f0 + Math.max(minSpan, prevSpan));
      if (!(f1 > f0)) f0 = Math.max(minF, f1 - minSpan);
    } else if (anchor === "stop") {
      f1 = Math.max(minF + minSpan, Math.min(maxF, f1));
      if (!(f0 < f1)) f0 = Math.max(minF, f1 - Math.max(minSpan, prevSpan));
      if (!(f0 < f1)) f1 = Math.min(maxF, f0 + minSpan);
    } else {
      const span = Math.max(minSpan, Math.min(maxF - minF, f1 - f0));
      const ctr = Math.max(minF + span / 2, Math.min(maxF - span / 2, (f0 + f1) / 2));
      f0 = Math.round(ctr - span / 2);
      f1 = Math.round(ctr + span / 2);
    }
    return [Math.max(minF, Math.round(f0)), Math.min(maxF, Math.round(f1))];
  }

  function readAndValidateSweep(changedId = null, { fixate = false } = {}) {
    const s = app.state?.settings || {
      start_hz: 100_000, stop_hz: 6_000_000_000, points: 501, ifbw_hz: 5000,
      power_dbm: -10, averaging: 1, excited_ports: [1, 2], ref_in: "internal",
      log_sweep: false, harmonic: false,
    };
    const lim = getLimits();
    const prevSpan = Math.max(1000, (s.stop_hz || 6e9) - (s.start_hz || 1e5));
    let f0 = parseFreq($("sw-start").value);
    let f1 = parseFreq($("sw-stop").value);
    let ctr = parseFreq($("sw-center").value);
    let span = parseFreq($("sw-span").value);

    const msgEl = $("sw-range-msg");
    const errors = [];
    for (const id of ["sw-start", "sw-stop", "sw-center", "sw-span", "sw-points", "sw-ifbw", "sw-power", "sw-avg"]) {
      $(id).classList.remove("invalid");
    }

    // Live-couple Start/Stop <-> Center/Span without clobbering sibling inputs mid-keystroke;
    // on commit (fixate=true: change/Enter/Apply), auto-fixate & clamp into valid hardware bounds.
    if (changedId === "sw-start" && f0 !== null) {
      if (fixate) {
        const curStop = f1 !== null ? f1 : s.stop_hz;
        [f0, f1] = clampFrequencyRange(f0, curStop, "start", prevSpan, lim);
        syncInput($("sw-start"), fmtCompactFreq(f0), true);
        syncInput($("sw-stop"), fmtCompactFreq(f1), true);
      }
      if (f1 !== null && f0 < f1 && f1 <= lim.effective_max_hz) {
        syncInput($("sw-center"), fmtCompactFreq(Math.round((f0 + f1) / 2)), true);
        syncInput($("sw-span"), fmtCompactFreq(f1 - f0), true);
      }
    } else if (changedId === "sw-stop" && f1 !== null) {
      if (fixate) {
        const curStart = f0 !== null ? f0 : s.start_hz;
        [f0, f1] = clampFrequencyRange(curStart, f1, "stop", prevSpan, lim);
        syncInput($("sw-start"), fmtCompactFreq(f0), true);
        syncInput($("sw-stop"), fmtCompactFreq(f1), true);
      }
      if (f0 !== null && f0 < f1 && f1 <= lim.effective_max_hz) {
        syncInput($("sw-center"), fmtCompactFreq(Math.round((f0 + f1) / 2)), true);
        syncInput($("sw-span"), fmtCompactFreq(f1 - f0), true);
      }
    } else if (changedId === "sw-center" && ctr !== null) {
      const useSpan = span !== null && span > 0 ? span : prevSpan;
      if (fixate || (ctr >= lim.min_hz && ctr <= lim.effective_max_hz)) {
        [f0, f1] = clampFrequencyRange(ctr - useSpan / 2, ctr + useSpan / 2, "center", useSpan, lim);
        syncInput($("sw-start"), fmtCompactFreq(f0), true);
        syncInput($("sw-stop"), fmtCompactFreq(f1), true);
        if (fixate) {
          syncInput($("sw-center"), fmtCompactFreq(Math.round((f0 + f1) / 2)), true);
          syncInput($("sw-span"), fmtCompactFreq(f1 - f0), true);
        }
      }
    } else if (changedId === "sw-span" && span !== null && span > 0) {
      const useCtr = ctr !== null ? ctr : (s.start_hz + s.stop_hz) / 2;
      if (fixate || span >= 1000) {
        [f0, f1] = clampFrequencyRange(useCtr - span / 2, useCtr + span / 2, "span", span, lim);
        syncInput($("sw-start"), fmtCompactFreq(f0), true);
        syncInput($("sw-stop"), fmtCompactFreq(f1), true);
        if (fixate) {
          syncInput($("sw-center"), fmtCompactFreq(Math.round((f0 + f1) / 2)), true);
          syncInput($("sw-span"), fmtCompactFreq(f1 - f0), true);
        }
      }
    } else if (changedId === "sw-harm" && f0 !== null && f1 !== null) {
      [f0, f1] = clampFrequencyRange(f0, f1, "center", f1 - f0, lim);
      syncInput($("sw-start"), fmtCompactFreq(f0), true);
      syncInput($("sw-stop"), fmtCompactFreq(f1), true);
      syncInput($("sw-center"), fmtCompactFreq(Math.round((f0 + f1) / 2)), true);
      syncInput($("sw-span"), fmtCompactFreq(f1 - f0), true);
    } else if (fixate && f0 !== null && f1 !== null) {
      [f0, f1] = clampFrequencyRange(f0, f1, "center", prevSpan, lim);
      syncInput($("sw-start"), fmtCompactFreq(f0), true);
      syncInput($("sw-stop"), fmtCompactFreq(f1), true);
      syncInput($("sw-center"), fmtCompactFreq(Math.round((f0 + f1) / 2)), true);
      syncInput($("sw-span"), fmtCompactFreq(f1 - f0), true);
    }

    if (f0 === null) { $("sw-start").classList.add("invalid"); errors.push("invalid start freq"); }
    if (f1 === null) { $("sw-stop").classList.add("invalid"); errors.push("invalid stop freq"); }
    if (changedId === "sw-center" && ctr === null) { $("sw-center").classList.add("invalid"); errors.push("invalid center"); }
    if (changedId === "sw-span" && (span === null || span <= 0)) { $("sw-span").classList.add("invalid"); errors.push("span must be > 0"); }
    if (f0 !== null && f1 !== null && !(f0 < f1)) {
      $("sw-start").classList.add("invalid");
      $("sw-stop").classList.add("invalid");
      errors.push("start must be < stop");
    }
    if (f1 !== null && f1 > lim.effective_max_hz) {
      $("sw-stop").classList.add("invalid");
      errors.push(`max ${fmtCompactFreq(lim.effective_max_hz)}${!$("sw-harm").checked ? " (enable Harmonic for >6G)" : ""}`);
    }

    const pts = Number($("sw-points").value);
    if (!Number.isInteger(pts) || pts < 2 || pts > 50000) { $("sw-points").classList.add("invalid"); errors.push("points 2..50000"); }
    const ifbw = parseFreq($("sw-ifbw").value);
    if (ifbw === null || ifbw < lim.min_ifbw_hz || ifbw > lim.max_ifbw_hz) {
      $("sw-ifbw").classList.add("invalid");
      errors.push(`IFBW ${lim.min_ifbw_hz}..${fmtCompactFreq(lim.max_ifbw_hz)}`);
    }
    const pwr = Number($("sw-power").value);
    if (!Number.isFinite(pwr) || pwr < lim.min_power_dbm || pwr > lim.max_power_dbm) {
      $("sw-power").classList.add("invalid");
      errors.push(`power ${lim.min_power_dbm}..${lim.max_power_dbm} dBm`);
    }
    const avg = Number($("sw-avg").value);
    if (!Number.isInteger(avg) || avg < 1 || avg > 64) { $("sw-avg").classList.add("invalid"); errors.push("avg 1..64"); }

    const ports = $("sw-ports").value.split(",").map(Number);
    const refIn = $("sw-refin").value;
    const logSweep = $("sw-log").checked;
    const harmonic = $("sw-harm").checked;

    const valid = errors.length === 0;
    msgEl.textContent = errors.length ? errors.join(" · ") : (f0 !== null && f1 !== null && pts >= 2 ? `step ${fmtFreq((f1 - f0) / Math.max(1, pts - 1), 3)}` : "");
    msgEl.classList.toggle("err", !valid);

    // Detect whether anything differs from live device state
    const dirty = !valid
      || f0 !== s.start_hz
      || f1 !== s.stop_hz
      || pts !== s.points
      || ifbw !== s.ifbw_hz
      || Math.abs(pwr - s.power_dbm) > 1e-6
      || avg !== (s.averaging || 1)
      || ports.join(",") !== (s.excited_ports || [1, 2]).join(",")
      || refIn !== (s.ref_in || "internal")
      || logSweep !== !!s.log_sweep
      || harmonic !== !!s.harmonic;

    $("sw-start").classList.toggle("dirty", valid && f0 !== s.start_hz);
    $("sw-stop").classList.toggle("dirty", valid && f1 !== s.stop_hz);
    $("sw-points").classList.toggle("dirty", valid && pts !== s.points);
    $("sw-ifbw").classList.toggle("dirty", valid && ifbw !== s.ifbw_hz);
    $("sw-power").classList.toggle("dirty", valid && Math.abs(pwr - s.power_dbm) > 1e-6);
    $("sw-avg").classList.toggle("dirty", valid && avg !== (s.averaging || 1));

    setSweepDirty(dirty, valid);
    return valid ? {
      start: f0, stop: f1, points: pts, ifbw, power_dbm: pwr,
      averaging: avg, excited_ports: ports, ref_in: refIn,
      log_sweep: logSweep, harmonic,
    } : null;
  }

  function setSweepDirty(dirty, valid) {
    app.swDirty = dirty;
    app.swValid = valid;
    const btn = $("sw-apply");
    $("sw-dirty-badge").classList.toggle("hidden", !dirty);
    $("sw-revert").classList.toggle("hidden", !dirty);
    btn.disabled = !dirty || !valid || app.swApplying;
    btn.classList.toggle("warn", dirty && valid);
    btn.classList.toggle("primary", false);
    btn.textContent = app.swApplying ? "Applying…" : (!valid ? "Invalid" : (dirty ? "Apply regime" : "Applied ✓"));
  }

  async function commitSweep(changedId = null, { quietSuccess = false } = {}) {
    if (app.swApplying) return false;
    const params = readAndValidateSweep(changedId, { fixate: true });
    if (!params) return false;
    if (!app.swDirty) return true;
    app.swApplying = true;
    setSweepDirty(true, true);
    try {
      await op("configure", params);
      app.swDirty = false;
      syncSweepFormFromState(true);
      if (!quietSuccess) toast("Applied sweep regime.");
      return true;
    } catch (_) {
      return false;
    } finally {
      app.swApplying = false;
      setSweepDirty(app.swDirty, app.swValid);
    }
  }

  // -- TUI-style Quick Value Modal (with k/M/G instant unit submit) ------------------------

  function openValueModal(spec) {
    app.valModal = spec;
    $("vm-title").textContent = spec.title;
    $("vm-hint").textContent = spec.hint || "";
    $("vm-error").textContent = "";
    const inp = $("vm-input");
    inp.value = spec.value ?? "";
    const unitsBox = $("vm-units");
    if (spec.units && spec.units.length) {
      unitsBox.classList.remove("hidden");
      unitsBox.replaceChildren(...spec.units.map(([label, suffix]) => {
        const b = el("button", "warn", label);
        b.onclick = () => submitValueModal(inp.value.trim().replace(/[a-z]+$/i, "") + suffix);
        return b;
      }));
    } else {
      unitsBox.classList.add("hidden");
      unitsBox.replaceChildren();
    }
    const delBtn = $("vm-delete");
    if (delBtn) {
      delBtn.classList.toggle("hidden", !spec.onDelete);
      delBtn.onclick = async () => {
        const fn = spec.onDelete;
        closeValueModal();
        if (fn) await fn();
      };
    }
    $("val-modal").classList.remove("hidden");
    inp.focus();
    inp.select();
  }

  function closeValueModal() {
    app.valModal = null;
    $("val-modal").classList.add("hidden");
  }

  async function submitValueModal(rawText) {
    const spec = app.valModal;
    if (!spec) return;
    try {
      const parsed = spec.parse(rawText.trim());
      closeValueModal();
      await spec.onApply(parsed);
    } catch (err) {
      $("vm-error").textContent = err.message || String(err);
      $("vm-input").focus();
    }
  }

  function openQuickField(field) {
    const s = app.state?.settings;
    if (!s || s.start_hz === undefined) return;
    const lim = getLimits(!!s.harmonic);
    const freqUnits = [["kHz", "k"], ["MHz", "M"], ["GHz", "G"]];
    const ifbwUnits = [["Hz", ""], ["kHz", "k"]];
    const parseF = (t) => {
      const v = parseFreq(t);
      if (v === null) throw new Error("Enter a frequency like 5.8G, 400M, or 500k");
      return v;
    };
    const specs = {
      center: {
        title: "Center Frequency",
        value: fmtCompactFreq(Math.round((s.start_hz + s.stop_hz) / 2)),
        hint: "Type number then k / M / G (e.g. 5.8 then G submits immediately).",
        units: freqUnits,
        parse: parseF,
        onApply: (v) => run("configure", { center: v }, `Center = ${fmtFreq(v, 3)}`),
      },
      span: {
        title: "Frequency Span",
        value: fmtCompactFreq(s.stop_hz - s.start_hz),
        hint: "Type number then k / M / G (e.g. 400 then M).",
        units: freqUnits,
        parse: (t) => { const v = parseF(t); if (v <= 0) throw new Error("Span must be positive"); return v; },
        onApply: (v) => run("configure", { span: v }, `Span = ${fmtFreq(v, 3)}`),
      },
      start: {
        title: "Start Frequency",
        value: fmtCompactFreq(s.start_hz),
        hint: `Range ${fmtCompactFreq(lim.min_hz)} – ${fmtCompactFreq(lim.effective_max_hz)}.`,
        units: freqUnits,
        parse: parseF,
        onApply: (v) => {
          const [f0, f1] = clampFrequencyRange(v, s.stop_hz, "start", s.stop_hz - s.start_hz, lim);
          return run("configure", { start: f0, stop: f1 }, `Start = ${fmtFreq(f0, 3)}`);
        },
      },
      stop: {
        title: "Stop Frequency",
        value: fmtCompactFreq(s.stop_hz),
        hint: `Range ${fmtCompactFreq(lim.min_hz)} – ${fmtCompactFreq(lim.effective_max_hz)}.`,
        units: freqUnits,
        parse: parseF,
        onApply: (v) => {
          const [f0, f1] = clampFrequencyRange(s.start_hz, v, "stop", s.stop_hz - s.start_hz, lim);
          return run("configure", { start: f0, stop: f1 }, `Stop = ${fmtFreq(f1, 3)}`);
        },
      },
      ifbw: {
        title: "IF Bandwidth",
        value: fmtCompactFreq(s.ifbw_hz),
        hint: `${lim.min_ifbw_hz} Hz – ${fmtCompactFreq(lim.max_ifbw_hz)} (narrower = cleaner, slower).`,
        units: ifbwUnits,
        parse: (t) => {
          const v = parseF(t);
          if (v < lim.min_ifbw_hz || v > lim.max_ifbw_hz) throw new Error(`IFBW must be ${lim.min_ifbw_hz}..${lim.max_ifbw_hz} Hz`);
          return v;
        },
        onApply: (v) => run("configure", { ifbw: v }, `IFBW = ${fmtFreq(v, 2)}`),
      },
      power_dbm: {
        title: "Excitation Power (dBm)",
        value: String(s.power_dbm),
        hint: `${lim.min_power_dbm} to ${lim.max_power_dbm} dBm.`,
        units: [],
        parse: (t) => {
          const v = Number(t);
          if (!Number.isFinite(v) || v < lim.min_power_dbm || v > lim.max_power_dbm) throw new Error(`Enter ${lim.min_power_dbm}..${lim.max_power_dbm} dBm`);
          return v;
        },
        onApply: (v) => run("configure", { power_dbm: v }, `Power = ${v} dBm`),
      },
      points: {
        title: "Sweep Points",
        value: String(s.points),
        hint: "2..4501 hardware (>4501 auto-segmented; e.g. 501 or 2k).",
        units: [],
        parse: (t) => {
          const v = parsePointsText(t);
          if (v === null) throw new Error("Enter integer 2..50000 (e.g. 501 or 2k)");
          return v;
        },
        onApply: (v) => run("configure", { points: v }, `Points = ${v}`),
      },
      averaging: {
        title: "Complex Averaging",
        value: String(s.averaging || 1),
        hint: "1..64 sweeps averaged in complex domain.",
        units: [],
        parse: (t) => {
          const v = Number(t);
          if (!Number.isInteger(v) || v < 1 || v > 64) throw new Error("Enter integer 1..64");
          return v;
        },
        onApply: (v) => run("configure", { averaging: v }, `Averaging = ${v}`),
      },
      dut_name: {
        title: "DUT Name",
        value: String(s.dut_name || ""),
        hint: "Included in Touchstone (.s2p/.s1p) & PNG filenames + headers (blank to clear).",
        units: [],
        parse: (t) => {
          const v = t.trim();
          if (v.length > 80) throw new Error("DUT name must be at most 80 characters");
          return v;
        },
        onApply: (v) => run("configure", { dut_name: v }, v ? `DUT = ${v}` : "Cleared DUT name."),
      },
    };
    if (specs[field]) openValueModal(specs[field]);
  }

  function currentExportMeta() {
    const sw = app.sweep;
    const s = app.state?.settings || {};
    const dutInp = $("dut-name");
    const dutName = dutInp ? dutInp.value.trim() : String(s.dut_name || "").trim();
    return {
      dutName,
      startHz: sw?.start_hz ?? s.start_hz,
      stopHz: sw?.stop_hz ?? s.stop_hz,
      points: sw?.points ?? s.points,
    };
  }

  function updateExportLinks() {
    const meta = currentExportMeta();
    const dut = sanitizeName(meta.dutName) || "vna";
    const parts = [dut, localStamp()];
    if (Number.isFinite(meta.startHz) && Number.isFinite(meta.stopHz)) {
      parts.push(`${Charts.fmtCompactFreq(meta.startHz)}-${Charts.fmtCompactFreq(meta.stopHz)}`);
    }
    if (meta.points) parts.push(`${meta.points}pt`);
    const preview = `${parts.join("_")}.s2p`;
    const prevEl = $("export-preview");
    if (prevEl) {
      prevEl.textContent = preview;
      prevEl.title = `Touchstone filename preview: ${preview}`;
    }
    const dutQuery = meta.dutName ? `&dut=${encodeURIComponent(meta.dutName)}` : "";
    const s2p = $("export-s2p");
    const s1p = $("export-s1p");
    if (s2p) s2p.href = `/api/export?source=live&ports=2${dutQuery}`;
    if (s1p) s1p.href = `/api/export?source=live&ports=1${dutQuery}`;
  }

  async function commitDutName({ quiet = false } = {}) {
    const inp = $("dut-name");
    if (!inp) return;
    const val = inp.value.trim();
    const cur = String(app.state?.settings?.dut_name || "").trim();
    updateExportLinks();
    if (val === cur) return;
    await run("configure", { dut_name: val }, quiet ? null : (val ? `DUT = ${val}` : "Cleared DUT name."));
  }

  // -- RF derivation & chart orchestration -------------------------------------------------

  function derive(sw) {
    const f = sw.frequencies_hz, n = f.length, z0 = sw.z0_ohm || 50;
    const normPairs = (arr) => arr.map((p) => (p ? p : [NaN, NaN]));
    const db = (arr) => arr.map((p) => (p ? 20 * Math.log10(Math.max(Math.hypot(p[0], p[1]), 1e-12)) : NaN));
    const ph = (arr) => arr.map((p) => (p ? Math.atan2(p[1], p[0]) * 180 / Math.PI : NaN));
    const s11p = normPairs(sw.s11), s21p = normPairs(sw.s21), s22p = normPairs(sw.s22);
    const s11db = db(sw.s11), s21db = db(sw.s21), s12db = db(sw.s12), s22db = db(sw.s22);
    const swr = sw.s11.map((p) => {
      if (!p) return NaN;
      const m = Math.min(Math.hypot(p[0], p[1]), 0.99999);
      return (1 + m) / (1 - m);
    });
    const r = [], x = [];
    for (const p of sw.s11) {
      if (!p) { r.push(NaN); x.push(NaN); continue; }
      const [re, im] = p;
      const dr = 1 - re, di = -im, d = Math.max(dr * dr + di * di, 1e-18);
      const zr = z0 * ((1 + re) * dr + im * di) / d;
      const zi = z0 * (im * dr - (1 + re) * di) / d;
      r.push(Math.max(-500, Math.min(500, zr)));
      x.push(Math.max(-500, Math.min(500, zi)));
    }
    const unwrapped = sw.s21.map((p) => (p ? Math.atan2(p[1], p[0]) : NaN));
    for (let i = 1; i < n; i++) {
      if (!Number.isFinite(unwrapped[i]) || !Number.isFinite(unwrapped[i - 1])) continue;
      let d = unwrapped[i] - unwrapped[i - 1];
      while (d > Math.PI) d -= 2 * Math.PI;
      while (d < -Math.PI) d += 2 * Math.PI;
      unwrapped[i] = unwrapped[i - 1] + d;
    }
    const gd = unwrapped.map((_, i) => {
      const a = Math.max(0, i - 2), b = Math.min(n - 1, i + 2);
      if (!Number.isFinite(unwrapped[a]) || !Number.isFinite(unwrapped[b])) return NaN;
      const df = f[b] - f[a];
      return df > 0 ? -(unwrapped[b] - unwrapped[a]) / (2 * Math.PI * df) * 1e9 : NaN;
    });
    return { f, z0, s11: s11p, s21: s21p, s22: s22p, s11db, s21db, s12db, s22db, swr, r, x, s11ph: ph(sw.s11), s21ph: ph(sw.s21), gd };
  }

  function evalMarkerAt(d, freqHz) {
    if (!d || !d.f.length || freqHz < d.f[0] || freqHz > d.f[d.f.length - 1]) return null;
    const [re11, im11] = interpPair(d.f, d.s11, freqHz);
    const [re21, im21] = interpPair(d.f, d.s21, freqHz);
    if (!Number.isFinite(re11) || !Number.isFinite(im11)) return null;
    const mag11 = Math.hypot(re11, im11);
    const mag21 = Number.isFinite(re21) && Number.isFinite(im21) ? Math.hypot(re21, im21) : NaN;
    const s11db = 20 * Math.log10(Math.max(mag11, 1e-12));
    const s21db = Number.isFinite(mag21) ? 20 * Math.log10(Math.max(mag21, 1e-12)) : NaN;
    const mClamped = Math.min(mag11, 0.99999);
    const swr = (1 + mClamped) / (1 - mClamped);
    const dr = 1 - re11, di = -im11, denom = Math.max(dr * dr + di * di, 1e-18);
    const r = Math.max(-500, Math.min(500, d.z0 * ((1 + re11) * dr + im11 * di) / denom));
    const x = Math.max(-500, Math.min(500, d.z0 * (im11 * dr - (1 + re11) * di) / denom));
    return { freq: freqHz, s11db, s21db, swr, r, x };
  }

  function setMarkerFreq(id, freqHz) {
    const mid = Math.max(1, Math.min(8, Number(id) || 1));
    app.activeMarkerId = mid;
    const existing = (app.state?.markers || []).filter((m) => m.id !== mid);
    existing.push({ id: mid, frequency_hz: Number(freqHz), label: `M${mid}` });
    existing.sort((a, b) => a.id - b.id);
    return run("markers", { markers: existing });
  }

  function removeMarkerById(id) {
    const mid = Number(id) || app.activeMarkerId;
    const remaining = (app.state?.markers || []).filter((m) => m.id !== mid);
    if (app.activeMarkerId === mid) {
      app.activeMarkerId = remaining.length ? remaining[0].id : 1;
    }
    return run("markers", { markers: remaining }, `Removed M${mid}.`);
  }

  function clearAllMarkers() {
    app.activeMarkerId = 1;
    return run("markers", { markers: [] }, "Cleared all markers.");
  }

  function openMarkerFreqModal(id, { onAfter = null } = {}) {
    const mid = Math.max(1, Math.min(4, Number(id) || 1));
    app.activeMarkerId = mid;
    const cur = (app.state?.markers || []).find((m) => m.id === mid);
    const s = app.state?.settings || {};
    const initVal = cur
      ? fmtCompactFreq(cur.frequency_hz)
      : (s.start_hz !== undefined && s.stop_hz !== undefined ? fmtCompactFreq(Math.round((s.start_hz + s.stop_hz) / 2)) : "");
    openValueModal({
      title: `Marker M${mid} Frequency`,
      value: initVal,
      hint: "Type number then k / M / G (e.g. 5.8 then G). Leave blank or enter 'off' to remove.",
      units: [["kHz", "k"], ["MHz", "M"], ["GHz", "G"]],
      parse: (t) => {
        const raw = t.trim();
        if (!raw || /^(off|none|del|delete|clear)$/i.test(raw)) return { action: "delete" };
        const hz = parseFreq(raw);
        if (hz === null || hz > 20_000_000_000) throw new Error("Enter a frequency like 5.8G, 400M, or blank to delete");
        return { action: "set", hz };
      },
      onDelete: cur ? async () => {
        await removeMarkerById(mid);
        if (onAfter) onAfter();
      } : null,
      onApply: async (res) => {
        if (res.action === "delete") {
          await removeMarkerById(mid);
        } else {
          await setMarkerFreq(mid, res.hz);
          toast(`Set M${mid} = ${fmtFreq(res.hz, 4)}`);
        }
        if (onAfter) onAfter();
      },
    });
  }

  function placeMarker(freq, { shift = false } = {}) {
    const id = shift ? 2 : app.activeMarkerId;
    setMarkerFreq(id, freq);
  }

  function stepActiveMarker(delta) {
    if (!app.derived || !app.derived.f.length) return;
    const f = app.derived.f;
    const mid = app.activeMarkerId;
    const cur = (app.state?.markers || []).find((m) => m.id === mid);
    let idx = cur ? nearestIdx(f, cur.frequency_hz) : Math.floor(f.length / 2);
    idx = Math.max(0, Math.min(f.length - 1, idx + delta));
    setMarkerFreq(mid, f[idx]);
  }

  function hwZoom(factor) {
    const s = app.state?.settings;
    if (!s || s.start_hz === undefined) return;
    const lim = getLimits(!!s.harmonic);
    const activeM = (app.state?.markers || []).find((m) => m.id === app.activeMarkerId) || (app.state?.markers || [])[0];
    const ctr = activeM ? activeM.frequency_hz : (s.start_hz + s.stop_hz) / 2;
    const span = Math.max(1000, Math.min(lim.effective_max_hz - lim.min_hz, (s.stop_hz - s.start_hz) * factor));
    const [f0, f1] = clampFrequencyRange(ctr - span / 2, ctr + span / 2, "center", span, lim);
    run("configure", { start: f0, stop: f1 }, factor < 1 ? "Zoomed in." : "Zoomed out.");
  }

  function hwPan(fraction) {
    const s = app.state?.settings;
    if (!s || s.start_hz === undefined) return;
    const lim = getLimits(!!s.harmonic);
    const span = s.stop_hz - s.start_hz;
    const start = Math.max(lim.min_hz, Math.min(lim.effective_max_hz - span, s.start_hz + span * fraction));
    run("configure", { start: Math.round(start), stop: Math.round(start + span) }, fraction < 0 ? "Panned left." : "Panned right.");
  }

  function centerOnMarker(markerId = app.activeMarkerId) {
    const mk = (app.state?.markers || []).find((m) => m.id === markerId) || (app.state?.markers || [])[0];
    if (!mk) return false;
    run("configure", { center: Math.round(mk.frequency_hz) }, `Centered on M${mk.id} (${fmtFreq(mk.frequency_hz, 3)}).`);
    return true;
  }

  function cyclePorts() {
    const cur = (app.state?.settings?.excited_ports || [1, 2]).join(",");
    const next = cur === "1,2" ? [1] : (cur === "1" ? [2] : [1, 2]);
    run("configure", { excited_ports: next }, `Excited ports: ${next.join(",")}`);
  }

  function shiftDbCharts(delta, mode) {
    app.yLocked = true;
    for (const [id, card] of Object.entries(app.cards)) {
      if (CHARTS[id]?.isDb && card instanceof XYChart) {
        card.opts.lockAfterFit = true;
        if (mode === "ref") card.shiftY(delta);
        else card.scaleY(delta);
      }
    }
    renderToolbar();
  }

  function broadcastHover(freq) {
    app.hoverFreq = freq;
    for (const [id, card] of Object.entries(app.cards)) {
      if (id === "tdr") continue;
      card.setSyncX(freq);
    }
  }

  function setSharedZoomX(range) {
    app.zoomX = range;
    for (const [id, card] of Object.entries(app.cards)) {
      if (id !== "smith" && id !== "tdr" && card.setZoomX) card.setZoomX(range);
    }
    renderToolbar();
  }

  function toggleMaximize(id) {
    app.maximizedId = app.maximizedId === id ? null : id;
    const grid = $("grid");
    grid.classList.toggle("has-maximized", app.maximizedId !== null);
    for (const [cid, card] of Object.entries(app.cards)) {
      card.setMaximized(cid === app.maximizedId);
    }
  }

  function updateGridClass() {
    const grid = $("grid");
    const n = Object.keys(app.cards).length;
    grid.className = n <= 4 ? `count-${Math.max(1, n)}` : "count-many";
    if (app.maximizedId && app.cards[app.maximizedId]) {
      grid.classList.add("has-maximized");
    } else {
      app.maximizedId = null;
    }
  }

  function rebuildCards() {
    const grid = $("grid");
    for (const c of Object.values(app.cards)) c.destroy();
    app.cards = {};
    for (const id of app.charts) {
      const spec = CHARTS[id];
      if (!spec) continue;
      const common = {
        id,
        onHover: id === "tdr" ? null : broadcastHover,
        onPick: id === "tdr" ? null : placeMarker,
        onEditMarker: id === "tdr" ? null : (mid) => openMarkerFreqModal(mid),
        onMaximize: () => toggleMaximize(id),
        onFocus: () => { app.focusedChartId = id; },
        onNotify: toast,
        getExportMeta: currentExportMeta,
      };
      if (id === "smith") {
        app.cards[id] = new SmithChart(grid, spec.title, common);
      } else {
        const isFreq = id !== "tdr";
        const card = new XYChart(grid, spec.title, {
          ...common,
          unit: spec.unit || "",
          fixedY: spec.fixedY,
          yFormat: spec.fy,
          xFormat: isFreq ? undefined : ((v) => `${v.toFixed(2)} m`),
          formatMarkerValue: id === "impedance" ? (fx, vis, interp) => {
            const rv = vis[0] ? interp(vis[0].x, vis[0].y, fx) : NaN;
            const xv = vis[1] ? interp(vis[1].x, vis[1].y, fx) : NaN;
            return (Number.isFinite(rv) && Number.isFinite(xv)) ? `${rv.toFixed(1)}${xv >= 0 ? "+" : "−"}${Math.abs(xv).toFixed(1)}jΩ` : "";
          } : null,
          lockAfterFit: app.yLocked,
          onZoomX: isFreq ? setSharedZoomX : null,
          onResetZoom: isFreq ? () => { app.yLocked = false; renderToolbar(); } : null,
        });
        if (isFreq && app.zoomX) card.setZoomX(app.zoomX);
        app.cards[id] = card;
      }
      if (id === app.maximizedId) app.cards[id].setMaximized(true);
    }
    updateGridClass();
    renderToolbar();
    redraw();
  }

  function toggleChart(id) {
    if (!CHARTS[id]) return;
    if (app.charts.includes(id)) {
      if (app.charts.length > 1) {
        app.charts = app.charts.filter((x) => x !== id);
        if (app.maximizedId === id) app.maximizedId = null;
      }
    } else {
      app.charts.push(id);
    }
    localStorage.setItem("librevna.charts", JSON.stringify(app.charts));
    rebuildCards();
    if (id === "tdr") refreshTDR();
  }

  function fitAndLockAll() {
    app.yLocked = true;
    for (const card of Object.values(app.cards)) {
      if (card instanceof XYChart) {
        card.lockedY = null;
        card.opts.lockAfterFit = true;
      }
    }
    redraw();
    for (const card of Object.values(app.cards)) {
      if (card instanceof XYChart && card.lastY) {
        card.lockedY = [...card.lastY];
        card._updateResetBtn();
      }
    }
    renderToolbar();
    toast("Fitted & locked every chart Y-axis.");
  }

  function toggleAutoFit() {
    app.yLocked = !app.yLocked;
    for (const card of Object.values(app.cards)) {
      if (card instanceof XYChart) {
        card.opts.lockAfterFit = app.yLocked;
        card.lockedY = app.yLocked && card.lastY ? [...card.lastY] : null;
        card._updateResetBtn();
      }
    }
    renderToolbar();
    redraw();
  }

  function resetAllScales() {
    app.yLocked = false;
    app.zoomX = null;
    for (const card of Object.values(app.cards)) {
      if (card instanceof XYChart) {
        card.opts.lockAfterFit = false;
        card.lockedY = null;
        card.zoomX = null;
        card.lastY = null;
        card._updateResetBtn();
      } else if (card instanceof SmithChart) {
        card.resetZoom();
      }
    }
    renderToolbar();
    redraw();
  }

  function jumpMarkerBest(which, markerId = app.activeMarkerId) {
    if (!app.derived) return;
    const d = app.derived;
    let idx = -1;
    for (let i = 0; i < d.f.length; i++) {
      const val = which === "s11" ? d.s11db[i] : d.s21db[i];
      if (!Number.isFinite(val)) continue;
      if (idx < 0 || (which === "s11" ? val < d.s11db[idx] : val > d.s21db[idx])) idx = i;
    }
    if (idx >= 0) setMarkerFreq(markerId, d.f[idx]);
  }

  function renderToolbar() {
    const toggles = Object.entries(CHARTS).map(([id, spec]) => {
      const btn = el("button", app.charts.includes(id) ? "active" : "");
      btn.append(document.createTextNode(spec.label));
      if (spec.key) btn.append(el("kbd", "", spec.key));
      btn.title = `${spec.title}${spec.key ? ` (${spec.key})` : ""}`;
      btn.onclick = () => toggleChart(id);
      return btn;
    });
    $("chart-toggles").replaceChildren(...toggles);

    const actions = [];
    const placedIds = new Set((app.state?.markers || []).map((m) => m.id));
    for (const mid of [1, 2, 3, 4]) {
      const b = el("button", app.activeMarkerId === mid ? "active" : "", `M${mid}`);
      if (placedIds.has(mid)) {
        const dot = el("i", "mkr-dot");
        dot.style.background = markerColor(mid);
        b.append(dot);
      }
      b.title = `Click selects M${mid} · Click again or Shift+${mid} to type exact frequency`;
      b.onclick = () => {
        if (app.activeMarkerId === mid) {
          openMarkerFreqModal(mid);
        } else {
          app.activeMarkerId = mid;
          renderToolbar();
        }
      };
      actions.push(b);
    }
    const freqBtn = el("button", "", `Set M${app.activeMarkerId}`);
    freqBtn.title = `Type exact frequency for M${app.activeMarkerId} (Shift+${app.activeMarkerId})`;
    freqBtn.onclick = () => openMarkerFreqModal(app.activeMarkerId);
    const mkrSetup = el("button", "", "Markers");
    mkrSetup.append(el("kbd", "", "M"));
    mkrSetup.title = "Open Marker Setup (M · Shift+1–4 sets M1–M4 frequency directly)";
    mkrSetup.onclick = openMarkerModal;
    const clrMkr = el("button", "", "Clr");
    clrMkr.append(el("kbd", "", "X"));
    clrMkr.title = "Clear all shared markers (X)";
    clrMkr.onclick = clearAllMarkers;
    actions.push(freqBtn, mkrSetup, clrMkr, el("span", "bar-sep"));

    const fitToggle = el("button", app.yLocked ? "active" : "", app.yLocked ? "Y: Locked" : "Y: Auto");
    fitToggle.append(el("kbd", "", "F"));
    fitToggle.title = "Toggle continuous Y Auto-Fit vs Locked (F)";
    fitToggle.onclick = toggleAutoFit;

    const fitNow = el("button", "", "Fit & Lock");
    fitNow.append(el("kbd", "", "A"));
    fitNow.title = "One-shot Fit & Lock every chart (A)";
    fitNow.onclick = fitAndLockAll;

    const resetBtn = el("button", "", "Reset");
    resetBtn.append(el("kbd", "", "V"));
    resetBtn.title = "Reset all X/Y zoom and scales (V)";
    resetBtn.onclick = resetAllScales;

    const holdBtn = el("button", app.holdEnabled ? "active" : "", "Hold");
    holdBtn.append(el("kbd", "", "H"));
    holdBtn.title = "Toggle peak/min trace hold overlay (H; press c to clear)";
    holdBtn.onclick = () => { app.holdEnabled = !app.holdEnabled; renderToolbar(); redraw(); };

    actions.push(fitToggle, fitNow, resetBtn, holdBtn);

    if (app.zoomX) {
      actions.push(el("span", "bar-sep"));
      const applyHw = el("button", "primary", `Sweep ${fmtFreq(app.zoomX[0], 2)}–${fmtFreq(app.zoomX[1], 2)}`);
      applyHw.title = "Apply zoomed frequency span to LibreVNA hardware sweep for full point resolution";
      applyHw.onclick = async () => {
        const [f0, f1] = app.zoomX;
        const r = await run("configure", { start: Math.round(f0), stop: Math.round(f1) }, "Applied zoomed span to hardware sweep.");
        if (r) setSharedZoomX(null);
      };
      const clrZoom = el("button", "", "100%");
      clrZoom.title = "Reset frequency zoom";
      clrZoom.onclick = () => setSharedZoomX(null);
      actions.push(applyHw, clrZoom);
    }

    $("chart-actions").replaceChildren(...actions);
  }

  function nearestIdx(xs, x) {
    let lo = 0, hi = xs.length - 1;
    if (hi < 0) return -1;
    while (hi - lo > 1) {
      const mid = (lo + hi) >> 1;
      if (xs[mid] < x) lo = mid; else hi = mid;
    }
    return Math.abs(xs[lo] - x) <= Math.abs(xs[hi] - x) ? lo : hi;
  }

  function shouldShowScanCursor() {
    if (!app.state?.acquisition?.running || !app.derived?.f?.length) return false;
    const pts = app.derived.f.length;
    if (pts >= 1500) return true;
    const dur = app.state.acquisition.sweep_duration_s;
    if (dur !== null && dur !== undefined) return dur >= 1.5;
    const s = app.state.settings || {};
    const ifbw = Math.max(1, s.ifbw_hz || 5000);
    const nPorts = Math.max(1, (s.excited_ports || [1, 2]).length);
    const est = pts * nPorts * ((1 / ifbw) + ((s.dwell_us || 0) * 1e-6) + 0.0003);
    return est >= 1.5;
  }

  function redraw() {
    if (!app.derived) return;
    const d = app.derived;
    const markers = (app.state?.markers || []).map((m) => ({
      id: m.id,
      x: m.frequency_hz,
      label: `M${m.id}${m.label && m.label !== `M${m.id}` ? ":" + m.label : ""}`,
    }));
    const thr = (app.state?.settings?.view?.threshold_db) ?? -10;
    const overlays = [...app.shown.values()];
    const scanX = shouldShowScanCursor() ? app.scanFreq : null;

    let bestS11 = -1, peakS21 = -1, bestS22 = -1, peakS12 = -1;
    for (let i = 0; i < d.f.length; i++) {
      if (Number.isFinite(d.s11db[i]) && (bestS11 < 0 || d.s11db[i] < d.s11db[bestS11])) bestS11 = i;
      if (Number.isFinite(d.s21db[i]) && (peakS21 < 0 || d.s21db[i] > d.s21db[peakS21])) peakS21 = i;
      if (Number.isFinite(d.s22db[i]) && (bestS22 < 0 || d.s22db[i] < d.s22db[bestS22])) bestS22 = i;
      if (Number.isFinite(d.s12db[i]) && (peakS12 < 0 || d.s12db[i] > d.s12db[peakS12])) peakS12 = i;
    }

    for (const [id, card] of Object.entries(app.cards)) {
      if (id === "smith") {
        const traces = [{ name: "S11", color: series(0), gamma: d.s11 }];
        if (d.s22.some(([re, im]) => Number.isFinite(re) && (re !== 0 || im !== 0))) traces.push({ name: "S22", color: series(1), gamma: d.s22 });
        overlays.forEach((ov, i) => traces.push({ name: ov.name, color: series((i + 2) % 4), dash: true, gamma: ov.derived.s11 }));
        card.set({ traces, f: d.f, z0: d.z0, markers, scanX });
      } else if (id === "impedance") {
        card.set({
          series: [
            { name: "R (Ω)", color: series(0), x: d.f, y: d.r },
            { name: "X (Ω)", color: series(1), dash: true, x: d.f, y: d.x },
          ],
          markers,
          scanX,
          subtitle: `Z0=${d.z0}Ω`,
        });
      } else if (id === "tdr") {
        if (app.tdr) {
          card.set({
            series: [{ name: `${app.tdr.quantity} (${app.tdr.unit})`, color: series(0), x: app.tdr.distance_m, y: app.tdr.values }],
            subtitle: `${app.tdr.mode} · res ${(app.tdr.resolution_m * 100).toFixed(1)} cm`,
          });
        }
      } else {
        const key = CHARTS[id].dataKey;
        const sList = [{ name: "live", color: series(0), x: d.f, y: d[key] }];
        if (app.holdEnabled && id === "s11_db" && app.holdS11 && app.holdS11.length === d.f.length) {
          sList.push({ name: "min hold", color: series(1), dash: true, x: d.f, y: app.holdS11 });
        }
        if (app.holdEnabled && id === "s21_db" && app.holdS21 && app.holdS21.length === d.f.length) {
          sList.push({ name: "peak hold", color: series(1), dash: true, x: d.f, y: app.holdS21 });
        }
        overlays.forEach((ov, i) => sList.push({ name: ov.name, color: series((i + 2) % 4), dash: true, x: ov.derived.f, y: ov.derived[key] }));
        let sub = "";
        if (id === "s11_db" && bestS11 >= 0) sub = `min ${d.s11db[bestS11].toFixed(2)} dB @ ${fmtFreq(d.f[bestS11], 3)}`;
        else if (id === "s21_db" && peakS21 >= 0) sub = `max ${d.s21db[peakS21].toFixed(2)} dB @ ${fmtFreq(d.f[peakS21], 3)}`;
        else if (id === "s22_db" && bestS22 >= 0) sub = `min ${d.s22db[bestS22].toFixed(2)} dB @ ${fmtFreq(d.f[bestS22], 3)}`;
        else if (id === "s12_db" && peakS12 >= 0) sub = `max ${d.s12db[peakS12].toFixed(2)} dB @ ${fmtFreq(d.f[peakS12], 3)}`;
        else if (id === "swr" && bestS11 >= 0) sub = `min ${d.swr[bestS11].toFixed(2)} @ ${fmtFreq(d.f[bestS11], 3)}`;
        card.set({ series: sList, markers, scanX, limit: CHARTS[id].limit ? { y: thr, label: `${thr} dB` } : null, subtitle: sub });
      }
    }

    const padNum = (v, dec, w) => Number.isFinite(v) ? v.toFixed(dec).padStart(w, " ") : "    ---";
    const roNodes = [];
    if (bestS11 >= 0) {
      const swrStr = d.swr[bestS11] >= 100 ? ">99.9" : padNum(d.swr[bestS11], 2, 5);
      roNodes.push(el("span", "ro-field", `Best S11: ${padNum(d.s11db[bestS11], 2, 7)} dB  SWR ${swrStr} @ ${fmtFreq(d.f[bestS11], 4).padStart(11, " ")}`));
    }
    if (peakS21 >= 0) {
      roNodes.push(el("span", "ro-field", `Peak S21: ${padNum(d.s21db[peakS21], 2, 7)} dB @ ${fmtFreq(d.f[peakS21], 4).padStart(11, " ")}`));
    }
    const sortedMarkers = [...markers].sort((a, b) => a.id - b.id);
    if (d.f.length) {
      const evMap = new Map();
      for (const mk of sortedMarkers) {
        const ev = evalMarkerAt(d, mk.x);
        if (!ev) continue;
        evMap.set(mk.id, ev);
        const sp = el("span", "ro-field ro-marker", `M${mk.id} @ ${fmtFreq(ev.freq, 4).padStart(11, " ")}: S11 ${padNum(ev.s11db, 2, 7)} dB  S21 ${padNum(ev.s21db, 2, 7)} dB`);
        sp.style.color = markerColor(mk.id);
        sp.title = `Click to set M${mk.id} exact frequency (Shift+${mk.id})`;
        sp.onclick = () => openMarkerFreqModal(mk.id);
        roNodes.push(sp);
      }
      const p1 = evMap.get(1);
      const p2 = evMap.get(2);
      if (p1 && p2) {
        const df = p2.freq - p1.freq;
        const ds11 = p2.s11db - p1.s11db;
        const ds21 = p2.s21db - p1.s21db;
        if (Number.isFinite(ds11) && Number.isFinite(ds21)) {
          roNodes.push(el("span", "ro-field ro-delta", `Δ(M2−M1): ${df >= 0 ? "+" : ""}${fmtFreq(df, 3)}  ΔS11 ${ds11 >= 0 ? "+" : ""}${ds11.toFixed(2)} dB  ΔS21 ${ds21 >= 0 ? "+" : ""}${ds21.toFixed(2)} dB`));
        }
      }
    }
    const dutName = String(app.state?.settings?.dut_name || "").trim();
    if (dutName) roNodes.push(el("span", "ro-field", `DUT: ${dutName}`));
    roNodes.push(el("span", "ro-field muted", `Cal: ${(app.sweep?.cal_interpolation || "none").toUpperCase()} · Z0=${d.z0}Ω`));
    $("readout").replaceChildren(...roNodes);
  }

  async function refreshTDR() {
    if (!app.charts.includes("tdr") || app.tdrBusy || !app.sweep) return;
    app.tdrBusy = true;
    try {
      app.tdr = await op("tdr", { param: "s11" }, { quiet: true });
      redraw();
    } catch (_) {
    } finally {
      app.tdrBusy = false;
    }
  }

  function onProgress(p) {
    const n = p.points;
    const sameGrid = app.sweep && app.sweep.start_hz === p.start_hz && app.sweep.stop_hz === p.stop_hz && app.sweep.points === n;
    if (!sameGrid) {
      const freqs = new Array(n);
      const f0 = p.start_hz, f1 = p.stop_hz;
      for (let i = 0; i < n; i++) {
        const t = n > 1 ? i / (n - 1) : 0;
        freqs[i] = p.log_sweep && f0 > 0 ? f0 * Math.pow(f1 / f0, t) : f0 + (f1 - f0) * t;
      }
      app.sweep = {
        start_hz: f0, stop_hz: f1, points: n,
        frequencies_hz: freqs,
        s11: new Array(n).fill(null),
        s21: new Array(n).fill(null),
        s12: new Array(n).fill(null),
        s22: new Array(n).fill(null),
        cal_interpolation: p.cal_interpolation,
        z0_ohm: p.z0_ohm || 50,
      };
    }
    const off = p.offset;
    for (let i = 0; i < p.frequencies_hz.length && off + i < n; i++) {
      app.sweep.frequencies_hz[off + i] = p.frequencies_hz[i];
      app.sweep.s11[off + i] = p.s11[i];
      app.sweep.s21[off + i] = p.s21[i];
      app.sweep.s12[off + i] = p.s12[i];
      app.sweep.s22[off + i] = p.s22[i];
    }
    app.sweep.cal_interpolation = p.cal_interpolation;
    app.sweep.z0_ohm = p.z0_ohm || 50;
    app.scanFreq = p.cursor_hz;
    app.derived = derive(app.sweep);
    redraw();
  }

  function onSweep(sw) {
    const gridKey = `${sw.start_hz}:${sw.stop_hz}:${sw.points}`;
    app.sweep = sw;
    app.scanFreq = sw.stop_hz;
    app.derived = derive(sw);
    if (app.holdKey !== gridKey || !app.holdS11) {
      app.holdKey = gridKey;
      app.holdS11 = [...app.derived.s11db];
      app.holdS21 = [...app.derived.s21db];
    } else {
      for (let i = 0; i < app.derived.s11db.length; i++) {
        if (app.derived.s11db[i] < app.holdS11[i]) app.holdS11[i] = app.derived.s11db[i];
        if (app.derived.s21db[i] > app.holdS21[i]) app.holdS21[i] = app.derived.s21db[i];
      }
    }
    redraw();
    if (app.markerModalOpen) renderMarkerModal();
    updateExportLinks();
    refreshTDR();
  }

  // -- Keyboard-First Marker Setup Modal ---------------------------------------------------

  function openMarkerModal() {
    app.markerModalOpen = true;
    app.markerModalIdx = Math.max(0, Math.min(3, (app.activeMarkerId || 1) - 1));
    $("marker-modal").classList.remove("hidden");
    renderMarkerModal();
    $("mm-list").focus();
  }

  function closeMarkerModal() {
    app.markerModalOpen = false;
    $("marker-modal").classList.add("hidden");
  }

  function renderMarkerModal() {
    if (!app.markerModalOpen) return;
    const d = app.derived;
    const byId = new Map((app.state?.markers || []).map((m) => [m.id, m]));
    const list = $("mm-list");
    const evalById = new Map();
    list.replaceChildren(...[1, 2, 3, 4].map((mid, idx) => {
      const m = byId.get(mid);
      const col = markerColor(mid);
      const li = el("li", `${idx === app.markerModalIdx ? "selected" : ""} ${m ? "active-cal" : ""}`);
      const badge = el("span", "badge", mid === app.activeMarkerId ? "▸" : " ");
      badge.style.color = col;
      const name = el("span", "name", `M${mid}`);
      name.style.color = col;
      let metaText = "(off — press Enter to set frequency, or m/n)";
      const ev = m ? evalMarkerAt(d, m.frequency_hz) : null;
      if (ev) {
        evalById.set(mid, ev);
        const swrS = ev.swr >= 100 ? ">99.9" : ev.swr.toFixed(2);
        metaText = `${fmtFreq(ev.freq, 4)}  ·  S11 ${ev.s11db.toFixed(2)} dB  ·  SWR ${swrS}  ·  S21 ${ev.s21db.toFixed(2)} dB  ·  Z ${ev.r.toFixed(1)}${ev.x >= 0 ? "+" : "−"}${Math.abs(ev.x).toFixed(1)}jΩ`;
      } else if (m) {
        metaText = `${fmtFreq(m.frequency_hz, 4)}  (outside current sweep span)`;
      }
      const rowBtns = el("span", "row-actions");
      const editB = el("button", "mini-btn", "Freq");
      editB.title = `Set exact frequency for M${mid}`;
      editB.onclick = (ev) => { ev.stopPropagation(); app.markerModalIdx = idx; app.activeMarkerId = mid; openMarkerFreqModal(mid, { onAfter: renderMarkerModal }); };
      rowBtns.append(editB);
      if (m) {
        const delB = el("button", "mini-btn danger", "×");
        delB.title = `Remove M${mid}`;
        delB.onclick = (ev) => { ev.stopPropagation(); removeMarkerById(mid); $("mm-msg").textContent = `Removed M${mid}.`; };
        rowBtns.append(delB);
      }
      li.append(badge, name, el("span", "meta", metaText), rowBtns);
      li.onclick = () => { app.markerModalIdx = idx; app.activeMarkerId = mid; renderToolbar(); renderMarkerModal(); list.focus(); };
      li.ondblclick = () => { app.markerModalIdx = idx; app.activeMarkerId = mid; openMarkerFreqModal(mid, { onAfter: renderMarkerModal }); };
      return li;
    }));

    const deltaEl = $("mm-delta");
    if (evalById.has(1) && evalById.has(2)) {
      const p1 = evalById.get(1), p2 = evalById.get(2);
      const df = p2.freq - p1.freq;
      const ds11 = p2.s11db - p1.s11db;
      const ds21 = p2.s21db - p1.s21db;
      deltaEl.textContent = `Δ(M2−M1): ${df >= 0 ? "+" : ""}${fmtFreq(df, 4)}  ·  ΔS11 ${ds11 >= 0 ? "+" : ""}${ds11.toFixed(2)} dB  ·  ΔS21 ${ds21 >= 0 ? "+" : ""}${ds21.toFixed(2)} dB`;
    } else {
      deltaEl.textContent = "Place both M1 and M2 to show Δ(M2−M1). All markers synchronize live with the TUI.";
    }

    const keys = [["1–4/↑↓/jk", "select"], ["Enter/e", "set freq"], ["m/n", "best S11/peak S21"], ["c", "center"], ["d/x", "delete"], ["X", "clear"], ["Esc", "close"]];
    $("mm-keybar").replaceChildren(...keys.map(([k, desc]) => {
      const sp = el("span");
      sp.append(el("kbd", "", k), document.createTextNode(` ${desc}`));
      return sp;
    }));
  }

  // -- Parallel Tabbed Calibration Manager Modal -------------------------------------------

  function calMsg(text, err = false) {
    const elMsg = $("cm-msg");
    elMsg.textContent = text;
    elMsg.classList.toggle("err", err);
  }

  function hasMeas(type, extra) {
    const meas = app.state?.calibration?.info?.measurements || [];
    return meas.find((m) => {
      if (m.type !== type) return false;
      if (extra.port && m.port !== extra.port) return false;
      if (extra.port1 && !((m.port1 === extra.port1 && m.port2 === extra.port2) || (m.port1 === extra.port2 && m.port2 === extra.port1))) return false;
      return true;
    }) || null;
  }

  function openCalModal(tab = "load") {
    app.calModalOpen = true;
    syncLibreCalGridFromState();
    $("cal-modal").classList.remove("hidden");
    switchCalTab(tab);
    refreshCalLists(true);
  }

  function closeCalModal() {
    app.calModalOpen = false;
    $("cal-modal").classList.add("hidden");
  }

  function switchCalTab(tab) {
    if (!["load", "librecal", "calibrate", "save"].includes(tab)) return;
    app.calTab = tab;
    for (const btn of document.querySelectorAll("#cal-modal .tab-btn")) {
      btn.classList.toggle("active", btn.dataset.tab === tab);
    }
    for (const pane of document.querySelectorAll("#cal-modal .tab-pane")) {
      pane.classList.toggle("hidden", pane.dataset.pane !== tab);
    }
    renderCalModal();
    if (tab === "load") $("cm-load-list").focus();
    else if (tab === "librecal") { refreshLibreCalStatus(true); $("cm-lc-run").focus(); }
    else if (tab === "calibrate") $("cm-steps-list").focus();
    else $("cm-kit-list").focus();
  }

  async function refreshLibreCalStatus(quiet = false) {
    const res = await op("librecal_status", {}, { quiet: true }).catch(() => null);
    if (res) {
      app.lcStatus = res;
      const sel = $("cm-lc-coeff");
      const cur = sel.value || "FACTORY";
      const sets = res.coeff_sets?.length ? res.coeff_sets : ["FACTORY"];
      sel.replaceChildren(...sets.map((name) => {
        const o = document.createElement("option");
        o.value = name; o.textContent = name;
        return o;
      }));
      sel.value = sets.includes(cur) ? cur : sets[0];
    }
    renderCalModal();
    if (!quiet && res) {
      if (res.connected) calMsg(`LibreCAL SN ${res.serial}: ${res.temperature_c.toFixed(1)}°C (${res.stabilized ? "STABLE" : "HEATING"}).`);
      else if (res.error) calMsg(res.error.message, true);
      else calMsg("No LibreCAL detected on USB.");
    }
  }

  async function refreshCalLists(quiet = false) {
    const [cRes, kRes, lcRes] = await Promise.all([
      op("cal_list", {}, { quiet: true }).catch(() => null),
      op("calkit_list", {}, { quiet: true }).catch(() => null),
      op("librecal_status", {}, { quiet: true }).catch(() => null),
    ]);
    if (cRes) app.cals = cRes.calibrations || [];
    if (kRes) app.calkits = kRes.calkits || [];
    if (lcRes) {
      app.lcStatus = lcRes;
      const sel = $("cm-lc-coeff");
      const cur = sel.value || "FACTORY";
      const sets = lcRes.coeff_sets?.length ? lcRes.coeff_sets : ["FACTORY"];
      sel.replaceChildren(...sets.map((name) => {
        const o = document.createElement("option");
        o.value = name; o.textContent = name;
        return o;
      }));
      sel.value = sets.includes(cur) ? cur : sets[0];
    }
    const activeSrc = app.state?.calibration?.source;
    if (activeSrc && app.cals.length) {
      const idx = app.cals.findIndex((c) => c.path === activeSrc);
      if (idx >= 0) app.calLoadIdx = idx;
    }
    app.calLoadIdx = Math.max(0, Math.min(Math.max(0, app.cals.length - 1), app.calLoadIdx));
    app.calKitIdx = Math.max(0, Math.min(Math.max(0, app.calkits.length - 1), app.calKitIdx));
    renderCalModal();
    if (!quiet) calMsg(`Found ${app.cals.length} .cal file(s), ${app.calkits.length} .calkit file(s).`);
    else calMsg(`Ready — ${app.cals.length} .cal file(s). Enter/l loads · 2 LibreCAL · 3 Manual · 4 Save/Kit.`);
  }

  function sanitizeSetupName(raw) {
    return String(raw || "").trim().replace(/[^A-Za-z0-9._-]+/g, "_").replace(/_+/g, "_").replace(/^[._-]+|[._-]+$/g, "").slice(0, 48);
  }

  function parsePointsText(raw) {
    const clean = String(raw || "").trim().toLowerCase().replace(/[,_]/g, "");
    if (!clean) return null;
    const mult = clean.endsWith("k") ? 1000 : 1;
    const num = Number(mult === 1000 ? clean.slice(0, -1) : clean);
    if (!Number.isFinite(num)) return null;
    const iv = Math.round(num * mult);
    return (iv >= 2 && iv <= 50000) ? iv : null;
  }

  function syncLibreCalGridFromState() {
    const s = app.state?.settings || {};
    if (s.start_hz !== undefined) $("cm-lc-start").value = fmtCompactFreq(s.start_hz);
    if (s.stop_hz !== undefined) $("cm-lc-stop").value = fmtCompactFreq(s.stop_hz);
    if (s.points !== undefined) $("cm-lc-points").value = String(s.points);
    if (s.ifbw_hz !== undefined) $("cm-lc-ifbw").value = fmtCompactFreq(s.ifbw_hz);
    updateLibreCalPreview();
  }

  function updateLibreCalPreview() {
    const p1 = $("cm-lc-p1").value;
    const p2 = $("cm-lc-p2").value;
    const ports = [];
    if (p1 !== "unused") ports.push(1);
    if (p2 !== "unused") ports.push(2);
    const calType = ports.length === 2 ? "SOLT" : "OSL";
    const s = app.state?.settings || {};
    const f0 = parseFreq($("cm-lc-start").value) ?? s.start_hz ?? 1e5;
    const f1 = parseFreq($("cm-lc-stop").value) ?? s.stop_hz ?? 6e9;
    const pts = parsePointsText($("cm-lc-points").value) ?? s.points ?? 501;
    const fname = defaultCalFileName(
      { type: calType, ports: ports.length ? ports : [1, 2], setup: $("cm-lc-setup").value, info: { start_hz: f0, stop_hz: f1, points: pts } },
      s,
    );
    const warn = pts > 4501 ? " ⚠ >4501 segmented" : "";
    $("cm-lc-preview").textContent = `→ ${fname}${warn}`;
  }

  function defaultCalFileName(cal, s) {
    const cinfo = cal.info || {};
    const ports = (cal.ports?.length ? cal.ports : (s.excited_ports || [1, 2])).join("");
    const f0 = fmtFreq(cinfo.start_hz ?? s.start_hz ?? 0, 2).replace(/\s+/g, "").replace(".", "_");
    const f1 = fmtFreq(cinfo.stop_hz ?? s.stop_hz ?? 0, 2).replace(/\s+/g, "").replace(".", "_");
    const pts = cinfo.points || s.points || 501;
    const base = `${cal.type || "SOLT"}_${ports}_${f0}-${f1}_${pts}pt.cal`;
    const slug = sanitizeSetupName(cal.setup || "");
    return slug ? `${slug}_${base}` : base;
  }

  async function commitCalSetup(text) {
    const val = (text ?? "").trim();
    const ok = await runCalOp(
      "cal_setup",
      { setup: val, save_file: true },
      val ? `Renamed current calibration setup → "${val}" (metadata saved).` : "Cleared current calibration setup name.",
      { refresh: true },
    );
    if (ok) {
      $("cm-save-name").value = "";
      renderCalModal();
    }
    return ok;
  }

  function parsePortSelect(val) {
    if (val === "auto" || val === "unused") return val;
    return Number(val);
  }

  async function detectLibreCalPorts() {
    if (app.calBusy) return;
    app.calBusy = true;
    calMsg("Auto-detecting LibreCAL port wiring…");
    try {
      const res = await op("librecal_detect_ports", {}, { quiet: true });
      if (res) {
        $("cm-lc-p1").value = String(res.port1);
        $("cm-lc-p2").value = String(res.port2);
        updateLibreCalPreview();
        const msg = `Detected: VNA P1 → ${res.port1}, VNA P2 → ${res.port2}.`;
        calMsg(msg);
        toast(msg);
      }
    } catch (err) {
      calMsg(err.message, true);
      toast(`detect: ${err.message}`, true);
    } finally {
      app.calBusy = false;
    }
  }

  async function runLibreCalAuto() {
    if (app.calBusy) return;
    const f0 = parseFreq($("cm-lc-start").value);
    const f1 = parseFreq($("cm-lc-stop").value);
    const pts = parsePointsText($("cm-lc-points").value);
    const ifbw = parseFreq($("cm-lc-ifbw").value);
    if (f0 === null || f1 === null || !(f0 < f1)) {
      calMsg("Enter valid Start < Stop frequencies for calibration.", true);
      return;
    }
    if (pts === null) {
      calMsg("Enter valid calibration points (2..50000, <=4501 single hardware sweep).", true);
      return;
    }
    if (ifbw === null) {
      calMsg("Enter a valid IFBW (e.g. 1k or 5k).", true);
      return;
    }
    app.calBusy = true;
    app.lcLastState = "";
    app.lcLastError = "";
    renderCalModal();
    const setupVal = $("cm-lc-setup").value.trim();
    const params = {
      start: f0,
      stop: f1,
      points: pts,
      ifbw,
      port1: parsePortSelect($("cm-lc-p1").value),
      port2: parsePortSelect($("cm-lc-p2").value),
      coeff_set: $("cm-lc-coeff").value || "FACTORY",
      sweeps: Number($("cm-lc-sweeps").value || 3),
      setup: setupVal,
      include_isolation: $("cm-lc-iso").checked,
      save: $("cm-lc-save").checked,
      allow_unstable_temp: $("cm-lc-unstable").checked,
      replace: true,
    };
    calMsg("Running automatic LibreCAL calibration…");
    try {
      const res = await op("cal_librecal", params, { quiet: true });
      await refreshCalLists(true);
      const saved = res?.saved ? `Saved ${res.saved.split("/").pop()}` : "Active in memory";
      app.lcLastState = saved;
      const msg = `LibreCAL auto-calibration complete & active! ${saved}.`;
      calMsg(msg);
      toast(msg);
    } catch (err) {
      app.lcLastError = err.message;
      calMsg(err.message, true);
      toast(`LibreCAL: ${err.message}`, true);
    } finally {
      app.calBusy = false;
      renderCalModal();
    }
  }

  async function switchLibreCalVerify(std) {
    if (app.calBusy) return;
    const p1 = parsePortSelect($("cm-lc-p1").value);
    const p2 = parsePortSelect($("cm-lc-p2").value);
    if (std === "NONE") {
      await runCalOp("librecal_port", { reset: true }, "LibreCAL ports reset to NONE.");
      await refreshLibreCalStatus(true);
      return;
    }
    if (std === "THROUGH") {
      if (typeof p1 !== "number" || typeof p2 !== "number" || p1 === p2) {
        calMsg("Select two distinct LibreCAL ports for THROUGH.", true);
        return;
      }
      await runCalOp("librecal_port", { port: p1, standard: "THROUGH", dest: p2 }, `LibreCAL P${p1}↔P${p2} → THROUGH.`);
      await refreshLibreCalStatus(true);
      return;
    }
    const targets = [p1, p2].filter((p) => typeof p === "number");
    if (!targets.length) {
      calMsg("Select at least one LibreCAL port first.", true);
      return;
    }
    app.calBusy = true;
    try {
      for (const p of targets) {
        await op("librecal_port", { port: p, standard: std }, { quiet: true });
      }
      const msg = `LibreCAL P${targets.join(",P")} → ${std}.`;
      calMsg(msg);
      toast(msg);
      await refreshLibreCalStatus(true);
    } catch (err) {
      calMsg(err.message, true);
      toast(err.message, true);
    } finally {
      app.calBusy = false;
    }
  }

  async function runCalOp(name, params, okMsg, { refresh = false } = {}) {
    if (app.calBusy) return false;
    app.calBusy = true;
    calMsg(`Running ${name}…`);
    try {
      await op(name, params, { quiet: true });
      if (refresh) await refreshCalLists(true);
      calMsg(okMsg);
      toast(okMsg);
      renderCalModal();
      return true;
    } catch (err) {
      calMsg(err.message, true);
      toast(`${name}: ${err.message}`, true);
      return false;
    } finally {
      app.calBusy = false;
    }
  }

  function renderCalModal() {
    if (!app.calModalOpen) return;
    const cal = app.state?.calibration || {};
    const cinfo = cal.info || {};
    const calkit = cinfo.calkit || {};
    const activeSrc = cal.source || "";
    const setupName = cal.setup || "";
    const statusParts = [
      `Active cal: ${cal.enabled ? "ON" : "OFF"}`,
      `${cal.type || "None"} [${(cal.ports || []).join(",")}]`,
      (cal.interpolation || "none").toUpperCase(),
    ];
    if (cinfo.start_hz !== undefined && cinfo.start_hz !== null) {
      statusParts.push(`${fmtFreq(cinfo.start_hz, 2)}–${fmtFreq(cinfo.stop_hz, 2)} (${cinfo.points || 0} pts)`);
    }
    if (setupName) statusParts.push(`Setup: ${setupName}`);
    if (activeSrc) statusParts.push(`File: ${activeSrc.split("/").pop()}`);
    $("cm-status").textContent = statusParts.join("  ·  ");

    // Tab 1: Load list
    const loadList = $("cm-load-list");
    if (!app.cals.length) {
      loadList.replaceChildren(el("li", "empty", "No .cal files found in library or ./calibrations — Upload (u), 2 LibreCAL, or 3 Manual."));
    } else {
      app.calLoadIdx = Math.max(0, Math.min(app.cals.length - 1, app.calLoadIdx));
      loadList.replaceChildren(...app.cals.map((c, idx) => {
        const isCur = activeSrc && c.path === activeSrc;
        const li = el("li", `${idx === app.calLoadIdx ? "selected" : ""} ${isCur ? "active-cal" : ""}`);
        const rng = (c.start_hz != null && c.stop_hz != null) ? `${fmtFreq(c.start_hz, 2)}–${fmtFreq(c.stop_hz, 2)}` : "?";
        const ports = (c.ports || []).join(",");
        const isEcal = String(c.calkit_manufacturer || "").startsWith("LibreCAL");
        const tag = isEcal ? "eCal" : (c.in_library ? "lib" : "dir");
        const label = c.setup ? `${c.name}.cal (${c.setup})` : `${c.name}.cal`;
        li.append(
          el("span", "badge", isCur ? "★" : " "),
          el("span", "name", label),
          el("span", "meta", `${c.type || "?"}[${ports}]  ${rng}  ${c.points || 0}pt  [${tag}]`),
        );
        li.onclick = () => { app.calLoadIdx = idx; renderCalModal(); loadList.focus(); };
        li.ondblclick = () => { app.calLoadIdx = idx; loadSelectedCal(); };
        return li;
      }));
      loadList.children[app.calLoadIdx]?.scrollIntoView({ block: "nearest" });
    }

    // Tab 2: LibreCAL status + live progress
    const lc = app.lcStatus;
    const lcBox = $("cm-lc-status");
    if (!lc) {
      lcBox.textContent = "Checking LibreCAL status…";
    } else if (lc.connected) {
      const pStates = Object.entries(lc.port_states || {}).map(([p, st]) => `P${p}:${st}`).join("  ");
      lcBox.textContent =
        `LibreCAL ${lc.stabilized ? "READY (STABLE)" : "HEATING UP"}  ·  SN ${lc.serial}  ·  FW ${lc.firmware}  ·  via ${lc.transport}\n` +
        `Temperature: ${Number(lc.temperature_c).toFixed(1)} °C  ·  Heater: ${Number(lc.heater_power_w).toFixed(2)} W  ·  Ports: ${pStates}` +
        (lc.factory_delay_warning ? "\nWarning: Early-batch serial (check factory THRU coefficients)." : "");
    } else if (lc.detected) {
      lcBox.textContent = `LibreCAL detected on USB ${lc.location || ""} (${lc.tty || lc.devnode || ""}) — no r/w access.\nRun: sudo librevnactl permissions install`;
    } else {
      lcBox.textContent = "No LibreCAL detected on USB.\nConnect LibreCAL and click Refresh (r).";
    }
    const ac = cal.auto_cal;
    const lcRunning = Boolean(app.calBusy || (ac && ac.running));
    const progWrap = $("cm-lc-progress-wrap");
    const progBar = $("cm-lc-progress-bar");
    const progText = $("cm-lc-progress-text");
    progWrap.classList.remove("hidden", "running", "done", "error");
    if (lcRunning) {
      const pct = Math.max(0, Math.min(100, Number(ac?.percent || 0)));
      progWrap.classList.add("running");
      progBar.style.width = `${pct}%`;
      progText.textContent = `RUN  ${pct}%  ·  ${ac?.message || "Running automatic LibreCAL calibration…"}`;
    } else if (app.lcLastError) {
      progWrap.classList.add("error");
      progBar.style.width = "100%";
      progText.textContent = `ERR  ·  ${app.lcLastError}`;
    } else if (app.lcLastState) {
      progWrap.classList.add("done");
      progBar.style.width = "100%";
      progText.textContent = `DONE 100%  ·  ${app.lcLastState}`;
    } else {
      progBar.style.width = "0%";
      progText.textContent = "IDLE  0%  ·  Press g or click Run Auto-Cal to calibrate";
    }
    const lcPane = document.querySelector('#cal-modal .tab-pane[data-pane="librecal"]');
    $("cm-lc-form")?.classList.toggle("locked", lcRunning);
    lcPane?.querySelectorAll("input, select, button").forEach((elItem) => {
      elItem.disabled = lcRunning;
    });
    document.querySelectorAll("#cal-modal .tab-btn, #cm-toggle, #cm-clear").forEach((b) => {
      b.disabled = lcRunning;
    });
    updateLibreCalPreview();

    // Tab 3: Manual steps
    const s = app.state?.settings || {};
    $("cm-manual-grid").textContent =
      `New manual cal grid (from main UI): ${fmtFreq(s.start_hz || 0, 2)}–${fmtFreq(s.stop_hz || 0, 2)} · ${s.points || 501} pt · IFBW ${fmtFreq(s.ifbw_hz || 5000, 2)} · ${s.power_dbm ?? -10} dBm`;
    const stepsList = $("cm-steps-list");
    app.calStepIdx = Math.max(0, Math.min(CAL_STEPS.length - 1, app.calStepIdx));
    stepsList.replaceChildren(...CAL_STEPS.map(([label, mtype, extra], idx) => {
      const found = hasMeas(mtype, extra);
      const li = el("li", `${idx === app.calStepIdx ? "selected" : ""} ${found ? "done" : ""}`);
      const meta = found
        ? `${found.points || 0} pts (${fmtFreq(found.start_hz || 0, 2)}–${fmtFreq(found.stop_hz || 0, 2)})`
        : "not measured";
      li.append(el("span", "badge", found ? "✓" : "○"), el("span", "name", label), el("span", "meta", meta));
      li.onclick = () => { app.calStepIdx = idx; renderCalModal(); stepsList.focus(); };
      li.ondblclick = () => { app.calStepIdx = idx; measureSelectedStep(); };
      return li;
    }));
    stepsList.children[app.calStepIdx]?.scrollIntoView({ block: "nearest" });
    $("cm-demo-row").classList.toggle("hidden", app.state?.identity?.location !== "demo");

    // Tab 4: Save & Kit
    const cparams = cal.params || {};
    const pBits = [];
    if (cparams.source) pBits.push(`src=${cparams.source}`);
    if (cparams.ifbw_hz) pBits.push(`IFBW=${fmtFreq(cparams.ifbw_hz, 2)}`);
    if (cparams.power_dbm != null) pBits.push(`Pwr=${Number(cparams.power_dbm).toFixed(1)}dBm`);
    if (cparams.sweeps_per_standard) pBits.push(`${cparams.sweeps_per_standard}×/std`);
    if (cparams.librecal) {
      const pm = Object.entries(cparams.librecal.port_map || {}).map(([k, v]) => `${k.toUpperCase()}→${v}`).join(",");
      pBits.push(`LibreCAL(${cparams.librecal.coeff_set || "FACTORY"} ${pm} ${cparams.librecal.temperature_c ?? "?"}°C)`);
    }
    if (cparams.solr?.throughs?.length) {
      const t0 = cparams.solr.throughs[0];
      pBits.push(
        `SOLR(thru ~${Number(t0.estimated_delay_ps).toFixed(1)}ps, ` +
        `S21 ${Number(t0.s21_min_db).toFixed(1)}..${Number(t0.s21_max_db).toFixed(1)}dB)`
      );
    }
    $("cm-details").textContent =
      `Current setup: ${setupName || "(none — rename below to save in .cal metadata)"}\n` +
      `Active file:   ${activeSrc || "(unsaved / none)"}\n` +
      `Active kit:    ${calkit.description || "Default ideal kit"}${cal.calkit_source ? ` (${cal.calkit_source})` : ""}\n` +
      `Standards:     ${(cinfo.measurements || []).length} measured  ·  Device SN: ${cinfo.device || app.state?.device?.serial || "-"}` +
      (pBits.length ? `\nCal params:    ${pBits.join(" · ")}` : "");

    syncInput($("cm-setup-name"), setupName);
    if (!$("cm-save-name").value && s.start_hz !== undefined) {
      $("cm-save-name").placeholder = defaultCalFileName(cal, s);
    }

    const kitList = $("cm-kit-list");
    if (!app.calkits.length) {
      kitList.replaceChildren(el("li", "empty", "No .calkit files found in ~/.local/share/librevnactl/calkits."));
    } else {
      app.calKitIdx = Math.max(0, Math.min(app.calkits.length - 1, app.calKitIdx));
      kitList.replaceChildren(...app.calkits.map((ck, idx) => {
        const isCur = cal.calkit_source && ck.path === cal.calkit_source;
        const li = el("li", `${idx === app.calKitIdx ? "selected" : ""} ${isCur ? "active-cal" : ""}`);
        li.append(
          el("span", "badge", isCur ? "★" : " "),
          el("span", "name", `${ck.name}.calkit`),
          el("span", "meta", `${ck.description || ck.manufacturer || ""} (${ck.standards || 0} stds)`),
        );
        li.onclick = () => { app.calKitIdx = idx; renderCalModal(); kitList.focus(); };
        li.ondblclick = () => { app.calKitIdx = idx; loadSelectedKit(); };
        return li;
      }));
    }

    const keys = [["1-4/Tab", "tabs"], ["↑↓/jk", "select"]];
    if (app.calTab === "load") keys.push(["Enter/l", "load"], ["a", "adopt"], ["u", "upload"], ["d", "delete"], ["r", "refresh"]);
    else if (app.calTab === "librecal") keys.push(["g", "auto-cal"], ["D", "detect"], ["e", "new setup"], ["u", "UI grid"], ["r", "refresh"]);
    else if (app.calTab === "calibrate") keys.push(["Enter/m", "measure"], ["s", "SOLT"], ["U", "SOLR"], ["o/O", "OSL1/2"], ["n", "Thru"], ["T", "TRL"]);
    else keys.push(["e", "rename setup"], ["w", "save .cal"], ["Enter", "load kit"]);
    keys.push(["t", "on/off"], ["x", "clear"], ["Esc", "close"]);
    $("cm-keybar").replaceChildren(...keys.map(([k, desc]) => {
      const sp = el("span");
      sp.append(el("kbd", "", k), document.createTextNode(` ${desc}`));
      return sp;
    }));
  }

  async function loadSelectedCal() {
    const entry = app.cals[app.calLoadIdx];
    if (!entry) return;
    const adopt = $("cm-adopt").checked;
    await runCalOp("cal_load", { path: entry.path, adopt_sweep: adopt }, `Loaded ${entry.name}.cal${adopt ? " (adopted grid)." : "."}`);
  }

  async function deleteSelectedCal() {
    const entry = app.cals[app.calLoadIdx];
    if (!entry) return;
    if (!entry.in_library) {
      calMsg(`${entry.name}.cal is outside the user library; delete it from disk.`, true);
      return;
    }
    await runCalOp("cal_delete", { name: entry.name }, `Deleted ${entry.name}.cal.`, { refresh: true });
  }

  async function computeSolrFromModal() {
    if (app.calBusy) return;
    app.calBusy = true;
    calMsg("Running SOLR (Unknown Through)…");
    try {
      const res = await op("cal_compute", { type: "SOLR", ports: [1, 2] }, { quiet: true });
      const t0 = res?.info?.solr?.throughs?.[0];
      const msg = t0
        ? `SOLR active — unknown thru est. ${Number(t0.estimated_delay_ps).toFixed(1)} ps, S21 ${Number(t0.s21_min_db).toFixed(2)}..${Number(t0.s21_max_db).toFixed(2)} dB.`
        : "Computed SOLR (Unknown Through) 1+2.";
      calMsg(msg);
      toast(msg);
      renderCalModal();
    } catch (err) {
      calMsg(err.message, true);
      toast(`SOLR: ${err.message}`, true);
    } finally {
      app.calBusy = false;
    }
  }

  async function measureSelectedStep() {
    const [label, mtype, extra] = CAL_STEPS[app.calStepIdx] || [];
    if (!mtype) return;
    const ok = await runCalOp("cal_measure", { type: mtype, sweeps: 3, ...extra }, `Measured ${label}.`);
    if (ok) {
      for (let i = app.calStepIdx + 1; i < CAL_STEPS.length; i++) {
        if (!hasMeas(CAL_STEPS[i][1], CAL_STEPS[i][2])) { app.calStepIdx = i; break; }
      }
      renderCalModal();
    }
  }

  async function loadSelectedKit() {
    const ck = app.calkits[app.calKitIdx];
    if (!ck) return;
    await runCalOp("cal_calkit_load", { path: ck.path }, `Loaded calkit ${ck.name}.`);
  }

  async function saveCalFromModal() {
    const inp = $("cm-save-name");
    const name = inp.value.trim() || inp.placeholder;
    if (!name) { inp.focus(); return; }
    await runCalOp("cal_save", { path: name, replace: true }, `Saved ${name}.`, { refresh: true });
  }

  // -- State sync from SSE -----------------------------------------------------------------

  function setDevInfoOpen(flag) {
    app.devInfoOpen = !!flag;
    $("dev-popover").classList.toggle("hidden", !app.devInfoOpen);
    $("dev-info-btn").classList.toggle("active", app.devInfoOpen);
    $("dev-info-btn").setAttribute("aria-expanded", app.devInfoOpen ? "true" : "false");
  }

  function renderDeviceInfo(state) {
    const dev = state.device || {};
    const ident = state.identity || {};
    const hw = state.hardware_status || null;
    const lim = dev.limits || null;
    const summary = dev.model
      ? `${dev.model} · fw ${dev.firmware || "?"} · SN ${dev.serial || ident.serial || "-"}`
      : "No device connected yet";
    $("dev-info-btn").title = `${summary} (click for details)`;

    const rows = [
      ["Model", dev.model || "—"],
      ["Firmware", dev.firmware ? `${dev.firmware}${dev.protocol_version ? ` (proto v${dev.protocol_version})` : ""}` : "—"],
      ["Serial", dev.serial || ident.serial || "—"],
      ["USB", ident.location ? `${ident.location}${ident.devnode ? ` (${ident.devnode})` : ""}` : "—"],
    ];
    if (lim) {
      rows.push(["Freq range", `${fmtCompactFreq(lim.min_hz)}–${fmtCompactFreq(lim.max_hz)} (harm ${fmtCompactFreq(lim.max_harmonic_hz)})`]);
      rows.push(["HW points", `up to ${lim.max_points} (auto-seg >${lim.max_points})`]);
      rows.push(["IFBW / Pwr", `${lim.min_ifbw_hz}–${fmtCompactFreq(lim.max_ifbw_hz)} · ${lim.min_power_dbm}..${lim.max_power_dbm} dBm`]);
    }
    if (hw) {
      rows.push(["Die temps", `PLL ${hw.temp_source_c}°/${hw.temp_lo1_c}° · MCU ${hw.temp_mcu_c}°C`]);
      rows.push(["PLL locks", `Src ${hw.source_locked ? "LOCK" : "UNLOCK"} · LO1 ${hw.lo1_locked ? "LOCK" : "UNLOCK"}`]);
    }
    const dl = $("dev-details");
    dl.replaceChildren(...rows.flatMap(([k, v]) => [el("dt", "", k), el("dd", "", v)]));
  }

  function onState(state) {
    const prev = app.state;
    app.state = state;
    const conn = state.connection || {}, acq = state.acquisition || {};
    renderDeviceInfo(state);
    const cPill = $("conn");
    cPill.textContent = conn.waiting_for ? `${conn.state} (${conn.waiting_for})` : conn.state;
    cPill.className = `pill ${{ connected: "ok", stopped: "bad", error: "bad" }[conn.state] || "wait"}`;
    cPill.title = conn.last_error ? conn.last_error.message : "";

    const cal = state.calibration || {};
    const calPill = $("cal-pill");
    if (cal.enabled && cal.active) {
      const interp = (cal.interpolation || "none").toUpperCase();
      calPill.textContent = `CAL ${cal.type}[${(cal.ports || []).join(",")}] ${interp}`;
      calPill.className = `pill clickable ${interp === "EXACT" ? "ok" : interp === "INTERPOLATED" ? "wait" : "bad"}`;
    } else {
      calPill.textContent = cal.active ? `CAL ${cal.type} OFF` : "CAL OFF";
      calPill.className = "pill clickable wait";
    }

    const hw = state.hardware_status;
    const hwEl = $("hw-pill");
    hwEl.textContent = hw
      ? `PLL ${hw.temp_source_c}°/${hw.temp_lo1_c}° · MCU ${hw.temp_mcu_c}°C${hw.adc_overload ? " · OVERLOAD!" : ""}`
      : "";
    hwEl.title = hw
      ? `Internal IC die temperatures — Source MAX2871 PLL: ${hw.temp_source_c}°C, LO1 MAX2871 PLL: ${hw.temp_lo1_c}°C, STM32 MCU: ${hw.temp_mcu_c}°C`
      : "";
    $("rate").textContent = !acq.running ? "paused" : acq.sweeps_per_s ? `${acq.sweeps_per_s.toFixed(2)} sw/s` : "";
    $("acq-toggle").textContent = acq.running ? "Pause" : "Run";
    $("top-acq").textContent = acq.running ? "Pause" : "Run";

    const peopleEl = $("people");
    if (peopleEl) {
      peopleEl.replaceChildren(...(state.clients || []).map((c) => el("span", `person${c.id === app.client ? " me" : ""}`, `${c.actor}·${c.kind}`)));
    }
    renderControl(state.control);

    syncSweepFormFromState(false);
    syncInput($("dut-name"), state.settings?.dut_name || "");
    updateExportLinks();

    const cinfo = cal.info || {};
    $("cal-info").textContent = cal.active
      ? `${cal.enabled ? "ON" : "OFF"} · ${cal.type}[${(cal.ports || []).join(",")}] · ${fmtFreq(cinfo.start_hz || 0, 2)}–${fmtFreq(cinfo.stop_hz || 0, 2)} (${cinfo.points || 0}pt)${cal.setup ? " · " + cal.setup : ""}${cal.source ? " · " + cal.source.split("/").pop() : ""}`
      : `${cal.setup ? `Setup: ${cal.setup} · ` : ""}No active calibration. Press K or Manage to load or calibrate.`;

    const de = state.deembedding || {};
    syncInput($("de-p1-delay"), `${((de.port1?.delay_s || 0) * 1e12).toFixed(2)}ps`);
    syncInput($("de-p2-delay"), `${((de.port2?.delay_s || 0) * 1e12).toFixed(2)}ps`);
    syncInput($("de-z0"), de.z0_ohm || 50);

    $("mem-list").replaceChildren(...(state.memories || []).map((m) => {
      const li = el("li");
      const chk = el("input");
      chk.type = "checkbox";
      chk.checked = app.shown.has(m.name);
      chk.onchange = async () => {
        if (chk.checked) {
          const full = await run("memory_get", { name: m.name });
          if (full) { app.shown.set(m.name, { name: m.name, derived: derive(full) }); redraw(); }
        } else {
          app.shown.delete(m.name);
          redraw();
        }
      };
      const lbl = el("span", "", `${m.name} (${m.points}pt)`);
      const del = el("button", "danger", "×");
      del.onclick = () => { app.shown.delete(m.name); run("memory_delete", { name: m.name }, "Deleted."); };
      li.append(chk, lbl, del);
      return li;
    }));

    if (prev?.calibration?.source !== cal.source && app.calModalOpen) refreshCalLists(true);
    if (app.calModalOpen) renderCalModal();
    if (app.markerModalOpen) renderMarkerModal();
    renderToolbar();
    if (app.lock && (!state.control || state.control.holder !== app.actor)) {
      app.lock = null; sessionStorage.removeItem("librevna.lock");
    }
    if (app.derived) redraw();
  }

  async function toggleControlLock() {
    const ctrl = app.state?.control;
    const mine = app.lock && ctrl && ctrl.holder === app.actor;
    if (mine) {
      await run("unlock");
      app.lock = null;
      sessionStorage.removeItem("librevna.lock");
      toast("Released control lock.");
    } else if (!ctrl) {
      const purpose = prompt("Lock purpose:", "VNA measurement");
      if (!purpose) return;
      const r = await run("lock", { purpose }, "Locked control.");
      if (r?.token) { app.lock = r.token; sessionStorage.setItem("librevna.lock", r.token); }
    } else {
      toast(`Control is locked by ${ctrl.holder}; press T to take control.`, true);
    }
  }

  async function takeControlLock() {
    await run("take", {}, "Took control.");
  }

  function renderControl(ctrl) {
    const box = $("control");
    box.replaceChildren();
    if (!ctrl) {
      const b = el("button", "", "Lock");
      b.title = "Lock control (L)";
      b.onclick = toggleControlLock;
      box.append(b);
      return;
    }
    const mine = app.lock && ctrl.holder === app.actor;
    box.append(el("span", "small", `🔒 ${ctrl.holder}: ${ctrl.purpose} `));
    const b = el("button", mine ? "" : "danger", mine ? "Unlock" : "Take");
    b.onclick = () => (mine ? toggleControlLock() : (confirm(`Take control from ${ctrl.holder}?`) && takeControlLock()));
    box.append(b);
  }

  function addActivity(e) {
    const li = el("li");
    li.append(el("span", "when", new Date(e.timestamp_utc).toLocaleTimeString() + " "), el("span", "who", e.actor), document.createTextNode(" " + e.summary));
    const list = $("activity");
    list.prepend(li);
    while (list.children.length > 80) list.lastChild.remove();
  }

  async function loadPresets() {
    const r = await op("presets", {}, { quiet: true }).catch(() => null);
    if (!r) return;
    app.presets = r.presets || [];
    options($("preset-select"), [["", "(custom)"], ...app.presets.map((p) => [p.name, `${p.name}${p.builtin ? "" : " (user)"}`])]);
  }

  // -- Keyboard Handling (Full TUI Parity + Modals) ----------------------------------------

  function isEditing(elTarget) {
    if (!elTarget) return false;
    const tag = elTarget.tagName;
    return tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || elTarget.isContentEditable;
  }

  document.addEventListener("keydown", (e) => {
    if (e.ctrlKey || e.metaKey || e.altKey) return;

    if (app.valModal) {
      if (e.key === "Escape") { e.preventDefault(); closeValueModal(); return; }
      if (e.key === "Enter") { e.preventDefault(); submitValueModal($("vm-input").value); return; }
      // TUI UnitInput keypad: bare number + k / M / G submits immediately!
      if (e.target.id === "vm-input" && app.valModal.units?.length && e.key.length === 1) {
        const match = app.valModal.units.find(([, sfx]) => sfx && sfx.toLowerCase() === e.key.toLowerCase());
        if (match && NUMBER_RE.test($("vm-input").value.trim())) {
          e.preventDefault();
          submitValueModal($("vm-input").value.trim() + match[1]);
        }
      }
      return;
    }

    if (app.helpOpen) {
      if (e.key === "Escape" || e.key === "?" || e.key === "q") {
        e.preventDefault();
        app.helpOpen = false;
        $("help-modal").classList.add("hidden");
      }
      return;
    }

    if (app.markerModalOpen) {
      const mid = app.markerModalIdx + 1;
      if (e.key === "Escape" || e.key === "q") { e.preventDefault(); closeMarkerModal(); return; }
      if ("1234".includes(e.key)) {
        e.preventDefault();
        app.markerModalIdx = Number(e.key) - 1;
        app.activeMarkerId = Number(e.key);
        renderToolbar();
        renderMarkerModal();
        return;
      }
      if (e.key === "ArrowDown" || e.key === "j") {
        e.preventDefault();
        app.markerModalIdx = Math.min(3, app.markerModalIdx + 1);
        app.activeMarkerId = app.markerModalIdx + 1;
        renderToolbar();
        renderMarkerModal();
        return;
      }
      if (e.key === "ArrowUp" || e.key === "k") {
        e.preventDefault();
        app.markerModalIdx = Math.max(0, app.markerModalIdx - 1);
        app.activeMarkerId = app.markerModalIdx + 1;
        renderToolbar();
        renderMarkerModal();
        return;
      }
      if (e.key === "Enter" || e.key === "e") { e.preventDefault(); openMarkerFreqModal(mid, { onAfter: renderMarkerModal }); return; }
      if (e.key === "m") { e.preventDefault(); jumpMarkerBest("s11", mid); $("mm-msg").textContent = `Moved M${mid} to best S11.`; return; }
      if (e.key === "n") { e.preventDefault(); jumpMarkerBest("s21", mid); $("mm-msg").textContent = `Moved M${mid} to peak S21.`; return; }
      if (e.key === "c") {
        e.preventDefault();
        if (centerOnMarker(mid)) closeMarkerModal();
        else $("mm-msg").textContent = `M${mid} is not placed yet.`;
        return;
      }
      if (e.key === "d" || e.key === "x" || e.key === "Delete") { e.preventDefault(); removeMarkerById(mid); $("mm-msg").textContent = `Removed M${mid}.`; return; }
      if (e.key === "X") { e.preventDefault(); clearAllMarkers(); $("mm-msg").textContent = "Cleared all markers."; return; }
      return;
    }

    if (app.calModalOpen) {
      if (e.key === "Escape") { e.preventDefault(); closeCalModal(); return; }
      if (isEditing(e.target)) {
        if (e.key === "Enter" && e.target.id === "cm-save-name") { e.preventDefault(); saveCalFromModal(); }
        else if (e.key === "Enter" && e.target.id === "cm-setup-name") {
          e.preventDefault(); commitCalSetup(e.target.value); e.target.blur();
        } else if (e.key === "Enter" && e.target.id.startsWith("cm-lc-")) {
          e.preventDefault(); updateLibreCalPreview(); e.target.blur();
        }
        return;
      }
      if (e.key === "q") { e.preventDefault(); closeCalModal(); return; }
      if (app.calBusy || app.state?.calibration?.auto_cal?.running) { e.preventDefault(); return; }
      if (e.key === "1") { e.preventDefault(); switchCalTab("load"); return; }
      if (e.key === "2") { e.preventDefault(); switchCalTab("librecal"); return; }
      if (e.key === "3") { e.preventDefault(); switchCalTab("calibrate"); return; }
      if (e.key === "4") { e.preventDefault(); switchCalTab("save"); return; }
      if (e.key === "Tab" || e.key === "[" || e.key === "]") {
        e.preventDefault();
        const tabs = ["load", "librecal", "calibrate", "save"];
        const dir = (e.shiftKey || e.key === "[") ? -1 : 1;
        switchCalTab(tabs[(tabs.indexOf(app.calTab) + dir + tabs.length) % tabs.length]);
        return;
      }
      if (e.key === "ArrowDown" || e.key === "j") {
        e.preventDefault();
        if (app.calTab === "load" && app.cals.length) app.calLoadIdx = Math.min(app.cals.length - 1, app.calLoadIdx + 1);
        else if (app.calTab === "calibrate") app.calStepIdx = Math.min(CAL_STEPS.length - 1, app.calStepIdx + 1);
        else if (app.calTab === "save" && app.calkits.length) app.calKitIdx = Math.min(app.calkits.length - 1, app.calKitIdx + 1);
        renderCalModal();
        return;
      }
      if (e.key === "ArrowUp" || e.key === "k") {
        e.preventDefault();
        if (app.calTab === "load") app.calLoadIdx = Math.max(0, app.calLoadIdx - 1);
        else if (app.calTab === "calibrate") app.calStepIdx = Math.max(0, app.calStepIdx - 1);
        else if (app.calTab === "save") app.calKitIdx = Math.max(0, app.calKitIdx - 1);
        renderCalModal();
        return;
      }
      if (e.key === "t") {
        e.preventDefault();
        runCalOp("cal_enable", { enabled: !app.state?.calibration?.enabled }, `Calibration ${!app.state?.calibration?.enabled ? "ON" : "OFF"}.`);
        return;
      }
      if (e.key === "e") {
        e.preventDefault();
        if (app.calTab === "librecal") $("cm-lc-setup").focus();
        else { switchCalTab("save"); $("cm-setup-name").focus(); }
        return;
      }
      if (e.key === "x") { e.preventDefault(); runCalOp("cal_clear", {}, "Cleared calibration."); return; }
      if (e.key === "w") { e.preventDefault(); switchCalTab("save"); $("cm-save-name").focus(); return; }
      if (e.key === "r") { e.preventDefault(); refreshCalLists(false); return; }

      if (app.calTab === "load") {
        if (e.key === "Enter" || e.key === "l") { e.preventDefault(); loadSelectedCal(); }
        else if (e.key === "a") { e.preventDefault(); $("cm-adopt").checked = !$("cm-adopt").checked; calMsg(`Adopt sweep grid: ${$("cm-adopt").checked ? "ON" : "OFF"}.`); }
        else if (e.key === "u") { e.preventDefault(); $("cm-upload").click(); }
        else if (e.key === "d" || e.key === "Delete") { e.preventDefault(); deleteSelectedCal(); }
      } else if (app.calTab === "librecal") {
        if (e.key === "g" || e.key === "G") { e.preventDefault(); runLibreCalAuto(); }
        else if (e.key === "D") { e.preventDefault(); detectLibreCalPorts(); }
        else if (e.key === "u") { e.preventDefault(); syncLibreCalGridFromState(); calMsg("Synced calibration grid from UI sweep."); }
      } else if (app.calTab === "calibrate") {
        if (e.key === "Enter" || e.key === "m") { e.preventDefault(); measureSelectedStep(); }
        else if (e.key === "s") { e.preventDefault(); runCalOp("cal_compute", { type: "SOLT", ports: [1, 2] }, "Computed SOLT 1+2."); }
        else if (e.key === "U") { e.preventDefault(); computeSolrFromModal(); }
        else if (e.key === "o") { e.preventDefault(); runCalOp("cal_compute", { type: "OSL", ports: [1] }, "Computed OSL P1."); }
        else if (e.key === "O") { e.preventDefault(); runCalOp("cal_compute", { type: "OSL", ports: [2] }, "Computed OSL P2."); }
        else if (e.key === "n") { e.preventDefault(); runCalOp("cal_compute", { type: "ThroughNormalization", ports: [1, 2] }, "Computed Thru Norm."); }
        else if (e.key === "T") { e.preventDefault(); runCalOp("cal_compute", { type: "TRL", ports: [1, 2] }, "Computed TRL 1+2."); }
      } else if (app.calTab === "save") {
        if (e.key === "Enter") { e.preventDefault(); loadSelectedKit(); }
      }
      return;
    }

    if (app.devInfoOpen && e.key === "Escape") {
      e.preventDefault();
      setDevInfoOpen(false);
      return;
    }

    if (isEditing(e.target)) return;

    // Global TUI-matched hotkeys!
    if (e.key === " ") { e.preventDefault(); run("acquire", { running: !app.state?.acquisition?.running }); return; }
    if (e.key === "f") { e.preventDefault(); openQuickField("center"); return; }
    if (e.key === "w") { e.preventDefault(); openQuickField("span"); return; }
    if (e.key === "a") { e.preventDefault(); openQuickField("start"); return; }
    if (e.key === "z") { e.preventDefault(); openQuickField("stop"); return; }
    if (e.key === "r") { e.preventDefault(); openQuickField("ifbw"); return; }
    if (e.key === "t") { e.preventDefault(); openQuickField("power_dbm"); return; }
    if (e.key === "p") { e.preventDefault(); openQuickField("points"); return; }
    if (e.key === "g") { e.preventDefault(); openQuickField("averaging"); return; }
    if (e.key === "u") { e.preventDefault(); cyclePorts(); return; }
    if (e.key === "+" || e.key === "=") { e.preventDefault(); hwZoom(0.5); return; }
    if (e.key === "-") { e.preventDefault(); hwZoom(2.0); return; }
    if (e.key === "h") { e.preventDefault(); hwPan(-0.1); return; }
    if (e.key === "l") { e.preventDefault(); hwPan(0.1); return; }
    if (e.key === "ArrowLeft") { e.preventDefault(); stepActiveMarker(e.shiftKey ? -10 : -1); return; }
    if (e.key === "ArrowRight") { e.preventDefault(); stepActiveMarker(e.shiftKey ? 10 : 1); return; }
    if (e.key === "Enter") { e.preventDefault(); centerOnMarker(app.activeMarkerId); return; }
    if (e.key === "M") { e.preventDefault(); openMarkerModal(); return; }
    if (e.shiftKey && /^Digit[1-4]$/.test(e.code)) { e.preventDefault(); openMarkerFreqModal(Number(e.code.slice(5))); return; }
    const shiftNumIdx = "!@#$".indexOf(e.key);
    if (shiftNumIdx >= 0) { e.preventDefault(); openMarkerFreqModal(shiftNumIdx + 1); return; }
    if (e.key === "x") { e.preventDefault(); removeMarkerById(app.activeMarkerId); return; }
    if (e.key === "X") { e.preventDefault(); clearAllMarkers(); return; }
    if (e.key === "[") { e.preventDefault(); shiftDbCharts(-10, "ref"); return; }
    if (e.key === "]") { e.preventDefault(); shiftDbCharts(10, "ref"); return; }
    if (e.key === "{") { e.preventDefault(); shiftDbCharts(-10, "scale"); return; }
    if (e.key === "}") { e.preventDefault(); shiftDbCharts(10, "scale"); return; }
    if (e.key === "K") { e.preventDefault(); openCalModal("load"); return; }
    if (e.key === "C") { e.preventDefault(); run("cal_enable", { enabled: !app.state?.calibration?.enabled }); return; }
    if (e.key === "P") {
      e.preventDefault();
      app.showControls = true; applyLayoutClasses();
      $("sec-preset").open = true; $("preset-select").focus();
      return;
    }
    if (e.key === "D") {
      e.preventDefault();
      app.showControls = true; applyLayoutClasses();
      $("sec-deembed").open = true; $("de-p1-delay").focus();
      return;
    }
    if (e.key === "s") {
      e.preventDefault();
      const stamp = `trace-${new Date().toISOString().slice(11, 19).replace(/:/g, "")}`;
      openValueModal({
        title: "Store Live Trace",
        value: stamp,
        hint: "Name for shared memory trace overlay.",
        parse: (t) => { if (!t) throw new Error("Enter a trace name"); return t; },
        onApply: (name) => run("memory_store", { name }, `Stored ${name}.`),
      });
      return;
    }
    if (e.key === "N") { e.preventDefault(); openQuickField("dut_name"); return; }
    if (e.key === "e") {
      e.preventDefault();
      commitDutName({ quiet: true });
      const meta = currentExportMeta();
      const dutQuery = meta.dutName ? `&dut=${encodeURIComponent(meta.dutName)}` : "";
      const a = document.createElement("a");
      a.href = `/api/export?source=live&ports=2${dutQuery}`;
      a.click();
      toast("Downloading live 2-port .s2p…");
      return;
    }
    if (e.key === "L") { e.preventDefault(); toggleControlLock(); return; }
    if (e.key === "T") { e.preventDefault(); takeControlLock(); return; }
    if (e.key === "?") { e.preventDefault(); app.helpOpen = true; $("help-modal").classList.remove("hidden"); return; }
    if (e.key === "b") { e.preventDefault(); app.showControls = !app.showControls; applyLayoutClasses(); return; }
    if (e.key === "v") { e.preventDefault(); app.showActivity = !app.showActivity; applyLayoutClasses(); return; }
    if (e.key === "Z") {
      e.preventDefault();
      const target = app.maximizedId || (app.focusedChartId && app.cards[app.focusedChartId] ? app.focusedChartId : app.charts[0]);
      if (target) toggleMaximize(target);
      return;
    }
    if (e.key === "y") {
      e.preventDefault();
      const target = app.maximizedId || (app.focusedChartId && app.cards[app.focusedChartId] ? app.focusedChartId : app.charts[0]);
      if (target && app.cards[target]) app.cards[target].copyPng();
      return;
    }
    if (e.key === "F") { e.preventDefault(); toggleAutoFit(); return; }
    if (e.key === "A") { e.preventDefault(); fitAndLockAll(); return; }
    if (e.key === "V") { e.preventDefault(); resetAllScales(); return; }
    if (e.key === "H") { e.preventDefault(); app.holdEnabled = !app.holdEnabled; renderToolbar(); redraw(); return; }
    if (e.key === "c") { e.preventDefault(); app.holdKey = null; app.holdS11 = app.holdS21 = null; redraw(); toast("Cleared trace hold."); return; }
    if (e.key === "m") { e.preventDefault(); jumpMarkerBest("s11"); return; }
    if (e.key === "n") { e.preventDefault(); jumpMarkerBest("s21"); return; }
    if (e.key === "0") {
      e.preventDefault();
      app.charts = [...DEFAULT_CHARTS];
      localStorage.setItem("librevna.charts", JSON.stringify(app.charts));
      rebuildCards();
      return;
    }
    const byKey = Object.entries(CHARTS).find(([, spec]) => spec.key === e.key);
    if (byKey) { e.preventDefault(); toggleChart(byKey[0]); }
  });

  // -- Wire DOM controls -------------------------------------------------------------------

  $("theme-select").value = app.theme;
  $("theme-select").onchange = () => applyTheme($("theme-select").value);
  $("actor").value = app.actor;
  $("actor").onchange = () => { app.actor = $("actor").value.trim() || app.actor; localStorage.setItem("librevna.actor", app.actor); connect(); };

  $("toggle-controls").onclick = () => { app.showControls = !app.showControls; applyLayoutClasses(); };
  $("toggle-activity").onclick = () => { app.showActivity = !app.showActivity; applyLayoutClasses(); };
  $("dev-info-btn").onclick = (e) => { e.stopPropagation(); setDevInfoOpen(!app.devInfoOpen); };
  $("dev-popover").onclick = (e) => e.stopPropagation();
  document.addEventListener("click", () => { if (app.devInfoOpen) setDevInfoOpen(false); });
  $("top-acq").onclick = () => run("acquire", { running: !app.state?.acquisition?.running });
  $("top-cal-toggle").onclick = () => run("cal_enable", { enabled: !app.state?.calibration?.enabled });
  $("top-cal-mgr").onclick = () => openCalModal("load");
  $("cal-pill").onclick = () => openCalModal("load");
  $("cal-open-mgr").onclick = () => openCalModal("load");
  $("cal-toggle").onclick = () => run("cal_enable", { enabled: !app.state?.calibration?.enabled });

  // Quick Value Modal wiring
  $("val-modal").onclick = (e) => { if (e.target.id === "val-modal") closeValueModal(); };
  $("vm-close").onclick = closeValueModal;
  $("vm-cancel").onclick = closeValueModal;
  $("vm-apply").onclick = () => submitValueModal($("vm-input").value);

  // Help modal wiring
  $("top-help").onclick = () => { app.helpOpen = true; $("help-modal").classList.remove("hidden"); };
  $("help-close").onclick = () => { app.helpOpen = false; $("help-modal").classList.add("hidden"); };
  $("help-modal").onclick = (e) => { if (e.target.id === "help-modal") { app.helpOpen = false; $("help-modal").classList.add("hidden"); } };

  // Marker setup modal wiring
  $("marker-modal").onclick = (e) => { if (e.target.id === "marker-modal") closeMarkerModal(); };
  $("mm-close").onclick = closeMarkerModal;
  $("mm-clear-all").onclick = () => { clearAllMarkers(); $("mm-msg").textContent = "Cleared all markers."; };
  $("mm-edit-btn").onclick = () => openMarkerFreqModal(app.markerModalIdx + 1, { onAfter: renderMarkerModal });
  $("mm-best-btn").onclick = () => { const mid = app.markerModalIdx + 1; jumpMarkerBest("s11", mid); $("mm-msg").textContent = `Moved M${mid} to best S11.`; };
  $("mm-peak-btn").onclick = () => { const mid = app.markerModalIdx + 1; jumpMarkerBest("s21", mid); $("mm-msg").textContent = `Moved M${mid} to peak S21.`; };
  $("mm-center-btn").onclick = () => { const mid = app.markerModalIdx + 1; if (centerOnMarker(mid)) closeMarkerModal(); else $("mm-msg").textContent = `M${mid} is not placed yet.`; };
  $("mm-del-btn").onclick = () => { const mid = app.markerModalIdx + 1; removeMarkerById(mid); $("mm-msg").textContent = `Removed M${mid}.`; };

  // Calibration modal wiring
  $("cal-modal").onclick = (e) => { if (e.target.id === "cal-modal") closeCalModal(); };
  $("cm-close").onclick = closeCalModal;
  $("cm-toggle").onclick = () => runCalOp("cal_enable", { enabled: !app.state?.calibration?.enabled }, `Calibration ${!app.state?.calibration?.enabled ? "ON" : "OFF"}.`);
  $("cm-clear").onclick = () => runCalOp("cal_clear", {}, "Cleared calibration.");
  for (const btn of document.querySelectorAll("#cal-modal .tab-btn")) {
    btn.onclick = () => switchCalTab(btn.dataset.tab);
  }
  $("cm-load-btn").onclick = loadSelectedCal;
  $("cm-delete-btn").onclick = deleteSelectedCal;
  $("cm-refresh").onclick = () => refreshCalLists(false);
  $("cm-refresh-kit").onclick = () => refreshCalLists(false);
  $("cm-upload").onchange = async (e) => {
    const file = e.target.files[0];
    if (!file) return;
    const text = await file.text();
    await runCalOp("cal_load_json", { json: text, source: file.name, adopt_sweep: $("cm-adopt").checked }, `Loaded ${file.name}.`, { refresh: true });
    e.target.value = "";
  };
  $("cm-measure-btn").onclick = measureSelectedStep;
  $("cm-comp-solt").onclick = () => runCalOp("cal_compute", { type: "SOLT", ports: [1, 2] }, "Computed SOLT 1+2.");
  $("cm-comp-solr").onclick = computeSolrFromModal;
  $("cm-comp-osl1").onclick = () => runCalOp("cal_compute", { type: "OSL", ports: [1] }, "Computed OSL P1.");
  $("cm-comp-osl2").onclick = () => runCalOp("cal_compute", { type: "OSL", ports: [2] }, "Computed OSL P2.");
  $("cm-comp-thru").onclick = () => runCalOp("cal_compute", { type: "ThroughNormalization", ports: [1, 2] }, "Computed Thru Norm.");
  $("cm-comp-trl").onclick = () => runCalOp("cal_compute", { type: "TRL", ports: [1, 2] }, "Computed TRL 1+2.");
  $("cm-demo-row").onclick = (e) => {
    const btn = e.target.closest("button[data-demo]");
    if (btn) runCalOp("demo_fixture", { fixture: btn.dataset.demo }, `Demo fixture → ${btn.dataset.demo.toUpperCase()}.`);
  };
  $("cm-lc-run").onclick = runLibreCalAuto;
  $("cm-lc-detect").onclick = detectLibreCalPorts;
  $("cm-lc-grid").onclick = () => { syncLibreCalGridFromState(); calMsg("Synced calibration grid from UI sweep."); };
  $("cm-lc-refresh").onclick = () => refreshLibreCalStatus(false);
  for (const id of ["cm-lc-setup", "cm-lc-start", "cm-lc-stop", "cm-lc-points", "cm-lc-ifbw", "cm-lc-p1", "cm-lc-p2"]) {
    $(id).addEventListener("input", updateLibreCalPreview);
    $(id).addEventListener("change", updateLibreCalPreview);
  }
  for (const btn of document.querySelectorAll("button[data-lc-std]")) {
    btn.onclick = () => switchLibreCalVerify(btn.dataset.lcStd);
  }
  $("cm-setup-btn").onclick = () => commitCalSetup($("cm-setup-name").value);
  $("cm-setup-name").onchange = () => commitCalSetup($("cm-setup-name").value);
  $("cm-save-btn").onclick = saveCalFromModal;
  $("cm-load-kit-btn").onclick = loadSelectedKit;

  // Sweep & Regime live coupling + auto-apply + dirty/revert wiring
  const swTextIds = ["sw-start", "sw-stop", "sw-center", "sw-span", "sw-points", "sw-ifbw", "sw-power", "sw-avg"];
  for (const id of swTextIds) {
    const inp = $(id);
    inp.addEventListener("input", () => readAndValidateSweep(id, { fixate: false }));
    inp.addEventListener("change", () => readAndValidateSweep(id, { fixate: true }));
    inp.addEventListener("keydown", (e) => {
      if (e.key === "Enter") { e.preventDefault(); commitSweep(id); inp.blur(); }
      else if (e.key === "Escape") { e.preventDefault(); syncSweepFormFromState(true); inp.blur(); }
    });
  }
  for (const id of ["sw-ports", "sw-refin", "sw-log", "sw-harm"]) {
    $(id).addEventListener("change", () => commitSweep(id, { quietSuccess: true }));
  }
  // Auto-apply cleanly when user finishes editing and moves focus outside Sweep section
  $("sec-sweep").addEventListener("focusout", (e) => {
    const next = e.relatedTarget;
    if (next && $("sec-sweep").contains(next)) return;
    if (next && (next.id === "sw-revert" || next.id === "sw-apply")) return;
    setTimeout(() => {
      if (app.swDirty && app.swValid && !$("sec-sweep").contains(document.activeElement)) {
        commitSweep(null, { quietSuccess: true });
      }
    }, 60);
  });
  $("sw-apply").onclick = () => commitSweep(null);
  $("sw-revert").onclick = () => syncSweepFormFromState(true);
  $("acq-toggle").onclick = () => run("acquire", { running: !app.state?.acquisition?.running });

  // Sidebar Presets, De-embedding & Memories
  $("preset-apply").onclick = () => { const n = $("preset-select").value; if (n) run("preset_apply", { name: n }, `Applied ${n}`); };
  $("preset-save").onclick = () => {
    const n = $("preset-name").value.trim();
    if (n) {
      run("preset_save", { name: n, replace: true, view: { charts: [...app.charts] } }, `Saved preset ${n} to config.toml`).then(loadPresets);
    }
  };
  $("de-apply").onclick = () => run("deembed_set", {
    port1_delay: $("de-p1-delay").value.trim(),
    port2_delay: $("de-p2-delay").value.trim(),
    z0_ohm: +$("de-z0").value,
  }, "Applied de-embedding.");
  $("de-auto1").onclick = () => run("deembed_autofit", { port: 1, standard: "open", sweeps: 3 }, "Auto-fitted Port 1.");
  $("de-auto2").onclick = () => run("deembed_autofit", { port: 2, standard: "open", sweeps: 3 }, "Auto-fitted Port 2.");
  $("de-reset").onclick = () => run("deembed_set", { reset: true }, "Reset de-embedding.");
  $("mem-store").onclick = () => { const n = $("mem-name").value.trim(); if (n) run("memory_store", { name: n }, `Stored ${n}`); };

  // DUT Name & Touchstone export wiring
  const dutInp = $("dut-name");
  dutInp.addEventListener("input", updateExportLinks);
  dutInp.addEventListener("change", () => commitDutName({ quiet: true }));
  dutInp.addEventListener("blur", () => commitDutName({ quiet: true }));
  dutInp.addEventListener("keydown", (e) => {
    if (e.key === "Enter") { e.preventDefault(); commitDutName({ quiet: false }); dutInp.blur(); }
    else if (e.key === "Escape") { e.preventDefault(); syncInput(dutInp, app.state?.settings?.dut_name || "", true); updateExportLinks(); dutInp.blur(); }
  });
  $("export-s2p").addEventListener("click", () => { commitDutName({ quiet: true }); });
  $("export-s1p").addEventListener("click", () => { commitDutName({ quiet: true }); });

  let es = null;
  function connect() {
    if (es) es.close();
    es = new EventSource(`/api/events?actor=${encodeURIComponent(app.actor)}`);
    es.addEventListener("ready", (e) => {
      const d = JSON.parse(e.data);
      app.client = d.client;
      onState(d.state);
      $("activity").replaceChildren();
      (d.state.activity || []).forEach(addActivity);
      if (d.sweep) onSweep(d.sweep);
      loadPresets();
    });
    es.addEventListener("state", (e) => onState(JSON.parse(e.data)));
    es.addEventListener("progress", (e) => onProgress(JSON.parse(e.data)));
    es.addEventListener("sweep", (e) => onSweep(JSON.parse(e.data)));
    es.addEventListener("activity", (e) => addActivity(JSON.parse(e.data)));
    es.addEventListener("failure", (e) => toast(JSON.parse(e.data).message, true));
  }

  applyTheme(app.theme);
  applyLayoutClasses();
  rebuildCards();
  connect();
})();
