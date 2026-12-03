"""Measure nominal seated fit using the exported insert and dummy panel STEP solids."""

import argparse
from dataclasses import dataclass
from pathlib import Path
import sys

from build123d import Plane, Pos, Rot, import_step, section

ROOT = next(path for path in Path(__file__).resolve().parents if (path / "scripts" / "workspace.py").is_file())
sys.path.insert(0, str(ROOT / "scripts"))
from fit import overlap_volume

DUMMY_PANEL = Path(__file__).parent / "exports" / "dummy_panel_v1" / "dummy_panel.step"
VOLUME_TOLERANCE_MM3 = 0.001


@dataclass(frozen=True)
class FitMeasurements:
    profile_max_x: float
    profile_max_y: float
    seated_overlap: float
    overtravel_overlap: float
    approaching_overlap: float

    @property
    def passed(self) -> bool:
        return (
            self.seated_overlap < VOLUME_TOLERANCE_MM3
            and self.overtravel_overlap > VOLUME_TOLERANCE_MM3
            and self.approaching_overlap > VOLUME_TOLERANCE_MM3
        )


def measure_fit(insert, panel_print) -> FitMeasurements:
    """Work from placed CAD solids and the documented datums."""
    for name, shape in (("insert", insert), ("panel", panel_print)):
        if not shape.is_valid or len(shape.solids()) != 1:
            raise ValueError(f"{name} must be one valid solid")

    panel = Pos(Z=5.4) * Rot(X=180) * panel_print
    profile = section(insert, Plane.XY.offset(4)).bounding_box()
    return FitMeasurements(
        profile_max_x=profile.max.X,
        profile_max_y=profile.max.Y,
        seated_overlap=overlap_volume(insert, panel),
        overtravel_overlap=overlap_volume(Pos(Z=0.25) * insert, panel),
        approaching_overlap=overlap_volume(Pos(Z=-1.5) * insert, panel),
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("insert", type=Path)
    parser.add_argument("--panel", type=Path, default=DUMMY_PANEL, help="dummy panel STEP in print orientation")
    args = parser.parse_args()
    try:
        result = measure_fit(import_step(args.insert), import_step(args.panel))
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"Fit check incomplete: {exc}", file=sys.stderr)
        return 2

    print(f"Z=4.0 mm profile reaches X={result.profile_max_x:.3f} mm, Y={result.profile_max_y:.3f} mm")
    print(f"Overlap at nominal seat: {result.seated_overlap:.3f} mm³ (requires <0.001 mm³)")
    print(f"Overlap 0.25 mm past the seat: {result.overtravel_overlap:.3f} mm³ (flange stop)")
    print(f"Rigid overlap 1.50 mm before the seat: {result.approaching_overlap:.3f} mm³ (approach)")
    print(f"{'PASS' if result.passed else 'FAIL'}: nominal CAD fit. Physical status: untested.")
    return 0 if result.passed else 1


if __name__ == "__main__":
    sys.exit(main())
