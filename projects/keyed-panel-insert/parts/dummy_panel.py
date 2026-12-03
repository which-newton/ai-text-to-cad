"""A synthetic square opening and rectangular flange seat for the keyed insert."""

from pathlib import Path
import sys

from build123d import Align, Box, Pos

from panel_interface import (
    FLANGE_LENGTH,
    FLANGE_THICKNESS,
    FLANGE_WIDTH,
    KEY_TIP_X,
    KEY_WIDTH,
    OPENING_SIZE,
    PANEL_BACK_Z,
    PANEL_THICKNESS,
    SIDE_CLEARANCE,
)

ROOT = next(path for path in Path(__file__).resolve().parents if (path / "scripts" / "workspace.py").is_file())
sys.path.insert(0, str(ROOT / "scripts"))
from workspace import export_checked, export_dir, write_manifest

PROJECT = Path(__file__).resolve().parents[1].name
PANEL_LENGTH = 42.0
PANEL_WIDTH = 34.0


def make_panel():
    """Return the panel in print orientation with its rear face on Z=0."""
    panel = Box(PANEL_LENGTH, PANEL_WIDTH, PANEL_BACK_Z, align=(Align.CENTER, Align.CENTER, Align.MIN))
    pocket = Pos(Z=PANEL_THICKNESS) * Box(
        FLANGE_LENGTH + 2 * SIDE_CLEARANCE,
        FLANGE_WIDTH + 2 * SIDE_CLEARANCE,
        FLANGE_THICKNESS + 1,
        align=(Align.CENTER, Align.CENTER, Align.MIN),
    )
    opening = Box(OPENING_SIZE, OPENING_SIZE, PANEL_BACK_Z + 2)
    opening = Pos(Z=PANEL_BACK_Z / 2) * opening
    key_slot_start = OPENING_SIZE / 2 - 0.2
    key_slot = Pos(key_slot_start, 0, -1) * Box(
        KEY_TIP_X + SIDE_CLEARANCE - key_slot_start,
        KEY_WIDTH + 2 * SIDE_CLEARANCE,
        PANEL_BACK_Z + 2,
        align=(Align.MIN, Align.CENTER, Align.MIN),
    )
    return panel.cut(pocket).cut(opening).cut(key_slot)


def main():
    version = 1
    name = Path(__file__).stem
    panel = make_panel()
    if not panel.is_valid or len(panel.solids()) != 1:
        raise ValueError("dummy panel must be one valid solid")
    out = export_dir(name, PROJECT, version)
    checked = export_checked(panel, out, name)
    size = panel.bounding_box().size
    summary = [
        f"Envelope {size.X:.1f} × {size.Y:.1f} × {size.Z:.1f} mm",
        "Print frame: back face at Z=0, rectangular flange recess opens up",
        *checked,
        "Synthetic mating fixture. Physical status: untested.",
    ]
    write_manifest(out, name, PROJECT, version, summary)
    print(f"{name} v{version} -> {out.relative_to(ROOT)}")
    print("\n".join(summary))


if __name__ == "__main__":
    main()
