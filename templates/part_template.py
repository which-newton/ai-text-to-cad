"""Starter solid with checked STL and STEP exports.

Copy to projects/<project>/parts/<name>.py. Complete the design brief and add
checks for the intended use before changing the sample geometry. Dimensions
are in mm, with Z along the print direction and the part resting at Z = 0.

Run from the checkout with:
    uv run --locked python projects/<project>/parts/<name>.py
"""

from pathlib import Path
import sys

from build123d import Align, Axis, Box, BuildPart, Plane, chamfer, fillet

REPO = next(
    parent for parent in Path(__file__).resolve().parents
    if (parent / "scripts" / "workspace.py").is_file()
)
sys.path.insert(0, str(REPO / "scripts"))
from workspace import export_checked, export_dir, write_manifest

PROJECT = Path(__file__).resolve().parents[1].name
VERSION = 1

# Parameters (mm)
LENGTH = 40
WIDTH = 30
HEIGHT = 15
CORNER_RADIUS = 3
FOOT_CHAMFER = 0.3

# Geometry
with BuildPart() as builder:
    Box(LENGTH, WIDTH, HEIGHT, align=(Align.CENTER, Align.CENTER, Align.MIN))
    fillet(builder.edges().filter_by(Axis.Z), CORNER_RADIUS)
    bottom_edges = builder.edges().filter_by(Plane.XY).group_by(Axis.Z)[0]
    chamfer(bottom_edges, FOOT_CHAMFER)

part = builder.part
bounds = part.bounding_box()

# Measure additional features from the constructed part. For mating geometry,
# test the intended fit and the incorrect installation the design should block.
assert part.is_valid and len(part.solids()) == 1 and part.volume > 0
assert abs(bounds.min.Z) < 1e-6
for actual, expected in zip(bounds.size, (LENGTH, WIDTH, HEIGHT), strict=True):
    assert abs(actual - expected) < 1e-6

# Export
if __name__ == "__main__":
    name = Path(__file__).stem
    out = export_dir(name, PROJECT, VERSION)
    checked = export_checked(part, out, name)
    size = bounds.size
    summary = [
        f"Envelope {size.X:.1f} × {size.Y:.1f} × {size.Z:.1f} mm",
        *checked,
        "CAD and export checks complete. Visual, slice and physical reviews pending.",
    ]
    write_manifest(out, name, PROJECT, VERSION, summary)
    print(f"{name} v{VERSION} -> {out.relative_to(REPO)}")
