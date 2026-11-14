"""Draw the demo samples' intensity distributions for "A Tour of the Demo".

What the figure is for: the tour's opening section, "The Analysis", shows the
three demo samples as three density curves stacked on one intensity axis, so a
reader sees the treated samples' cells shift to higher intensity before the
pipeline is introduced.  The dashed line is the cutoff the demo's ``label``
step uses (its ``threshold``, 150).

It reads the samples ``wfc demo`` registers (``wfc/demo/assets/samples``) and
writes ``userdocs/guide/_images/demo-intensity-distributions.svg``.  Standard
library only.  Run it again whenever the demo's samples or threshold change::

    python userdocs/_sphinx/demo_intensity_figure.py
"""

from __future__ import annotations

import csv
import math
import statistics
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SAMPLES_DIR = REPO / "wfc" / "demo" / "assets" / "samples"
OUT = REPO / "userdocs" / "guide" / "_images" / "demo-intensity-distributions.svg"

# (file stem, label drawn beside the strip)
SAMPLES = [("ctrl_01", "ctrl_01 · control"), ("treat_01", "treat_01 · treated"),
           ("treat_02", "treat_02 · treated")]
THRESHOLD = 150.0          # the demo pipeline's `threshold` for the label step
X_MIN, X_MAX = 0.0, 340.0  # shared intensity axis
TICKS = (50, 100, 150, 200, 250, 300)

# Colours that read on both the dark and the light page.
CURVE, CUTOFF, TEXT, AXIS = "#14b8a6", "#e39a5c", "#8b949e", "#6b7280"

WIDTH, LEFT, RIGHT = 860, 150, 24
STRIP, GAP, TOP, BOTTOM = 96, 14, 34, 46
POINTS = 240


def intensities(stem: str) -> list[float]:
    """The sample's intensity values, leaving out the cells that have none."""
    with open(SAMPLES_DIR / f"{stem}.csv", newline="", encoding="utf-8") as fh:
        return [float(row["intensity"]) for row in csv.DictReader(fh) if row["intensity"]]


def density(values: list[float], xs: list[float]) -> list[float]:
    """A Gaussian kernel density estimate with Silverman's bandwidth."""
    n = len(values)
    spread = statistics.stdev(values)
    q = statistics.quantiles(values, n=4)
    bandwidth = 0.9 * min(spread, (q[2] - q[0]) / 1.34) * n ** -0.2
    norm = 1.0 / (n * bandwidth * math.sqrt(2 * math.pi))
    return [norm * sum(math.exp(-0.5 * ((x - v) / bandwidth) ** 2) for v in values) for x in xs]


def main() -> None:
    xs = [X_MIN + (X_MAX - X_MIN) * i / (POINTS - 1) for i in range(POINTS)]
    curves = [(label, density(intensities(stem), xs)) for stem, label in SAMPLES]
    peak = max(max(ys) for _, ys in curves)  # one scale, so heights compare

    plot_w = WIDTH - LEFT - RIGHT
    height = TOP + len(curves) * STRIP + (len(curves) - 1) * GAP + BOTTOM

    def px(x: float) -> float:
        return LEFT + (x - X_MIN) / (X_MAX - X_MIN) * plot_w

    font = "font-family=\"system-ui, -apple-system, 'Segoe UI', sans-serif\""
    out = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {WIDTH} {height}" '
        f'width="{WIDTH}" height="{height}" role="img">',
        "<title>Intensity distributions of the three demo samples</title>",
    ]
    base_last = 0.0
    for i, (label, ys) in enumerate(curves):
        base = TOP + i * (STRIP + GAP) + STRIP
        base_last = base
        pts = " ".join(f"{px(x):.1f},{base - (y / peak) * (STRIP - 8):.1f}" for x, y in zip(xs, ys))
        out.append(f'<polygon points="{px(X_MIN):.1f},{base} {pts} {px(X_MAX):.1f},{base}" '
                   f'fill="{CURVE}" fill-opacity="0.28"/>')
        out.append(f'<polyline points="{pts}" fill="none" stroke="{CURVE}" stroke-width="2.2"/>')
        out.append(f'<line x1="{LEFT}" y1="{base}" x2="{WIDTH - RIGHT}" y2="{base}" '
                   f'stroke="{AXIS}" stroke-width="1"/>')
        out.append(f'<text x="{LEFT - 14}" y="{base - STRIP / 2 + 5:.0f}" text-anchor="end" '
                   f'{font} font-size="15" fill="{TEXT}">{label}</text>')

    # The cutoff, through all three strips.
    cx = px(THRESHOLD)
    out.append(f'<line x1="{cx:.1f}" y1="{TOP - 6}" x2="{cx:.1f}" y2="{base_last}" '
               f'stroke="{CUTOFF}" stroke-width="2" stroke-dasharray="6 5"/>')
    out.append(f'<text x="{cx:.1f}" y="{TOP - 14}" text-anchor="middle" {font} font-size="14" '
               f'fill="{CUTOFF}">cutoff {THRESHOLD:g}</text>')

    for tick in TICKS:
        tx = px(tick)
        out.append(f'<line x1="{tx:.1f}" y1="{base_last}" x2="{tx:.1f}" y2="{base_last + 6}" '
                   f'stroke="{AXIS}" stroke-width="1"/>')
        out.append(f'<text x="{tx:.1f}" y="{base_last + 22}" text-anchor="middle" {font} '
                   f'font-size="13" fill="{TEXT}">{tick}</text>')
    out.append(f'<text x="{LEFT + plot_w / 2:.0f}" y="{height - 6}" text-anchor="middle" {font} '
               f'font-size="14" fill="{TEXT}">intensity</text>')
    out.append("</svg>")

    OUT.write_text("\n".join(out) + "\n", encoding="utf-8", newline="\n")
    print(f"wrote {OUT.relative_to(REPO)}")


if __name__ == "__main__":
    main()
