"use strict";
const Charts = (() => {
  const root = document.documentElement;
  const token = (name) => getComputedStyle(root).getPropertyValue(name).trim();
  const series = (slot) => token(`--series-${slot}`);

  function fmtFreq(hz, digits = null) {
    const units = [[1e9, "GHz"], [1e6, "MHz"], [1e3, "kHz"], [1, "Hz"]];
    const [scale, unit] = units.find(([s]) => Math.abs(hz) >= s) || units[3];
    let text = (hz / scale).toFixed(digits === null ? 4 : digits);
    if (digits === null && text.includes(".")) text = text.replace(/0+$/, "").replace(/\.$/, "");
    return `${text} ${unit}`;
  }

  function sanitizeName(name) {
    return String(name || "")
      .trim()
      .replace(/[\s/\\]+/g, "-")
      .replace(/[^A-Za-z0-9._-]+/g, "")
      .replace(/[-_]{2,}/g, "-")
      .replace(/^[._-]+|[._-]+$/g, "")
      .slice(0, 48);
  }

  function localStamp(d = new Date()) {
    const p = (n) => String(n).padStart(2, "0");
    return `${d.getFullYear()}${p(d.getMonth() + 1)}${p(d.getDate())}-${p(d.getHours())}${p(d.getMinutes())}${p(d.getSeconds())}`;
  }

  function fmtCompactFreq(hz) {
    if (!Number.isFinite(hz)) return "";
    const abs = Math.abs(hz);
    const trim = (v, d) => v.toFixed(d).replace(/\.?0+$/, "");
    if (abs >= 1e9) return `${trim(hz / 1e9, 6)}G`;
    if (abs >= 1e6) return `${trim(hz / 1e6, 4)}M`;
    if (abs >= 1e3) return `${trim(hz / 1e3, 3)}k`;
    return `${Math.round(hz)}Hz`;
  }

  function niceStep(span, target) {
    const raw = span / Math.max(1, target);
    const mag = 10 ** Math.floor(Math.log10(Math.max(raw, 1e-18)));
    const n = raw / mag;
    return (n < 1.5 ? 1 : n < 3 ? 2 : n < 7 ? 5 : 10) * mag;
  }

  function ticks(min, max, target) {
    const step = niceStep(max - min, target);
    const out = [];
    for (let v = Math.ceil(min / step) * step; v <= max + step * 1e-9; v += step) out.push(+v.toPrecision(12));
    return { ticks: out, step };
  }

  function nearest(xs, x) {
    let lo = 0, hi = xs.length - 1;
    if (hi < 0) return -1;
    while (hi - lo > 1) {
      const mid = (lo + hi) >> 1;
      if (xs[mid] < x) lo = mid; else hi = mid;
    }
    return Math.abs(xs[lo] - x) <= Math.abs(xs[hi] - x) ? lo : hi;
  }

  function interpScalar(xs, ys, x) {
    const n = xs.length;
    if (!n) return NaN;
    if (x <= xs[0]) return ys[0];
    if (x >= xs[n - 1]) return ys[n - 1];
    let lo = 0, hi = n - 1;
    while (hi - lo > 1) {
      const mid = (lo + hi) >> 1;
      if (xs[mid] <= x) lo = mid; else hi = mid;
    }
    const y0 = ys[lo], y1 = ys[hi];
    if (!Number.isFinite(y0) || !Number.isFinite(y1)) {
      return Math.abs(x - xs[lo]) <= Math.abs(xs[hi] - x) ? y0 : y1;
    }
    const dx = xs[hi] - xs[lo];
    return dx > 0 ? y0 + (y1 - y0) * ((x - xs[lo]) / dx) : y0;
  }

  function interpPair(xs, pairs, x) {
    const n = xs.length;
    if (!n) return [NaN, NaN];
    if (x <= xs[0]) return pairs[0];
    if (x >= xs[n - 1]) return pairs[n - 1];
    let lo = 0, hi = n - 1;
    while (hi - lo > 1) {
      const mid = (lo + hi) >> 1;
      if (xs[mid] <= x) lo = mid; else hi = mid;
    }
    const a = pairs[lo], b = pairs[hi];
    if (!a || !b || !Number.isFinite(a[0]) || !Number.isFinite(b[0])) {
      return Math.abs(x - xs[lo]) <= Math.abs(xs[hi] - x) ? (a || [NaN, NaN]) : (b || [NaN, NaN]);
    }
    const dx = xs[hi] - xs[lo];
    const t = dx > 0 ? (x - xs[lo]) / dx : 0;
    return [a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t];
  }

  function el(tag, cls, text) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  function lineKey(color, dash) {
    const k = el("i", dash ? "dash" : "");
    k.style.borderTopColor = color;
    return k;
  }

  function markerColor(id) {
    const idx = (Math.max(1, Number(id) || 1) - 1) % 4;
    return [token("--accent"), token("--series-2"), token("--marker-3") || "#a6e22e", token("--marker-4") || "#c58aff"][idx];
  }

  function drawPill(ctx, x, y, text, color, height = 16) {
    ctx.save();
    ctx.font = "600 10.5px ui-monospace, monospace";
    const padX = 5;
    const w = ctx.measureText(text).width + padX * 2;
    const r = 3;
    ctx.fillStyle = token("--pill-bg") || "rgba(16, 20, 25, 0.88)";
    ctx.strokeStyle = color;
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(x + r, y);
    ctx.lineTo(x + w - r, y);
    ctx.quadraticCurveTo(x + w, y, x + w, y + r);
    ctx.lineTo(x + w, y + height - r);
    ctx.quadraticCurveTo(x + w, y + height, x + w - r, y + height);
    ctx.lineTo(x + r, y + height);
    ctx.quadraticCurveTo(x, y + height, x, y + height - r);
    ctx.lineTo(x, y + r);
    ctx.quadraticCurveTo(x, y, x + r, y);
    ctx.closePath();
    ctx.fill();
    ctx.stroke();
    ctx.fillStyle = color;
    ctx.textAlign = "left";
    ctx.textBaseline = "middle";
    ctx.fillText(text, x + padX, y + height / 2 + 0.5);
    ctx.restore();
    return w;
  }

  function drawCaret(ctx, x, baseY, color, size = 6) {
    ctx.save();
    ctx.fillStyle = color;
    ctx.beginPath();
    ctx.moveTo(x, baseY - size);
    ctx.lineTo(x - size * 0.78, baseY + 1);
    ctx.lineTo(x + size * 0.78, baseY + 1);
    ctx.closePath();
    ctx.fill();
    ctx.restore();
  }

  class Card {
    constructor(parent, title, opts = {}) {
      this.opts = opts;
      this.title = title;
      this.card = el("div", "card");
      this.header = el("div", "card-head");
      this.titleEl = el("h3", "", title);
      this.sub = el("span", "card-sub");
      this.tools = el("div", "card-tools");

      this.fitBtn = el("button", "mini-btn", "Fit");
      this.fitBtn.title = "Fit scale to trace (or middle-click chart)";
      this.fitBtn.onclick = (e) => { e.stopPropagation(); this.fitNow(); };

      this.resetBtn = el("button", "mini-btn hidden", "Reset");
      this.resetBtn.title = "Reset local zoom (or double-click chart)";
      this.resetBtn.onclick = (e) => { e.stopPropagation(); this.resetZoom(); };

      this.copyBtn = el("button", "mini-btn", "Copy");
      this.copyBtn.title = "Copy high-resolution PNG to clipboard (y)";
      this.copyBtn.onclick = (e) => { e.stopPropagation(); this.copyPng(); };

      this.pngBtn = el("button", "mini-btn", "PNG");
      this.pngBtn.title = "Download high-resolution PNG snapshot";
      this.pngBtn.onclick = (e) => { e.stopPropagation(); this.exportPng(); };

      this.maxBtn = el("button", "mini-btn", "⤢");
      this.maxBtn.title = "Maximize / restore chart (double-click header or press Z)";
      this.maxBtn.onclick = (e) => { e.stopPropagation(); if (this.opts.onMaximize) this.opts.onMaximize(); };

      this.tools.append(this.resetBtn, this.fitBtn, this.copyBtn, this.pngBtn, this.maxBtn);
      this.header.append(this.titleEl, this.sub, this.tools);
      this.header.addEventListener("dblclick", () => { if (this.opts.onMaximize) this.opts.onMaximize(); });

      this.canvas = el("canvas");
      this.canvas.addEventListener("mousedown", (e) => { if (e.button === 1) e.preventDefault(); });
      this.canvas.addEventListener("auxclick", (e) => { if (e.button === 1) e.preventDefault(); });
      this.legend = el("div", "legend");
      this.legendItems = [];
      this.tooltip = el("div", "tooltip");
      this.card.append(this.header, this.canvas, this.legend, this.tooltip);
      this.card.addEventListener("pointerenter", () => { if (this.opts.onFocus) this.opts.onFocus(); });
      parent.append(this.card);

      this.data = null;
      this.pointer = null;
      this.syncX = null;
      this.markerHits = [];
      this.maximized = false;
      this.observer = new ResizeObserver(() => this.draw());
      this.observer.observe(this.canvas);
    }

    setMaximized(flag) {
      this.maximized = !!flag;
      this.card.classList.toggle("maximized", this.maximized);
      this.maxBtn.textContent = this.maximized ? "⤡" : "⤢";
      this.maxBtn.classList.toggle("active", this.maximized);
    }

    setSyncX(x) {
      if (this.syncX !== x) {
        this.syncX = x;
        this.draw();
      }
    }

    fitNow() {}
    resetZoom() {}

    renderSnapshotBlob() {
      this.draw();
      const ratio = Math.max(window.devicePixelRatio || 1, 2);
      const cw = this.canvas.clientWidth || 640;
      const ch = this.canvas.clientHeight || 360;
      const padX = 14, headH = 30, footH = this.legendItems.length >= 2 ? 24 : 10;
      const outW = cw + padX * 2;
      const outH = headH + ch + footH;
      const off = document.createElement("canvas");
      off.width = Math.round(outW * ratio);
      off.height = Math.round(outH * ratio);
      const ctx = off.getContext("2d");
      ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
      ctx.fillStyle = token("--surface-1");
      ctx.fillRect(0, 0, outW, outH);
      ctx.strokeStyle = token("--border");
      ctx.lineWidth = 1;
      ctx.strokeRect(0.5, 0.5, outW - 1, outH - 1);

      // Header: title + live subtitle readout
      ctx.font = "600 13px system-ui, -apple-system, sans-serif";
      ctx.fillStyle = token("--accent");
      ctx.textAlign = "left";
      ctx.textBaseline = "middle";
      ctx.fillText(this.title, padX, headH / 2);
      if (this.sub.textContent) {
        ctx.font = "11.5px ui-monospace, monospace";
        ctx.fillStyle = token("--text-secondary");
        ctx.textAlign = "right";
        ctx.fillText(this.sub.textContent, outW - padX, headH / 2);
      }

      // Main chart canvas
      ctx.drawImage(this.canvas, padX, headH, cw, ch);

      // Optional legend row
      if (this.legendItems.length >= 2) {
        ctx.font = "11px ui-monospace, monospace";
        ctx.textAlign = "left";
        ctx.textBaseline = "middle";
        let lx = padX;
        const ly = headH + ch + footH / 2;
        for (const it of this.legendItems) {
          ctx.strokeStyle = it.color;
          ctx.lineWidth = 2;
          ctx.setLineDash(it.dash ? [4, 3] : []);
          ctx.beginPath();
          ctx.moveTo(lx, ly);
          ctx.lineTo(lx + 14, ly);
          ctx.stroke();
          ctx.setLineDash([]);
          ctx.fillStyle = token("--text-secondary");
          ctx.fillText(it.name, lx + 18, ly);
          lx += 26 + ctx.measureText(it.name).width;
        }
      }
      return new Promise((resolve) => off.toBlob((blob) => resolve(blob), "image/png"));
    }

    async copyPng() {
      try {
        if (!navigator.clipboard || typeof ClipboardItem === "undefined") {
          throw new Error("Clipboard image API unavailable in this browser context");
        }
        const blob = await this.renderSnapshotBlob();
        if (!blob) throw new Error("Failed to render chart snapshot");
        await navigator.clipboard.write([new ClipboardItem({ "image/png": blob })]);
        if (this.opts.onNotify) this.opts.onNotify(`Copied ${this.title} PNG to clipboard.`);
      } catch (err) {
        if (this.opts.onNotify) this.opts.onNotify(`Copy failed: ${err.message}`, true);
      }
    }

    async exportPng() {
      const blob = await this.renderSnapshotBlob();
      if (!blob) return;
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      const meta = this.opts.getExportMeta ? this.opts.getExportMeta() : {};
      const dut = sanitizeName(meta.dutName) || "vna";
      const cid = (this.opts.id || "chart").replace(/[^a-z0-9_-]/gi, "_");
      const parts = [dut, cid, localStamp()];
      if (Number.isFinite(meta.startHz) && Number.isFinite(meta.stopHz)) {
        parts.push(`${fmtCompactFreq(meta.startHz)}-${fmtCompactFreq(meta.stopHz)}`);
      }
      if (meta.points) parts.push(`${meta.points}pt`);
      a.download = `${parts.join("_")}.png`;
      a.click();
      setTimeout(() => URL.revokeObjectURL(url), 2000);
      if (this.opts.onNotify) this.opts.onNotify(`Saved ${a.download}`);
    }

    local(e) {
      const b = this.canvas.getBoundingClientRect();
      return { x: e.clientX - b.left, y: e.clientY - b.top };
    }

    hitMarkerPill(p) {
      if (!p || !this.markerHits.length) return null;
      for (let i = this.markerHits.length - 1; i >= 0; i--) {
        const b = this.markerHits[i];
        if (p.x >= b.x && p.x <= b.x + b.w && p.y >= b.y && p.y <= b.y + b.h) return b;
      }
      return null;
    }

    destroy() {
      this.observer.disconnect();
      this.card.remove();
    }

    context() {
      const ratio = window.devicePixelRatio || 1;
      const w = this.canvas.clientWidth, h = this.canvas.clientHeight;
      if (w <= 0 || h <= 0) return { ctx: null, w: 0, h: 0 };
      const rw = Math.round(w * ratio), rh = Math.round(h * ratio);
      if (this.canvas.width !== rw || this.canvas.height !== rh) {
        this.canvas.width = rw;
        this.canvas.height = rh;
      }
      const ctx = this.canvas.getContext("2d");
      ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
      ctx.fillStyle = token("--surface-1");
      ctx.fillRect(0, 0, w, h);
      ctx.font = "11px ui-monospace, monospace";
      return { ctx, w, h };
    }

    setLegend(items) {
      this.legendItems = items || [];
      this.legend.replaceChildren(...(this.legendItems.length >= 2 ? this.legendItems.map((it) => {
        const s = el("span");
        s.append(lineKey(it.color, it.dash), document.createTextNode(it.name));
        return s;
      }) : []));
    }

    showTooltip(px, py, head, rows) {
      const tip = this.tooltip;
      tip.replaceChildren(el("div", "head", head));
      for (const r of rows) {
        const line = el("div", "line");
        line.append(lineKey(r.color, r.dash), el("strong", "", r.value), el("span", "muted", r.name));
        tip.append(line);
      }
      tip.style.display = "block";
      const box = this.canvas.getBoundingClientRect(), card = this.card.getBoundingClientRect();
      let left = box.left - card.left + px + 14;
      let top = box.top - card.top + py + 12;
      if (left + tip.offsetWidth > card.width - 8) left = Math.max(8, box.left - card.left + px - tip.offsetWidth - 14);
      if (top + tip.offsetHeight > card.height - 8) top = Math.max(8, box.top - card.top + py - tip.offsetHeight - 12);
      tip.style.left = `${left}px`;
      tip.style.top = `${top}px`;
    }
  }

  class XYChart extends Card {
    constructor(parent, title, opts = {}) {
      super(parent, title, opts);
      this.lockedY = null;
      this.lastY = null;
      this.zoomX = null;
      this.drag = null;
      this.pan = null;

      this.canvas.addEventListener("pointerdown", (e) => {
        if (e.button === 1) {
          e.preventDefault();
          this.fitNow({ resetX: true });
          return;
        }
        if (!this.map || !this.data?.series?.length) return;
        if (e.button === 0 && e.shiftKey) {
          e.preventDefault();
          this.canvas.setPointerCapture(e.pointerId);
          this.pan = {
            start: this.local(e),
            xRange: [...this.map.xRange],
            yRange: [...this.map.yRange],
            fullX: [...this.map.fullX],
            moved: false,
          };
          return;
        }
        if (e.button === 0) {
          const p = this.local(e);
          this.canvas.setPointerCapture(e.pointerId);
          this.drag = { start: p, cur: p, moved: false };
        }
      });

      this.canvas.addEventListener("pointermove", (e) => {
        const p = this.local(e);
        this.pointer = p;
        if (this.pan && this.map) {
          const dx = p.x - this.pan.start.x;
          const dy = p.y - this.pan.start.y;
          if (Math.hypot(dx, dy) > 3) this.pan.moved = true;
          const xSpan = this.pan.xRange[1] - this.pan.xRange[0];
          const fullSpan = this.pan.fullX[1] - this.pan.fullX[0];
          if (xSpan < fullSpan * 0.999) {
            const df = -dx / this.map.pw * xSpan;
            let lo = this.pan.xRange[0] + df, hi = this.pan.xRange[1] + df;
            if (lo < this.pan.fullX[0]) { hi += this.pan.fullX[0] - lo; lo = this.pan.fullX[0]; }
            if (hi > this.pan.fullX[1]) { lo -= hi - this.pan.fullX[1]; hi = this.pan.fullX[1]; }
            this._emitZoomX([Math.max(this.pan.fullX[0], lo), Math.min(this.pan.fullX[1], hi)]);
          }
          const ySpan = this.pan.yRange[1] - this.pan.yRange[0];
          const dVal = dy / this.map.ph * ySpan;
          this.lockedY = [this.pan.yRange[0] + dVal, this.pan.yRange[1] + dVal];
          this._updateResetBtn();
          this.draw();
          return;
        }
        if (this.drag) {
          this.drag.cur = p;
          if (Math.abs(p.x - this.drag.start.x) > 6) this.drag.moved = true;
          this.draw();
          return;
        }
        const overPill = this.hitMarkerPill(p);
        this.canvas.style.cursor = overPill ? "pointer" : "crosshair";
        if (this.map && this.opts.onHover && this.data?.series?.length) {
          if (p.x >= this.map.pad.l && p.x <= this.map.pad.l + this.map.pw) {
            const xs = this.data.series[0].x;
            const idx = nearest(xs, this.map.toX(p.x));
            this.opts.onHover(idx >= 0 ? xs[idx] : null);
          } else {
            this.opts.onHover(null);
          }
        }
        this.draw();
      });

      this.canvas.addEventListener("pointerup", (e) => {
        if (this.pan) {
          this.pan = null;
          return;
        }
        if (!this.drag) return;
        const d = this.drag;
        this.drag = null;
        if (d.moved && this.map) {
          const x0 = this.map.toX(Math.min(d.start.x, d.cur.x));
          const x1 = this.map.toX(Math.max(d.start.x, d.cur.x));
          const [fmin, fmax] = this.map.fullX;
          const lo = Math.max(fmin, x0), hi = Math.min(fmax, x1);
          if (hi - lo > (fmax - fmin) * 0.002) {
            this._emitZoomX([lo, hi]);
          }
          this.draw();
          return;
        }
        const p = this.local(e);
        const pillHit = this.hitMarkerPill(p);
        if (pillHit && this.opts.onEditMarker) {
          this.opts.onEditMarker(pillHit.id);
          this.draw();
          return;
        }
        if (this.map && this.opts.onPick && this.data?.series?.length) {
          if (p.x >= this.map.pad.l && p.x <= this.map.pad.l + this.map.pw) {
            const xs = this.data.series[0].x;
            const idx = nearest(xs, this.map.toX(p.x));
            if (idx >= 0) this.opts.onPick(xs[idx], { shift: e.shiftKey });
          }
        }
        this.draw();
      });

      this.canvas.addEventListener("pointerleave", () => {
        this.pointer = null;
        this.tooltip.style.display = "none";
        if (this.opts.onHover) this.opts.onHover(null);
        this.draw();
      });

      this.canvas.addEventListener("wheel", (e) => {
        if (!this.map || !this.data?.series?.length) return;
        e.preventDefault();
        const p = this.local(e);
        const factor = e.deltaY > 0 ? 1.25 : 0.8;
        if (e.altKey || p.x < this.map.pad.l) {
          // Zoom Y axis around cursor Y
          const [ylo, yhi] = this.map.yRange;
          const yc = this.map.toY(p.y);
          const nlo = yc - (yc - ylo) * factor;
          const nhi = yc + (yhi - yc) * factor;
          if (nhi - nlo >= 0.5 && nhi - nlo <= 4000) {
            this.lockedY = [nlo, nhi];
            this._updateResetBtn();
            this.draw();
          }
          return;
        }
        // Zoom X axis around cursor frequency
        const [fmin, fmax] = this.map.fullX;
        const [xlo, xhi] = this.map.xRange;
        const xc = Math.max(xlo, Math.min(xhi, this.map.toX(p.x)));
        let nlo = xc - (xc - xlo) * factor;
        let nhi = xc + (xhi - xc) * factor;
        if (nhi - nlo >= (fmax - fmin) * 0.995) {
          this._emitZoomX(null);
        } else if (nhi - nlo >= (fmax - fmin) * 0.002) {
          if (nlo < fmin) { nhi += fmin - nlo; nlo = fmin; }
          if (nhi > fmax) { nlo -= nhi - fmax; nhi = fmax; }
          this._emitZoomX([Math.max(fmin, nlo), Math.min(fmax, nhi)]);
        }
      }, { passive: false });

      this.canvas.addEventListener("dblclick", () => this.resetZoom());
    }

    _emitZoomX(range) {
      if (this.opts.onZoomX) {
        this.opts.onZoomX(range);
      } else {
        this.zoomX = range;
        this._updateResetBtn();
        this.draw();
      }
    }

    setZoomX(range) {
      this.zoomX = range;
      this._updateResetBtn();
      this.draw();
    }

    _updateResetBtn() {
      const zoomed = Boolean(this.zoomX || this.lockedY);
      this.resetBtn.classList.toggle("hidden", !zoomed);
    }

    fitNow({ resetX = false } = {}) {
      this.lockedY = null;
      this.lastY = null;
      if (resetX && this.zoomX) {
        this._emitZoomX(null);
      }
      this._updateResetBtn();
      this.draw();
      if (this.opts.lockAfterFit && this.lastY) {
        this.lockedY = [...this.lastY];
        this._updateResetBtn();
      }
    }

    resetZoom() {
      this.lockedY = null;
      this._emitZoomX(null);
      if (this.opts.onResetZoom) this.opts.onResetZoom();
      this._updateResetBtn();
      this.draw();
    }

    shiftY(delta) {
      const base = this.lockedY || this.lastY || (this.map ? this.map.yRange : null);
      if (!base) return;
      this.lockedY = [Math.max(-160, base[0] + delta), Math.min(60, base[1] + delta)];
      this._updateResetBtn();
      this.draw();
    }

    scaleY(delta) {
      const base = this.lockedY || this.lastY || (this.map ? this.map.yRange : null);
      if (!base) return;
      const hi = base[1];
      const span = Math.max(4, Math.min(160, (base[1] - base[0]) + delta));
      this.lockedY = [Math.max(-160, hi - span), hi];
      this._updateResetBtn();
      this.draw();
    }

    set(data) {
      this.data = data;
      if (data.subtitle !== undefined) this.sub.textContent = data.subtitle;
      this.setLegend(data.series.map((s) => ({ name: s.name, color: s.color, dash: s.dash })));
      this.draw();
    }

    draw() {
      const { ctx, w, h } = this.context();
      if (!ctx) return;
      const visible = this.data ? this.data.series.filter((s) => s.x.length) : [];
      if (!visible.length) {
        ctx.fillStyle = token("--text-secondary");
        ctx.textAlign = "center";
        ctx.fillText("waiting for sweep…", w / 2, h / 2);
        return;
      }
      const pad = { l: 56, r: 14, t: 12, b: 24 };
      const xs = visible[0].x;
      const fullMin = xs[0], fullMax = xs[xs.length - 1] > xs[0] ? xs[xs.length - 1] : xs[0] + 1;
      let xmin = fullMin, xmax = fullMax;
      if (this.zoomX && this.zoomX[1] > this.zoomX[0]) {
        xmin = Math.max(fullMin, this.zoomX[0]);
        xmax = Math.min(fullMax, this.zoomX[1]);
        if (!(xmax > xmin)) { xmin = fullMin; xmax = fullMax; }
      }

      let ymin = Infinity, ymax = -Infinity;
      for (const s of visible) {
        for (let i = 0; i < s.x.length; i++) {
          if (s.x[i] < xmin || s.x[i] > xmax) continue;
          const v = s.y[i];
          if (Number.isFinite(v)) { ymin = Math.min(ymin, v); ymax = Math.max(ymax, v); }
        }
      }
      if (!Number.isFinite(ymin)) { ymin = -80; ymax = 10; }
      if (this.data.limit && !this.lockedY) {
        ymin = Math.min(ymin, this.data.limit.y);
        ymax = Math.max(ymax, this.data.limit.y);
      }
      if (this.opts.fixedY) [ymin, ymax] = this.opts.fixedY(ymin, ymax);
      if (this.lockedY) {
        [ymin, ymax] = this.lockedY;
      } else {
        if (!(ymax > ymin)) { ymin -= 1; ymax += 1; }
        const m = (ymax - ymin) * 0.08;
        ymin -= m; ymax += m;
        // Anti-jitter hysteresis for live auto-fit
        if (this.lastY && !this.opts.fixedY) {
          const [plo, phi] = this.lastY;
          const pspan = phi - plo;
          const nspan = ymax - ymin;
          const inside = ymin >= plo && ymax <= phi;
          if (inside && nspan > pspan * 0.55) {
            ymin = plo; ymax = phi;
          }
        }
        this.lastY = [ymin, ymax];
      }

      const pw = Math.max(10, w - pad.l - pad.r);
      const ph = Math.max(10, h - pad.t - pad.b);
      const sx = (x) => pad.l + (x - xmin) / (xmax - xmin) * pw;
      const sy = (y) => pad.t + (1 - (y - ymin) / (ymax - ymin)) * ph;
      this.map = {
        pad, pw, ph, sx, sy,
        fullX: [fullMin, fullMax],
        xRange: [xmin, xmax],
        yRange: [ymin, ymax],
        toX: (px) => xmin + (px - pad.l) / pw * (xmax - xmin),
        toY: (py) => ymin + (1 - (py - pad.t) / ph) * (ymax - ymin),
      };

      const fx = this.opts.xFormat || ((v) => fmtFreq(v, (xmax - xmin) < 1e7 ? 4 : 2));
      const fy = this.opts.yFormat || ((v) => (ymax - ymin) <= 10 ? v.toFixed(2) : v.toFixed(1));

      // Grid & axes
      ctx.fillStyle = token("--text-secondary");
      ctx.lineWidth = 1;
      ctx.textAlign = "right"; ctx.textBaseline = "middle";
      for (const v of ticks(ymin, ymax, Math.max(3, Math.floor(ph / 40))).ticks) {
        const y = Math.round(sy(v)) + 0.5;
        ctx.strokeStyle = token("--grid");
        ctx.beginPath(); ctx.moveTo(pad.l, y); ctx.lineTo(w - pad.r, y); ctx.stroke();
        ctx.fillText(fy(v), pad.l - 6, y);
      }
      ctx.textAlign = "center"; ctx.textBaseline = "top";
      for (const v of ticks(xmin, xmax, Math.max(2, Math.floor(pw / 110))).ticks) {
        const x = Math.round(sx(v)) + 0.5;
        ctx.strokeStyle = token("--grid");
        ctx.beginPath(); ctx.moveTo(x, pad.t); ctx.lineTo(x, h - pad.b); ctx.stroke();
        ctx.fillText(fx(v), x, h - pad.b + 6);
      }
      // Crisp bottom X-axis baseline for caret cursor indicators
      const axisY = Math.round(h - pad.b) + 0.5;
      ctx.strokeStyle = token("--axis");
      ctx.beginPath(); ctx.moveTo(pad.l, axisY); ctx.lineTo(w - pad.r, axisY); ctx.stroke();

      // Plot area
      ctx.save();
      ctx.beginPath(); ctx.rect(pad.l, pad.t, pw, ph); ctx.clip();

      if (this.data.limit) {
        const y = Math.round(sy(this.data.limit.y)) + 0.5;
        ctx.strokeStyle = token("--critical"); ctx.setLineDash([5, 4]);
        ctx.beginPath(); ctx.moveTo(pad.l, y); ctx.lineTo(w - pad.r, y); ctx.stroke();
        ctx.setLineDash([]);
      }

      for (const s of [...visible].reverse()) {
        ctx.strokeStyle = s.color;
        ctx.lineWidth = s.width || (s.dash ? 1.4 : 2.0);
        ctx.setLineDash(s.dash ? [6, 4] : []);
        ctx.beginPath();
        let open = false;
        for (let i = 0; i < s.x.length; i++) {
          const v = s.y[i];
          if (!Number.isFinite(v)) { open = false; continue; }
          const px = sx(s.x[i]), py = sy(v);
          if (open) ctx.lineTo(px, py); else { ctx.moveTo(px, py); open = true; }
        }
        ctx.stroke();
      }
      ctx.setLineDash([]);

      // Subtle progressive sweep-head cursor hairline (auto-hidden on fast <1500 pt sweeps)
      const primary = visible[0];
      const scanX = this.data.scanX;
      if (scanX !== null && scanX !== undefined && scanX >= xmin && scanX <= xmax) {
        const scx = Math.round(sx(scanX)) + 0.5;
        ctx.strokeStyle = "rgba(237, 186, 104, 0.14)";
        ctx.lineWidth = 1;
        ctx.setLineDash([2, 4]);
        ctx.beginPath(); ctx.moveTo(scx, pad.t); ctx.lineTo(scx, h - pad.b); ctx.stroke();
        ctx.setLineDash([]);
      }

      // Shared markers: vertical dashed line, trace dot, top value pill & bottom frequency pill
      this.markerHits = [];
      const inRangeMarkers = (this.data.markers || [])
        .filter((mk) => mk.x >= xmin && mk.x <= xmax)
        .sort((a, b) => a.x - b.x);
      const topRows = [];
      const botRows = [];
      const placeInRows = (rows, bx, bw, maxRows) => {
        for (let r = 0; r < maxRows; r++) {
          if (!rows[r]) rows[r] = [];
          if (rows[r].every(([a, b]) => bx + bw + 3 <= a || bx >= b + 3)) {
            rows[r].push([bx, bx + bw]);
            return r;
          }
        }
        return -1;
      };

      for (const mk of inRangeMarkers) {
        const col = markerColor(mk.id);
        const x = Math.round(sx(mk.x)) + 0.5;
        ctx.strokeStyle = col;
        ctx.lineWidth = 1;
        ctx.setLineDash([3, 3]);
        ctx.beginPath(); ctx.moveTo(x, pad.t); ctx.lineTo(x, h - pad.b); ctx.stroke();
        ctx.setLineDash([]);

        const yInterp = interpScalar(primary.x, primary.y, mk.x);
        let valText = "";
        if (Number.isFinite(yInterp)) {
          const py = sy(yInterp);
          ctx.fillStyle = col;
          ctx.beginPath(); ctx.arc(x, py, 4, 0, Math.PI * 2); ctx.fill();
          ctx.strokeStyle = token("--bg"); ctx.lineWidth = 1.5; ctx.stroke();
        }
        if (this.opts.formatMarkerValue) {
          valText = this.opts.formatMarkerValue(mk.x, visible, interpScalar) || "";
        } else if (Number.isFinite(yInterp)) {
          valText = `${fy(yInterp)}${this.opts.unit || ""}`;
        }

        // Top pill on vertical line: label + exact interpolated chart value
        const topText = valText ? `${mk.label} ${valText}` : mk.label;
        ctx.font = "600 10.5px ui-monospace, monospace";
        const topW = ctx.measureText(topText).width + 10;
        let topX = x + 4;
        if (topX + topW > w - pad.r - 2) topX = x - 4 - topW;
        topX = Math.max(pad.l + 2, Math.min(w - pad.r - topW - 2, topX));
        const topRow = placeInRows(topRows, topX, topW, 4);
        if (topRow >= 0) {
          const topY = pad.t + 3 + topRow * 18;
          const drawnW = drawPill(ctx, topX, topY, topText, col, 16);
          this.markerHits.push({ id: mk.id, x: topX, y: topY, w: drawnW, h: 16 });
        }

        // Bottom pill on vertical line (just above bottom-axis caret): exact marker frequency
        if (ph >= 72) {
          const botText = this.opts.xFormat ? this.opts.xFormat(mk.x) : fmtCompactFreq(mk.x);
          const botW = ctx.measureText(botText).width + 10;
          const botX = Math.max(pad.l + 2, Math.min(w - pad.r - botW - 2, x - botW / 2));
          const botRow = placeInRows(botRows, botX, botW, 2);
          if (botRow >= 0) {
            const botY = h - pad.b - 20 - botRow * 17;
            const drawnW = drawPill(ctx, botX, botY, botText, col, 15);
            this.markerHits.push({ id: mk.id, x: botX, y: botY, w: drawnW, h: 15 });
          }
        }
      }

      // Drag selection zoom box
      if (this.drag && this.drag.moved) {
        const x0 = Math.max(pad.l, Math.min(this.drag.start.x, this.drag.cur.x));
        const x1 = Math.min(w - pad.r, Math.max(this.drag.start.x, this.drag.cur.x));
        ctx.fillStyle = "rgba(237, 186, 104, 0.16)";
        ctx.fillRect(x0, pad.t, x1 - x0, ph);
        ctx.strokeStyle = token("--accent"); ctx.lineWidth = 1;
        ctx.strokeRect(x0 + 0.5, pad.t + 0.5, Math.max(0, x1 - x0 - 1), ph - 1);
        const span = Math.abs(this.map.toX(x1) - this.map.toX(x0));
        ctx.fillStyle = token("--accent"); ctx.textAlign = "center"; ctx.textBaseline = "top";
        ctx.fillText(`Zoom Δ ${fx(span)}`, (x0 + x1) / 2, pad.t + 6);
      }

      // Crosshair (local pointer OR synchronized hover from sibling chart)
      const activeX = (this.pointer && this.pointer.x >= pad.l && this.pointer.x <= w - pad.r && !this.drag?.moved)
        ? this.map.toX(this.pointer.x)
        : (this.syncX !== null && this.syncX >= xmin && this.syncX <= xmax ? this.syncX : null);

      if (activeX !== null) {
        const idx = nearest(primary.x, activeX);
        if (idx >= 0) {
          const snapped = primary.x[idx];
          const cx = Math.round(sx(snapped)) + 0.5;
          ctx.strokeStyle = this.pointer ? token("--text-secondary") : "rgba(146, 158, 174, 0.45)";
          ctx.lineWidth = 1;
          ctx.beginPath(); ctx.moveTo(cx, pad.t); ctx.lineTo(cx, h - pad.b); ctx.stroke();
          for (const s of visible) {
            const si = nearest(s.x, snapped);
            if (si >= 0 && Number.isFinite(s.y[si])) {
              ctx.fillStyle = s.color;
              ctx.beginPath(); ctx.arc(cx, sy(s.y[si]), 3.5, 0, Math.PI * 2); ctx.fill();
            }
          }
          if (this.pointer && !this.drag?.moved) {
            const rows = visible.map((s) => {
              const i = nearest(s.x, snapped);
              return { name: s.name, color: s.color, dash: s.dash, value: `${fy(s.y[i])}${this.opts.unit || ""}` };
            });
            this.showTooltip(this.pointer.x, this.pointer.y, fx(snapped), rows);
          }
        }
      }
      ctx.restore();

      // Bottom-axis caret symbols (▲): subtle translucent caret for scan head, crisp for markers/crosshair
      if (scanX !== null && scanX !== undefined && scanX >= xmin && scanX <= xmax) {
        drawCaret(ctx, sx(scanX), axisY, "rgba(237, 186, 104, 0.48)", 4.5);
      }
      for (const mk of inRangeMarkers) {
        drawCaret(ctx, sx(mk.x), axisY, markerColor(mk.id), 5.5);
      }
      if (activeX !== null && activeX >= xmin && activeX <= xmax) {
        const idx = nearest(primary.x, activeX);
        if (idx >= 0) drawCaret(ctx, sx(primary.x[idx]), axisY, token("--ok"), 5.5);
      }
    }
  }

  class SmithChart extends Card {
    constructor(parent, title, opts = {}) {
      super(parent, title, opts);
      this.zoom = 1.0;
      this.geom = null;
      this.fitBtn.textContent = "1×";
      this.fitBtn.title = "Reset Smith chart zoom 1× (or middle-click)";

      this.canvas.addEventListener("pointerdown", (e) => {
        if (e.button === 1) {
          e.preventDefault();
          this.fitNow();
        }
      });

      this.canvas.addEventListener("pointermove", (e) => {
        this.pointer = this.local(e);
        this.canvas.style.cursor = this.hitMarkerPill(this.pointer) ? "pointer" : "crosshair";
        const hit = this._nearestPoint(this.pointer);
        if (this.opts.onHover) this.opts.onHover(hit ? hit.freq : null);
        this.draw();
      });

      this.canvas.addEventListener("pointerleave", () => {
        this.pointer = null;
        this.tooltip.style.display = "none";
        if (this.opts.onHover) this.opts.onHover(null);
        this.draw();
      });

      this.canvas.addEventListener("click", (e) => {
        const p = this.local(e);
        const pillHit = this.hitMarkerPill(p);
        if (pillHit && this.opts.onEditMarker) {
          this.opts.onEditMarker(pillHit.id);
          return;
        }
        const hit = this._nearestPoint(p);
        if (hit && this.opts.onPick) this.opts.onPick(hit.freq, { shift: e.shiftKey });
      });

      this.canvas.addEventListener("wheel", (e) => {
        e.preventDefault();
        const factor = e.deltaY > 0 ? 0.8 : 1.25;
        this.zoom = Math.max(1.0, Math.min(10.0, this.zoom * factor));
        if (this.zoom < 1.05) this.zoom = 1.0;
        this.resetBtn.classList.toggle("hidden", this.zoom <= 1.01);
        this.draw();
      }, { passive: false });

      this.canvas.addEventListener("dblclick", () => this.resetZoom());
    }

    fitNow() { this.resetZoom(); }

    resetZoom() {
      this.zoom = 1.0;
      this.resetBtn.classList.add("hidden");
      this.draw();
    }

    _nearestPoint(p) {
      if (!this.geom || !this.data?.traces?.length || !this.data.f?.length) return null;
      const { cx, cy, R } = this.geom;
      const gamma = this.data.traces[0].gamma;
      const f = this.data.f;
      let bestI = -1, bestD = 36 * 36;
      for (let i = 0; i < gamma.length; i++) {
        const [re, im] = gamma[i];
        if (!Number.isFinite(re) || !Number.isFinite(im)) continue;
        const dx = (cx + re * R) - p.x;
        const dy = (cy - im * R) - p.y;
        const d2 = dx * dx + dy * dy;
        if (d2 < bestD) { bestD = d2; bestI = i; }
      }
      return bestI >= 0 ? { idx: bestI, freq: f[bestI], gamma: gamma[bestI] } : null;
    }

    set(data) {
      this.data = data;
      const z0 = data.z0 || 50;
      this.sub.textContent = `Z0=${z0}Ω${this.zoom > 1.01 ? ` · ${this.zoom.toFixed(1)}×` : ""}`;
      this.setLegend(data.traces.map((t) => ({ name: t.name, color: t.color, dash: t.dash })));
      this.draw();
    }

    draw() {
      const { ctx, w, h } = this.context();
      if (!ctx) return;
      const cx = w / 2, cy = h / 2;
      const baseR = Math.max(24, Math.min(w, h) / 2 - 20);
      const R = baseR * this.zoom;
      this.geom = { cx, cy, R, baseR };

      ctx.save();
      ctx.beginPath(); ctx.arc(cx, cy, baseR, 0, Math.PI * 2); ctx.clip();

      ctx.strokeStyle = token("--grid"); ctx.lineWidth = 1;
      for (const r of [0, 0.2, 0.5, 1, 2, 5]) {
        const rc = R / (1 + r), gx = cx + R * (r / (1 + r));
        ctx.beginPath(); ctx.arc(gx, cy, rc, 0, Math.PI * 2); ctx.stroke();
      }
      for (const x of [-5, -2, -1, -0.5, -0.2, 0.2, 0.5, 1, 2, 5]) {
        const rx = R / Math.abs(x);
        ctx.beginPath(); ctx.arc(cx + R, cy - R / x, rx, 0, Math.PI * 2); ctx.stroke();
      }
      ctx.beginPath(); ctx.moveTo(cx - R, cy); ctx.lineTo(cx + R, cy); ctx.stroke();

      // Center 50-ohm cross
      ctx.strokeStyle = "rgba(104, 219, 204, 0.35)";
      ctx.beginPath(); ctx.moveTo(cx - 5, cy); ctx.lineTo(cx + 5, cy); ctx.moveTo(cx, cy - 5); ctx.lineTo(cx, cy + 5); ctx.stroke();

      if (this.data?.traces?.length) {
        const f = this.data.f || [];
        const z0 = this.data.z0 || 50;
        for (const tr of [...this.data.traces].reverse()) {
          ctx.strokeStyle = tr.color;
          ctx.lineWidth = tr.dash ? 1.5 : 2.0;
          ctx.setLineDash(tr.dash ? [5, 3] : []);
          ctx.beginPath();
          let open = false;
          for (const [re, im] of tr.gamma) {
            if (!Number.isFinite(re) || !Number.isFinite(im)) { open = false; continue; }
            const px = cx + re * R, py = cy - im * R;
            if (open) ctx.lineTo(px, py); else { ctx.moveTo(px, py); open = true; }
          }
          ctx.stroke();
        }
        ctx.setLineDash([]);

        // Markers on primary trace
        const primary = this.data.traces[0];
        if (this.data.scanX !== null && this.data.scanX !== undefined && f.length) {
          const si = nearest(f, this.data.scanX);
          if (si >= 0 && si < primary.gamma.length) {
            const [sre, sim] = primary.gamma[si];
            if (Number.isFinite(sre) && Number.isFinite(sim)) {
              ctx.fillStyle = "rgba(237, 186, 104, 0.42)";
              ctx.beginPath(); ctx.arc(cx + sre * R, cy - sim * R, 2.8, 0, Math.PI * 2); ctx.fill();
            }
          }
        }
        this.markerHits = [];
        for (const mk of (this.data.markers || [])) {
          if (!f.length || mk.x < f[0] || mk.x > f[f.length - 1]) continue;
          const [re, im] = interpPair(f, primary.gamma, mk.x);
          if (!Number.isFinite(re) || !Number.isFinite(im)) continue;
          const col = markerColor(mk.id);
          const px = cx + re * R, py = cy - im * R;
          ctx.fillStyle = col;
          ctx.beginPath(); ctx.arc(px, py, 5, 0, Math.PI * 2); ctx.fill();
          ctx.strokeStyle = token("--bg"); ctx.lineWidth = 1.6; ctx.stroke();
          this.markerHits.push({ id: mk.id, x: px - 8, y: py - 8, w: 16, h: 16 });
        }

        // Hover / synchronized point highlight
        let hiIdx = -1;
        if (this.pointer) {
          const hit = this._nearestPoint(this.pointer);
          if (hit) hiIdx = hit.idx;
        } else if (this.syncX !== null && f.length) {
          hiIdx = nearest(f, this.syncX);
        }
        if (hiIdx >= 0 && hiIdx < primary.gamma.length) {
          const [re, im] = primary.gamma[hiIdx];
          const px = cx + re * R, py = cy - im * R;
          ctx.fillStyle = token("--ok");
          ctx.beginPath(); ctx.arc(px, py, 5, 0, Math.PI * 2); ctx.fill();
          ctx.strokeStyle = token("--bg"); ctx.lineWidth = 2; ctx.stroke();

          if (this.pointer) {
            const mag = Math.hypot(re, im);
            const db = 20 * Math.log10(Math.max(mag, 1e-12));
            const ang = Math.atan2(im, re) * 180 / Math.PI;
            const swr = (1 + Math.min(mag, 0.99999)) / (1 - Math.min(mag, 0.99999));
            const dr = 1 - re, di = -im, denom = Math.max(dr * dr + di * di, 1e-18);
            const zr = z0 * ((1 + re) * dr + im * di) / denom;
            const zi = z0 * (im * dr - (1 + re) * di) / denom;
            this.showTooltip(this.pointer.x, this.pointer.y, fmtFreq(f[hiIdx], 4), [
              { name: "S11", color: primary.color, value: `${db.toFixed(2)} dB` },
              { name: "SWR", color: token("--accent"), value: swr >= 100 ? ">99.9" : swr.toFixed(2) },
              { name: "Z", color: token("--text-secondary"), value: `${zr.toFixed(1)} ${zi >= 0 ? "+" : "−"} ${Math.abs(zi).toFixed(1)}j Ω` },
              { name: "Γ", color: token("--text-secondary"), value: `${mag.toFixed(3)} ∠${ang.toFixed(1)}°` },
            ]);
          }
        } else if (this.pointer) {
          this.tooltip.style.display = "none";
        }
      }
      ctx.restore();

      // Outer border circle & labels
      ctx.strokeStyle = token("--axis"); ctx.lineWidth = 1.2;
      ctx.beginPath(); ctx.arc(cx, cy, baseR, 0, Math.PI * 2); ctx.stroke();
      ctx.fillStyle = token("--text-secondary"); ctx.textAlign = "center"; ctx.textBaseline = "middle";
      if (this.zoom <= 1.01) {
        ctx.fillText("0", cx - baseR - 9, cy);
        ctx.fillText("∞", cx + baseR + 10, cy);
      } else {
        ctx.fillText(`${this.zoom.toFixed(1)}×`, cx, cy - baseR - 10);
      }
      if (this.data) {
        const z0 = this.data.z0 || 50;
        this.sub.textContent = `Z0=${z0}Ω${this.zoom > 1.01 ? ` · ${this.zoom.toFixed(1)}×` : ""}`;
      }
    }
  }

  return { XYChart, SmithChart, fmtFreq, fmtCompactFreq, sanitizeName, localStamp, markerColor, interpPair, series, el };
})();
