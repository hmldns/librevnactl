"""Pure Rich Segment braille chart renderer in tinysactl's crisp amber/teal/rose aesthetic."""
from __future__ import annotations

import math
import numpy as np
from rich.segment import Segment
from rich.style import Style

GUTTER = 7
DOTS = ((0x01, 0x02, 0x04, 0x40), (0x08, 0x10, 0x20, 0x80))

AMBER = "#edba68"
TEAL = "#68dbcc"
ROSE = "#f48b91"
MARKER = "#d787ff"
BLUE = "#5eb1ff"
LIME = "#96d646"
GOLD = "#ffd75f"

MARKER_COLORS = (MARKER, BLUE, LIME, GOLD)


def marker_color(marker_id: int) -> str:
    return MARKER_COLORS[(max(1, int(marker_id)) - 1) % len(MARKER_COLORS)]


def marker_style(marker_id: int) -> Style:
    return Style(color=marker_color(marker_id), bold=True)


def marker_layer(marker_id: int) -> str:
    idx = ((max(1, int(marker_id)) - 1) % len(MARKER_COLORS)) + 1
    return f"marker{idx}"


LAYERS = {
    "grid": (0, Style(color="#3a4048")),
    "limit": (1, Style(color=ROSE)),
    "memory": (2, Style(color="#7a8494")),
    "hold": (3, Style(color=AMBER)),
    "secondary": (4, Style(color=AMBER)),
    "live": (5, Style(color=TEAL, bold=True)),
    "scan": (6, Style(color=AMBER)),
    "marker": (7, Style(color=MARKER)),
    "marker1": (7, Style(color=MARKER)),
    "marker2": (7, Style(color=BLUE)),
    "marker3": (7, Style(color=LIME)),
    "marker4": (7, Style(color=GOLD)),
}
STALE_LAYERS = {k: (prio, Style(color="#555a60")) for k, (prio, _) in LAYERS.items()}

AXIS = Style(color="#8a8f98")
TEXT = Style(color="#c8ccd2")
DIM = Style(color="#6a6f78")
TITLE = Style(color=AMBER, bold=True)
SCAN_CARET = Style(color=AMBER, bold=True)
MARKER_TEXT = Style(color=MARKER, bold=True)
PEAK = Style(color="#f0d264", bold=True)


def nice_step(span: float, max_ticks: int) -> float:
    if span <= 0:
        return 1.0
    raw = span / max(1, max_ticks)
    mag = 10 ** math.floor(math.log10(raw))
    for mult in (1.0, 2.0, 2.5, 5.0, 10.0):
        if mult * mag >= raw:
            return mult * mag
    return 10.0 * mag


def value_ticks(low: float, high: float, max_ticks: int) -> list[float]:
    step = nice_step(high - low, max_ticks)
    first = math.ceil(low / step - 1e-9) * step
    ticks = []
    v = first
    while v <= high + step * 1e-6 and len(ticks) < 32:
        ticks.append(v)
        v += step
    return ticks


def frequency_ticks(start: float, stop: float, max_ticks: int) -> list[tuple[float, str]]:
    span = stop - start
    if span <= 0 or max_ticks < 1:
        return []
    step = nice_step(span, max_ticks)
    peak = max(abs(start), abs(stop))
    scale, unit = (1e9, "G") if peak >= 1e9 else (1e6, "M") if peak >= 1e6 else (1e3, "k") if peak >= 1e3 else (1.0, "")
    decimals = max(0, -math.floor(math.log10(step / scale) + 1e-9)) if step / scale > 0 else 0
    first = math.ceil(start / step - 1e-9) * step
    ticks = []
    v = first
    while v <= stop + step * 1e-6 and len(ticks) < 32:
        ticks.append((v, f"{v / scale:.{decimals}f}{unit}"))
        v += step
    return ticks


