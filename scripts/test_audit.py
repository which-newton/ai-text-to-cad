"""Run synthetic pass and fail cases for the preview printability audit.

    uv run scripts/test_audit.py

Test detached islands, overhang reach, and a shared frame across sections.
"""

import sys
from pathlib import Path

import numpy as np
import trimesh

sys.path.insert(0, str(Path(__file__).resolve().parent))
from preview import printability_audit  # noqa: E402


def ring_step(bore_step: float) -> trimesh.Trimesh:
    """A tube whose bore steps inward and leaves a ledge above the empty bore."""
    lower = trimesh.creation.annulus(r_min=10.0, r_max=14.0, height=8.0)
    lower.apply_translation([0, 0, 4.0])
    upper = trimesh.creation.annulus(r_min=10.0 - bore_step, r_max=11.0, height=8.0)
    upper.apply_translation([0, 0, 12.0])
    return trimesh.util.concatenate([lower, upper])


CASES = []


def case(name, mesh, must_flag):
    CASES.append((name, mesh, must_flag))


# --- must be flagged ---------------------------------------------------------
panel = trimesh.creation.box(extents=[50, 24, 2]);  panel.apply_translation([0, 0, 11])
pillars = [trimesh.creation.box(extents=[2, 2, 10]).apply_translation([x, 0, 5])
           for x in (-20, 20)]
case("panel on pillars",
     trimesh.util.concatenate([panel] + pillars), True)

plate = trimesh.creation.box(extents=[40, 40, 2]);  plate.apply_translation([0, 0, 1])
disc = trimesh.creation.cylinder(radius=8, height=2); disc.apply_translation([0, 0, 15])
case("disc detached in mid-air", trimesh.util.concatenate([plate, disc]), True)

case("rim step, 2.2 mm bore jump", ring_step(2.2), True)
case("rim step, 1.0 mm bore jump", ring_step(1.0), True)

# --- must NOT be flagged -----------------------------------------------------
case("plain cylinder", trimesh.creation.cylinder(radius=20, height=40)
     .apply_translation([0, 0, 20]), False)

cone = trimesh.creation.cone(radius=20, height=40)
case("cone, apex up", cone, False)

# a tube whose bore does NOT step: outside steps in, bore continues straight.
lo = trimesh.creation.annulus(r_min=30.0, r_max=35.0, height=20.0)
lo.apply_translation([0, 0, 10.0])
hi = trimesh.creation.annulus(r_min=30.0, r_max=33.5, height=20.0)
hi.apply_translation([0, 0, 30.0])
case("outer steps in, bore continuous",
     trimesh.util.concatenate([lo, hi]), False)


def main() -> int:
    failures = 0
    for name, mesh, must_flag in CASES:
        issues = printability_audit(mesh)
        incomplete = any('incomplete' in issue.lower() for issue in issues)
        flagged = bool(issues)
        ok = flagged == must_flag and not incomplete
        failures += not ok
        print(f"  [{'OK  ' if ok else 'FAIL'}] {name:44} "
              f"{'flagged' if flagged else 'clean':8} (want {'flagged' if must_flag else 'clean'})")
        for i in issues:
            print(f"           {i[:110]}")
    print(f"\n{len(CASES) - failures}/{len(CASES)} passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
