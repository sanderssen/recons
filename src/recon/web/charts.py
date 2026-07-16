"""Tiny server-side SVG charts — no JS lib, no CDN, fully self-contained.

The dashboard needs bar charts of monthly spend (headline total + per-category
small multiples) with a budget reference line. Rather than vendor a charting
library, we emit inline SVG computed in Python. Values passed in are already
presentation-ready positive magnitudes (spend), budgets likewise.
"""

from __future__ import annotations

import math

BLUE = "#2563eb"
RED = "#dc2626"
MUTED = "#9ca3af"


def nice_max(v: float) -> float:
    """Round a value up to a clean axis maximum (1/2/2.5/5 × 10ⁿ)."""
    if v <= 0:
        return 1.0
    mag = 10 ** math.floor(math.log10(v))
    for m in (1, 2, 2.5, 5, 10):
        if v <= m * mag:
            return m * mag
    return 10 * mag


def bar_chart(labels: list[str], values: list[float], budget: float | None = None,
              width: int = 720, height: int = 200, axis: bool = True) -> str:
    """Bar chart of ``values`` (positive magnitudes). Bars over ``budget`` turn red;
    a dashed red line marks the budget. Returns an SVG fragment."""
    pad_l = 48 if axis else 6
    pad_b = 16 if axis else 4
    pad_t, pad_r = 8, 6
    plot_w = width - pad_l - pad_r
    plot_h = height - pad_b - pad_t
    vmax = nice_max(max(values + ([budget] if budget else []) + [0.0]))
    n = max(len(values), 1)
    bw = plot_w / n

    parts: list[str] = []
    # baseline
    parts.append(f'<line x1="{pad_l}" y1="{pad_t+plot_h}" x2="{pad_l+plot_w}" '
                 f'y2="{pad_t+plot_h}" stroke="{MUTED}" stroke-width="0.5"/>')
    for i, v in enumerate(values):
        h = (v / vmax) * plot_h if vmax else 0
        x = pad_l + i * bw + bw * 0.1
        y = pad_t + plot_h - h
        over = budget is not None and v > budget
        parts.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="{bw*0.8:.1f}" '
                     f'height="{h:.1f}" fill="{RED if over else BLUE}" '
                     f'rx="1"><title>{labels[i]}: {v:,.0f}</title></rect>')
    if budget:
        by = pad_t + plot_h - (budget / vmax) * plot_h
        parts.append(f'<line x1="{pad_l}" y1="{by:.1f}" x2="{pad_l+plot_w}" y2="{by:.1f}" '
                     f'stroke="{RED}" stroke-width="1" stroke-dasharray="4 3"/>')
    if axis:
        parts.append(f'<text x="{pad_l-4}" y="{pad_t+8}" text-anchor="end" '
                     f'font-size="10" fill="{MUTED}">{vmax:,.0f}</text>')
        parts.append(f'<text x="{pad_l-4}" y="{pad_t+plot_h}" text-anchor="end" '
                     f'font-size="10" fill="{MUTED}">0</text>')
        if labels:
            parts.append(f'<text x="{pad_l}" y="{height-3}" font-size="9" '
                         f'fill="{MUTED}">{labels[0]}</text>')
            parts.append(f'<text x="{pad_l+plot_w}" y="{height-3}" text-anchor="end" '
                         f'font-size="9" fill="{MUTED}">{labels[-1]}</text>')

    return (f'<svg viewBox="0 0 {width} {height}" width="100%" '
            f'preserveAspectRatio="none" style="display:block;">{"".join(parts)}</svg>')
