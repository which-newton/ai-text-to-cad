"""Build either revision of the synthetic snap-in panel insert in print orientation."""

import argparse
from pathlib import Path
import sys

from build123d import Align, Box, Plane, Polygon, Pos, Rot, extrude, mirror

from panel_interface import (
    FLANGE_LENGTH,
    FLANGE_THICKNESS,
    FLANGE_WIDTH,
    KEY_TIP_X,
    KEY_WIDTH,
    OPENING_SIZE,
    PANEL_BACK_Z,
    SIDE_CLEARANCE,
)

ROOT = next(path for path in Path(__file__).resolve().parents if (path / "scripts" / "workspace.py").is_file())
sys.path.insert(0, str(ROOT / "scripts"))
from workspace import export_checked, export_dir, write_manifest

PROJECT = Path(__file__).resolve().parents[1].name
REVISION_VERSIONS = {"bad": 1, "corrected": 2}
KEY_ANGLES = {"bad": 90, "corrected": 0}

GUIDE_SIZE = OPENING_SIZE - 2 * SIDE_CLEARANCE
GUIDE_HEIGHT = 4.0
ROOT_EMBED = 0.1
ARM_CENTRE_Y = -5.0
ARM_WIDTH = 3.6
RELIEF_WIDTH = 4.2
RELIEF_INNER_X = 7.5
ARM_INNER_X = 8.4
ARM_OUTER_X = 9.6
TOOTH_TIP_X = 10.5
ARM_END_Z = 8.8


def make_insert(revision: str):
    """Return one insert with its show face at Z=0 and snaps pointing up."""
    flange = Box(FLANGE_LENGTH, FLANGE_WIDTH, FLANGE_THICKNESS, align=(Align.CENTER, Align.CENTER, Align.MIN))
    root_z = FLANGE_THICKNESS - ROOT_EMBED
    guide = Pos(Z=root_z) * Box(
        GUIDE_SIZE, GUIDE_SIZE, GUIDE_HEIGHT + ROOT_EMBED, align=(Align.CENTER, Align.CENTER, Align.MIN)
    )

    relief = Pos(RELIEF_INNER_X, ARM_CENTRE_Y, root_z) * Box(
        GUIDE_SIZE / 2 - RELIEF_INNER_X + 1,
        RELIEF_WIDTH,
        GUIDE_HEIGHT + ROOT_EMBED + 1,
        align=(Align.MIN, Align.CENTER, Align.MIN),
    )
    guide = guide.cut(relief).cut(mirror(relief, about=Plane.YZ))

    # The stem grows from the flange. The sloping tooth stays below a 45° overhang.
    arm_profile = Polygon(
        (ARM_INNER_X, root_z),
        (ARM_OUTER_X, root_z),
        (ARM_OUTER_X, PANEL_BACK_Z + 0.05),
        (TOOTH_TIP_X, PANEL_BACK_Z + 1.05),
        (ARM_OUTER_X, PANEL_BACK_Z + 2.55),
        (ARM_OUTER_X, ARM_END_Z),
        (ARM_INNER_X, ARM_END_Z),
        align=None,
    )
    arm_near_y = ARM_CENTRE_Y + ARM_WIDTH / 2
    arm = extrude(Plane.XZ.offset(-arm_near_y) * arm_profile, ARM_WIDTH)

    key_start_x = GUIDE_SIZE / 2 - 0.5
    key = Pos(key_start_x, 0, root_z) * Box(
        KEY_TIP_X - key_start_x,
        KEY_WIDTH,
        PANEL_BACK_Z + 0.2 - root_z,
        align=(Align.MIN, Align.CENTER, Align.MIN),
    )
    key = Rot(Z=KEY_ANGLES[revision]) * key
    return flange.fuse(guide, arm, mirror(arm, about=Plane.YZ), key)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--revision", choices=REVISION_VERSIONS, required=True)
    args = parser.parse_args()
    version = REVISION_VERSIONS[args.revision]
    name = Path(__file__).stem
    part = make_insert(args.revision)
    if not part.is_valid or len(part.solids()) != 1:
        raise ValueError("insert must be one valid solid")
    out = export_dir(name, PROJECT, version)
    checked = export_checked(part, out, name)
    size = part.bounding_box().size
    summary = [
        f"Envelope {size.X:.1f} × {size.Y:.1f} × {size.Z:.1f} mm",
        f"Revision {args.revision}. Key rotation {KEY_ANGLES[args.revision]}° from +X about Z.",
        *checked,
        "Use the separate fit check and review sheet. Physical status: untested.",
    ]
    write_manifest(out, name, PROJECT, version, summary)
    print(f"{name} v{version} -> {out.relative_to(ROOT)}")
    print("\n".join(summary))


if __name__ == "__main__":
    main()
