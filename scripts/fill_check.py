"""Find over-packed solid regions and off-centre plates in a sliced file, from its toolpaths.

    .venv/bin/python scripts/fill_check.py plate.gcode.3mf [more ...] [--json out.json] [--png map.png]

Read Bambu Studio annotated G-code for a single plate. This analysis requires
space-delimited absolute XY coordinates in millimetres, relative extrusion
(M83), continuous layer heights from the bed and recognised model extrusion.
Disable arc fitting before slicing.
The grid assumes a 256 mm square P2S plate and 1.75 mm filament. It measures
model and support extrusion and omits skirt, brim, purge and prime towers.

What it measures, per file:

  trapped surplus   For every 2 mm cell of the bed and every layer, the plastic commanded into the 6 mm window round
                    the cell against the window's volume. A cell is deep-packed when that ratio is at least PACKED
                    and so are its eight neighbours, i.e. it is 5 mm or more from any gap, edge or sparse infill.
                    While a cell stays deep-packed from layer to layer, the commanded surplus (ratio - 1) x layer
                    height adds up; it resets when the cell is no longer deep-packed. The largest total is the
                    trapped surplus in mm. FAIL at FAIL_MM, REVIEW at REVIEW_MM.
  placement         The toolpaths' bounding box on the bed. NOT CENTRED when the plate could move OFF_CENTRE_MM or
                    more toward the middle on either axis.

It reads commands, not plastic: a clean result does not show that the flow ratio is right for the filament.
"""
import argparse
import json
import math
import sys
from pathlib import Path

import numpy as np

from artifacts import protect_inputs
from support_check import MODEL_FEATURES, bambu_toolpaths, read_gcode

CELL = 2.0            # mm
BED = 256.0           # mm, P2S
PACKED = 0.95         # commanded volume / window volume
REVIEW_MM = 0.15     # starting thresholds, mm of commanded surplus
FAIL_MM = 0.50
OFF_CENTRE_MM = 5.0
FIL_AREA = math.pi * (1.75 / 2) ** 2


def box3(a):
    """Sum over the 3 x 3 neighbourhood (edges padded with zeros)."""
    p = np.pad(a, 1)
    return sum(p[i:i + a.shape[0], j:j + a.shape[1]] for i in range(3) for j in range(3))


def layers(gcode):
    """Yield the layer heights and gridded model and support deposition."""
    n = int(BED / CELL)
    for layer in bambu_toolpaths(gcode, allow_arcs=False):
        grid = np.zeros((n, n))
        model_bounds = None
        for feature, _, ((x, y), (nx, ny)), extrusion in layer.extrusions:
            if min(x, y, nx, ny) < 0 or max(x, y, nx, ny) > BED:
                raise ValueError(f"extrusion outside the {BED:g} mm square analysis plate at Z={layer.z:g} mm")
            if feature in MODEL_FEATURES:
                lo_x, lo_y, hi_x, hi_y = model_bounds or (BED, BED, 0, 0)
                model_bounds = (min(lo_x, x, nx), min(lo_y, y, ny), max(hi_x, x, nx), max(hi_y, y, ny))
            distance = math.hypot(nx - x, ny - y)
            samples = max(1, int(distance / (CELL / 2)))
            t = (np.arange(samples) + 0.5) / samples
            # Share each sample across the four nearest cells. Rounding to one
            # cell can make evenly spaced lines look spuriously over-packed.
            fx, fy = (x + (nx - x) * t) / CELL - 0.5, (y + (ny - y) * t) / CELL - 0.5
            ix, iy = np.floor(fx).astype(int), np.floor(fy).astype(int)
            wx, wy, volume = fx - ix, fy - iy, extrusion * FIL_AREA / samples
            for jx, ax in ((ix, 1 - wx), (ix + 1, wx)):
                for jy, ay in ((iy, 1 - wy), (iy + 1, wy)):
                    np.add.at(grid, (np.clip(jy, 0, n - 1), np.clip(jx, 0, n - 1)), volume * ax * ay)
        yield layer.z, layer.height, grid, model_bounds, layer.starts_object