class BrailleCanvas:
    """Layered 2x4 braille dot canvas with text overlay, outputting Rich Segment rows."""

    def __init__(self, width: int, height: int):
        self.width = max(1, width)
        self.height = max(1, height)
        self.cols = self.width * 2
        self.rows_px = self.height * 4
        self.masks: list[list[dict[str, int]]] = [[{} for _ in range(self.width)] for _ in range(self.height)]
        self.text: dict[tuple[int, int], tuple[str, Style]] = {}

    def dot(self, x: int, y: int, layer: str) -> None:
        if 0 <= x < self.cols and 0 <= y < self.rows_px:
            cell = self.masks[y // 4][x // 2]
            cell[layer] = cell.get(layer, 0) | DOTS[x % 2][y % 4]

    def line(self, a: tuple[int, int], b: tuple[int, int], layer: str) -> None:
        (ax, ay), (bx, by) = a, b
        steps = max(abs(bx - ax), abs(by - ay), 1)
        for s in range(steps + 1):
            self.dot(round(ax + (bx - ax) * s / steps), round(ay + (by - ay) * s / steps), layer)

    def polyline(self, pts: list[tuple[int, int] | None], layer: str) -> None:
        prev = None
        for pt in pts:
            if pt is None:
                prev = None
                continue
            if prev is None:
                self.dot(pt[0], pt[1], layer)
            else:
                self.line(prev, pt, layer)
            prev = pt

    def put_text(self, row: int, col: int, text: str, style: Style) -> None:
        for i, ch in enumerate(text):
            if 0 <= row < self.height and 0 <= col + i < self.width:
                self.text[(row, col + i)] = (ch, style)

    def to_rows(self, *, stale: bool = False) -> list[list[Segment]]:
        palette = STALE_LAYERS if stale else LAYERS
        out: list[list[Segment]] = []
        for r in range(self.height):
            segs: list[Segment] = []
            for c in range(self.width):
                if (r, c) in self.text:
                    segs.append(Segment(*self.text[(r, c)]))
                    continue
                cell = self.masks[r][c]
                if not cell:
                    segs.append(Segment(" "))
                    continue
                mask = 0
                for v in cell.values():
                    mask |= v
                top = max(cell, key=lambda name: palette[name][0])
                segs.append(Segment(chr(0x2800 + mask), palette[top][1]))
            out.append(list(Segment.simplify(segs)))
        return out


def fit_db_range(
    values: np.ndarray,
    prev: tuple[float, float] | None = None,
    *,
    hysteresis: bool = False,
) -> tuple[float, float]:
    """Compute a clean, nice-stepped dB (lo, hi) range for one trace, with optional anti-jitter hysteresis."""
    finite = values[np.isfinite(values)]
    if not len(finite):
        return (-70.0, 10.0)
    vmin, vmax = float(np.min(finite)), float(np.max(finite))
    if hysteresis and prev is not None:
        plo, phi = prev
        pspan = phi - plo
        if pspan > 0:
            margin = pspan * 0.04
            trace_span = vmax - vmin
            # Keep previous bounds steady unless trace exits them or shrinks below 30% of chart height
            if vmin >= plo + margin * 0.25 and vmax <= phi - margin * 0.25 and (
                trace_span >= pspan * 0.30 or pspan <= 6.0
            ):
                return prev
    raw_span = max(vmax - vmin, 2.0)
    step = 1.0 if raw_span <= 6.0 else 2.0 if raw_span <= 14.0 else 5.0 if raw_span <= 40.0 else 10.0
    pad = max(step * 0.5, raw_span * 0.12)
    hi = math.ceil((vmax + pad) / step) * step
    lo = math.floor((vmin - pad) / step) * step
    if hi - lo < step * 3:
        lo = hi - step * 3
    return (max(-140.0, lo), min(40.0, hi))


def nice_y_range(values: np.ndarray, *, min_span: float = 2.0, floor=None, ceiling=None) -> tuple[float, float]:
    finite = values[np.isfinite(values)]
    if not len(finite):
        return (0.0, 1.0)
    lo, hi = float(np.min(finite)), float(np.max(finite))
    if hi - lo < min_span:
        mid = (hi + lo) * 0.5
        lo, hi = mid - min_span * 0.5, mid + min_span * 0.5
    pad = (hi - lo) * 0.08
    lo, hi = lo - pad, hi + pad
    if floor is not None:
        lo = max(lo, floor)
    if ceiling is not None:
        hi = min(hi, ceiling)
    if hi <= lo:
        hi = lo + 1.0
    return (lo, hi)


def render_xy_chart(
    width: int,
    height: int,
    title: str,
    series: list[tuple[np.ndarray, np.ndarray, str]],
    x_range: tuple[float, float],
    y_range: tuple[float, float],
    *,
    x_is_freq: bool = True,
    x_unit: str = "m",
    y_fmt: str = "{:.0f}",
    hlines: list[tuple[float, str]] = (),
    marker_x: float | None = None,
    markers: list[dict] | None = None,
    scan_x: float | None = None,
    show_scan_line: bool = False,
    stale: bool = False,
    subtitle: str = "",
) -> list[list[Segment]]:
    """Render an XY chart with title row, left Y-axis gutter, braille plot, axis caret bar, and X ruler."""
    if width < 14 or height < 4:
        return [[Segment(" " * max(1, width))]]
    plot_w = max(4, width - GUTTER)
    two_row_axis = height >= 7
    plot_h = max(2, height - (3 if two_row_axis else 2))
    canvas = BrailleCanvas(plot_w, plot_h)
    x0, x1 = x_range
    y0, y1 = y_range
    if x1 <= x0:
        x1 = x0 + 1.0
    if y1 <= y0:
        y1 = y0 + 1.0

    def to_x(x: float) -> int:
        return max(0, min(canvas.cols - 1, round((x - x0) / (x1 - x0) * (canvas.cols - 1))))

    def to_y(y: float) -> int:
        clamped = min(max(y, y0), y1)
        return max(0, min(canvas.rows_px - 1, round((1.0 - (clamped - y0) / (y1 - y0)) * (canvas.rows_px - 1))))

    yticks = value_ticks(y0, y1, max(2, plot_h // 3))
    tick_rows: dict[int, str] = {}
    for val in yticks:
        py = to_y(val)
        for px in range(0, canvas.cols, 4):
            canvas.dot(px, py, "grid")
        r = py // 4
        if r not in tick_rows:
            tick_rows[r] = y_fmt.format(val)

    xticks = (
        frequency_ticks(x0, x1, max(2, plot_w // 12))
        if x_is_freq
        else [(v, f"{v:.2g}{x_unit}") for v in value_ticks(x0, x1, max(2, plot_w // 10))]
    )
    for xv, _ in xticks:
        px = to_x(xv)
        for py in range(0, canvas.rows_px, 3):
            canvas.dot(px, py, "grid")

    for yv, layer in hlines:
        if y0 <= yv <= y1:
            py = to_y(yv)
            for px in range(0, canvas.cols, 3):
                canvas.dot(px, py, layer)

    scan_col: int | None = None
    if scan_x is not None and x0 <= scan_x <= x1:
        sx = to_x(scan_x)
        scan_col = sx // 2
        if show_scan_line:
            for py in range(0, canvas.rows_px, 4):
                canvas.dot(sx, py, "scan")

    marker_cols: dict[int, Style] = {}
    eff_markers: list[dict] = list(markers) if markers else ([{"id": 1, "x": marker_x}] if marker_x is not None else [])
    in_range_markers: list[tuple[int, int, dict]] = []
    for mk in eff_markers:
        mx_val = mk.get("x")
        if mx_val is None or not (x0 <= mx_val <= x1):
            continue
        mid = int(mk.get("id", 1))
        col = to_x(float(mx_val)) // 2
        marker_cols[col] = marker_style(mid) if not stale else AXIS
        in_range_markers.append((col, mid, mk))

    for xs, ys, layer in series:
        pts: list[tuple[int, int] | None] = []
        for x, y in zip(xs, ys):
            if np.isfinite(x) and np.isfinite(y) and x0 <= x <= x1:
                pts.append((to_x(float(x)), to_y(float(y))))
            else:
                pts.append(None)
        canvas.polyline(pts, layer)

    # Render inline marker tag + value labels on vertical marker lines (collision-avoiding)
    occupied_rows: list[list[tuple[int, int]]] = []
    for col, mid, mk in sorted(in_range_markers, key=lambda item: item[0]):
        lbl = str(mk.get("label") or "").strip()
        val = str(mk.get("value") or "").strip()
        txt = f"{lbl} {val}".strip() if (lbl or val) else ""
        if not txt or plot_w < 6:
            continue
        if len(txt) > plot_w - 1:
            txt = txt[: max(1, plot_w - 1)]
        # Prefer placing just to the right of the vertical line, flip left near right edge
        c_start = col + 1
        if c_start + len(txt) > plot_w:
            c_start = col - len(txt)
        c_start = max(0, min(plot_w - len(txt), c_start))
        c_end = c_start + len(txt)
        row_idx = 0
        max_label_rows = max(1, min(4, plot_h))
        while row_idx < max_label_rows:
            if row_idx >= len(occupied_rows):
                occupied_rows.append([])
            if all(c_end + 1 <= a or c_start >= b + 1 for a, b in occupied_rows[row_idx]):
                break
            row_idx += 1
        if row_idx < max_label_rows:
            occupied_rows[row_idx].append((c_start, c_end))
            canvas.put_text(row_idx, c_start, txt, marker_style(mid) if not stale else DIM)

    # Draw cell-centered vertical marker lines (┆) aligned with bottom-axis ▲ carets without overwriting traces/labels
    trace_layers = ("live", "secondary", "hold", "memory", "limit")
    for col, mid, _mk in in_range_markers:
        line_style = Style(color=marker_color(mid)) if not stale else DIM
        for r in range(plot_h):
            if (r, col) in canvas.text:
                continue
            cell = canvas.masks[r][col]
            if any(layer in cell for layer in trace_layers):
                continue
            canvas.put_text(r, col, "┆", line_style)

    # Compose rows: title + plot with gutter + bottom axis caret bar + X labels
    rows: list[list[Segment]] = []
    title_line = [Segment(" " * GUTTER), Segment(title, TITLE)]
    if subtitle:
        title_line.append(Segment(f"  {subtitle}", DIM))
    rows.append(title_line)

    plot_rows = canvas.to_rows(stale=stale)
    for r, segs in enumerate(plot_rows):
        lbl = tick_rows.get(r, "")
        edge = "┤" if lbl else "│"
        gutter = [Segment(lbl.rjust(GUTTER - 1)[-(GUTTER - 1):], AXIS), Segment(edge, AXIS)]
        rows.append(gutter + segs)

    placed: list[tuple[int, str]] = []
    tick_cols: set[int] = set()
    for xv, lbl in xticks:
        col = to_x(xv) // 2
        if 0 <= col < plot_w:
            tick_cols.add(col)
            start_c = max(0, min(plot_w - len(lbl), col - len(lbl) // 2))
            if not placed or start_c >= placed[-1][0] + len(placed[-1][1]) + 1:
                placed.append((start_c, lbl))

    ruler_chars = list(" " * plot_w)
    for pos, lbl in placed:
        for i, ch in enumerate(lbl):
            if pos + i < plot_w:
                ruler_chars[pos + i] = ch

    if two_row_axis:
        axis_segs: list[Segment] = [Segment(" " * (GUTTER - 1) + "└", AXIS)]
        for c in range(plot_w):
            if c in marker_cols:
                axis_segs.append(Segment("▲", marker_cols[c]))
            elif scan_col is not None and c == scan_col:
                axis_segs.append(Segment("▲", SCAN_CARET if not stale else AXIS))
            elif c in tick_cols:
                axis_segs.append(Segment("┴", AXIS))
            else:
                axis_segs.append(Segment("─", AXIS))
        rows.append(list(Segment.simplify(axis_segs)))
        rows.append([Segment(" " * GUTTER), Segment("".join(ruler_chars), AXIS)])
    else:
        r_segs: list[Segment] = [Segment(" " * (GUTTER - 1) + "└", AXIS)]
        for c, ch in enumerate(ruler_chars):
            if c in marker_cols:
                r_segs.append(Segment("▲", marker_cols[c]))
            elif scan_col is not None and c == scan_col:
                r_segs.append(Segment("▲", SCAN_CARET if not stale else AXIS))
            else:
                r_segs.append(Segment(ch, AXIS))
        rows.append(list(Segment.simplify(r_segs)))
    return rows


def render_smith_chart(
    width: int,
    height: int,
    gamma1: np.ndarray,
    gamma2: np.ndarray | None = None,
    *,
    cursor: int | None = None,
    markers: list[dict] | None = None,
    scan_idx: int | None = None,
    stale: bool = False,
    subtitle: str = "",
) -> list[list[Segment]]:
    """Render a Smith chart with |Gamma|=1 circle, R=1 circle, X=+-1 arcs, and S11/S22 traces."""
    if width < 12 or height < 5:
        return [[Segment(" " * max(1, width))]]
    plot_h = max(3, height - 1)
    canvas = BrailleCanvas(width, plot_h)
    radius = max(4.0, (min(canvas.cols - 8, canvas.rows_px) - 2) * 0.5)
    cx = (canvas.cols - 1) * 0.5
    cy = (canvas.rows_px - 1) * 0.5

    def to_dot(g: complex) -> tuple[int, int]:
        return (round(cx + g.real * radius), round(cy - g.imag * radius))

    # Unit circle |Gamma| = 1
    steps = max(36, int(2 * math.pi * radius * 1.6))
    for k in range(steps):
        ang = 2.0 * math.pi * k / steps
        canvas.dot(round(cx + radius * math.cos(ang)), round(cy - radius * math.sin(ang)), "grid")

    # Constant resistance circle R = 1 (50 Ohm): center (0.5, 0), radius 0.5
    r1_steps = max(24, int(math.pi * radius * 1.2))
    for k in range(r1_steps):
        ang = 2.0 * math.pi * k / r1_steps
        gx = 0.5 + 0.5 * math.cos(ang)
        gy = 0.5 * math.sin(ang)
        canvas.dot(round(cx + gx * radius), round(cy - gy * radius), "grid")

    # Horizontal & vertical axes
    for x in range(round(cx - radius), round(cx + radius) + 1, 2):
        canvas.dot(x, round(cy), "grid")
    for y in range(round(cy - radius), round(cy + radius) + 1, 2):
        canvas.dot(round(cx), y, "grid")

    # S22 (secondary amber) then S11 (primary teal)
    if gamma2 is not None and np.any(np.abs(gamma2) > 0):
        canvas.polyline([to_dot(complex(v)) if np.isfinite(v) and abs(v) <= 1.2 else None for v in gamma2], "secondary")
    canvas.polyline([to_dot(complex(v)) if np.isfinite(v) and abs(v) <= 1.2 else None for v in gamma1], "live")

    # Labels
    mid_row = round(cy) // 4
    left_col = max(0, (round(cx - radius) // 2) - 2)
    right_col = min(width - 1, (round(cx + radius) // 2) + 1)
    canvas.put_text(mid_row, left_col, "0", DIM)
    canvas.put_text(mid_row, right_col, "∞", DIM)

    if scan_idx is not None and 0 <= scan_idx < len(gamma1) and np.isfinite(gamma1[scan_idx]):
        sx, sy = to_dot(complex(gamma1[scan_idx]))
        canvas.put_text(sy // 4, sx // 2, "◆", SCAN_CARET if not stale else DIM)

    eff_smith_markers = list(markers) if markers else ([{"id": 1, "idx": cursor}] if cursor is not None else [])
    for mk in eff_smith_markers:
        g = mk.get("gamma")
        if g is None:
            idx = mk.get("idx")
            if idx is None or not (0 <= idx < len(gamma1)):
                continue
            g = complex(gamma1[idx])
        else:
            g = complex(g)
        if not np.isfinite(g):
            continue
        mid = int(mk.get("id", 1))
        st = marker_style(mid) if not stale else DIM
        mx, my = to_dot(g)
        canvas.put_text(my // 4, mx // 2, "●", st)

    title_row = [Segment(" Smith · S11", TITLE)]
    if gamma2 is not None and np.any(np.abs(gamma2) > 0):
        title_row.append(Segment(" / S22", Style(color=AMBER)))
    if subtitle:
        title_row.append(Segment(f"  {subtitle}", DIM))
    return [title_row] + canvas.to_rows(stale=stale)