def check(path):
    n = int(BED / CELL)
    trapped, worst = np.zeros((n, n)), np.zeros((n, n))
    run_start, span_from, span_to = np.zeros((n, n)), np.zeros((n, n)), np.zeros((n, n))
    lo, hi = [BED, BED], [0.0, 0.0]
    packed_layers, count, deep_cells_max = 0, 0, 0
    for z, lh, grid, model_bounds, starts_object in layers(read_gcode(path)):
        count += 1
        if starts_object:
            trapped.fill(0)
        if model_bounds is not None:
            lo_x, lo_y, hi_x, hi_y = model_bounds
            lo = [min(lo[0], lo_x), min(lo[1], lo_y)]
            hi = [max(hi[0], hi_x), max(hi[1], hi_y)]
        ratio = box3(grid) / (9 * CELL * CELL * lh)
        packed = ratio >= PACKED
        deep = box3(packed.astype(float)) >= 9
        if deep.any():
            packed_layers += 1
            deep_cells_max = max(deep_cells_max, int(deep.sum()))
        run_start = np.where(deep & (trapped == 0), z - lh, run_start)
        trapped = np.where(deep, trapped + np.maximum(ratio - 1, 0) * lh, 0.0)
        better = trapped > worst
        worst = np.where(better, trapped, worst)
        span_from, span_to = np.where(better, run_start, span_from), np.where(better, z, span_to)
    iy, ix = np.unravel_index(np.argmax(worst), worst.shape)
    worst_span = dict(x=round((ix + 0.5) * CELL, 1), y=round((iy + 0.5) * CELL, 1),
                      z_from=round(float(span_from[iy, ix]), 2), z_to=round(float(span_to[iy, ix]), 2))
    surplus = float(worst.max())
    gaps = dict(left=round(float(lo[0]), 1), right=round(float(BED - hi[0]), 1), front=round(float(lo[1]), 1),
                back=round(float(BED - hi[1]), 1))
    shift = (round((gaps["right"] - gaps["left"]) / 2, 1), round((gaps["back"] - gaps["front"]) / 2, 1))
    fill = "FAIL" if surplus >= FAIL_MM else "REVIEW" if surplus >= REVIEW_MM else "pass"
    centred = bool(max(abs(shift[0]), abs(shift[1])) < OFF_CENTRE_MM)
    return dict(file=Path(path).name, layers=count, trapped_surplus_mm=round(surplus, 3), fill=fill,
                worst=worst_span if surplus >= REVIEW_MM else None, layers_with_deep_packed_cells=packed_layers,
                deep_packed_area_cm2=round(deep_cells_max * CELL * CELL / 100, 1),
                bed_gaps_mm=gaps, could_move_to_centre_mm=shift, centred=centred,
                ok=bool(fill != "FAIL" and centred), _map=worst)


def draw(results, png):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    cols = min(4, len(results))
    rows = -(-len(results) // cols)
    fig, axes = plt.subplots(rows, cols, figsize=(cols * 3.4, rows * 3.7), squeeze=False)
    for ax in axes.ravel():
        ax.axis("off")
    for ax, r in zip(axes.ravel(), results):
        ax.axis("on")
        im = ax.imshow(r["_map"], origin="lower", extent=(0, BED, 0, BED), cmap="inferno", vmin=0, vmax=max(FAIL_MM * 2, 0.2))
        ax.set_xticks([]); ax.set_yticks([])
        ax.set_title(f"{r['file'][:34]}\ntrapped surplus {r['trapped_surplus_mm']:.2f} mm: {r['fill']}"
                     + ("" if r["centred"] else "  NOT CENTRED"), fontsize=6.5)
    fig.colorbar(im, ax=axes, shrink=0.6, label="trapped surplus, mm")
    fig.suptitle("Plastic commanded into deep solid regions beyond what they hold (bed from above, front at the bottom)", fontsize=8)
    fig.savefig(png, dpi=130, bbox_inches="tight")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("files", nargs="+", type=Path, help="annotated .gcode or Bambu single-plate .gcode.3mf files")
    ap.add_argument("--json", type=Path, help="write the report to a separate JSON file")
    ap.add_argument("--png", type=Path, help="write a heat map to a separate PNG file")
    a = ap.parse_args()
    try:
        for output in (a.json, a.png):
            if output is not None:
                protect_inputs(output, a.files)
        results = [check(path) for path in a.files]
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"incomplete toolpath analysis: {exc}", file=sys.stderr)
        return 2
    for r in results:
        g, s = r["bed_gaps_mm"], r["could_move_to_centre_mm"]
        print(f"{r['file']}: trapped surplus {r['trapped_surplus_mm']:.3f} mm {r['fill']}"
              + (f" at x{r['worst']['x']} y{r['worst']['y']} z{r['worst']['z_from']}-{r['worst']['z_to']}" if r["worst"] else "")
              + f"; bed gaps L{g['left']:.0f} R{g['right']:.0f} F{g['front']:.0f} B{g['back']:.0f}"
              + ("" if r["centred"] else f" NOT CENTRED (could move x{s[0]:+.0f} y{s[1]:+.0f})"))
    if a.png:
        draw(results, a.png)
    if a.json:
        Path(a.json).write_text(json.dumps([{k: v for k, v in r.items() if k != "_map"} for r in results], indent=1) + "\n")
    return 0 if all(r["ok"] for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
