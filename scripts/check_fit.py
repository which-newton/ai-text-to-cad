"""Measure fit between two STEP files in their common assembly frame.

The fixed part stays at its exported position. Translate the moving part by
--translate to reach the proposed nominal position. An optional --probe is
an additional translation from nominal, in world axes. The probe measures one
position. Clearance is the smallest separation between any pair of solids and
is zero at contact or overlap. Overlap is the sum of cross-file solid-pair
intersections. Overlapping bodies within an input can count a region twice.

Exit codes: 0 requirements met, 1 requirement violated, 2 check incomplete.
These measurements describe the selected positions of nominal CAD geometry.
"""

import argparse
import json
import math
from pathlib import Path
import sys

from build123d import Location, import_step
from OCP.Message import Message, Message_PrinterOStream

from artifacts import input_digest
from fit import min_distance, overlap_volume, placed_solids


OVERLAP_TOLERANCE_MM3 = 0.001


def load_solid_step(path):
    if path.suffix.lower() not in (".step", ".stp") or not path.is_file():
        raise ValueError(f"expected an existing .step or .stp file: {path}")
    sha256 = input_digest(path)
    shape = import_step(path)
    if input_digest(path) != sha256:
        raise ValueError(f"STEP changed while being read: {path}")
    solids = placed_solids(shape)
    if not shape.is_valid or any(not math.isfinite(solid.volume) or solid.volume <= 0 for solid in solids):
        raise ValueError(f"STEP must contain valid solids with positive volume: {path}")
    return shape, {"file": path.name, "sha256": sha256, "solid_count": len(solids)}


def measure(moving, fixed, translation):
    placed = moving.moved(Location(tuple(translation)))
    volume = overlap_volume(placed, fixed)
    clearance = 0.0 if volume > 0 else min_distance(placed, fixed)
    if not (math.isfinite(volume) and math.isfinite(clearance)) or min(volume, clearance) < 0:
        raise ValueError("kernel returned an invalid fit measurement")
    return {"moving_translation_mm": translation, "overlap_mm3": volume, "clearance_mm": clearance}


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("moving", type=Path, help="geometry to measure at the nominated positions")
    parser.add_argument("fixed", type=Path, help="reference geometry, held in its exported position")
    parser.add_argument("--translate", type=float, nargs=3, metavar=("X", "Y", "Z"), default=(0.0, 0.0, 0.0),
                        help="nominal translation of moving from its exported position, in mm")
    parser.add_argument("--max-overlap", type=float, metavar="MM3", default=OVERLAP_TOLERANCE_MM3,
                        help="maximum nominal overlap in mm³ (default %(default)g)")
    parser.add_argument("--min-clearance", type=float, metavar="MM", help="minimum nominal separation in mm")
    parser.add_argument("--probe", type=float, nargs=3, metavar=("DX", "DY", "DZ"),
                        help="additional translation of moving from nominal toward the stop, in mm")
    parser.add_argument("--min-probe-overlap", type=float, metavar="MM3",
                        help=f"minimum overlap at the probe in mm³ (default {OVERLAP_TOLERANCE_MM3:g} with --probe)")
    parser.add_argument("--json", action="store_true", help="write the measurement as JSON to stdout")
    args = parser.parse_args()

    if not all(map(math.isfinite, args.translate)):
        parser.error("--translate requires finite coordinates")
    if not math.isfinite(args.max_overlap) or args.max_overlap < 0:
        parser.error("--max-overlap requires a finite non-negative volume")
    if args.min_clearance is not None and (not math.isfinite(args.min_clearance) or args.min_clearance < 0):
        parser.error("--min-clearance requires a finite non-negative distance")
    if args.min_probe_overlap is not None and args.probe is None:
        parser.error("--min-probe-overlap requires --probe")

    probe_translation = probe_minimum = None
    if args.probe is not None:
        if not all(map(math.isfinite, args.probe)) or not any(args.probe):
            parser.error("--probe requires a finite non-zero offset")
        probe_translation = tuple(origin + offset for origin, offset in zip(args.translate, args.probe, strict=True))
        if not all(map(math.isfinite, probe_translation)):
            parser.error("--translate plus --probe is outside the finite coordinate range")
        probe_minimum = OVERLAP_TOLERANCE_MM3 if args.min_probe_overlap is None else args.min_probe_overlap
        if not math.isfinite(probe_minimum) or probe_minimum <= 0:
            parser.error("--min-probe-overlap requires a finite positive volume")

    if args.json:
        # The default OCCT printer writes parser diagnostics to stdout.
        Message.DefaultMessenger_s().RemovePrinters(Message_PrinterOStream.get_type_descriptor_s())
    try:
        moving, moving_info = load_solid_step(args.moving)
        fixed, fixed_info = load_solid_step(args.fixed)
        nominal = measure(moving, fixed, args.translate)
        probe = None
        if probe_translation is not None:
            probe = measure(moving, fixed, probe_translation)
            probe["offset_from_nominal_mm"] = args.probe
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"Fit check incomplete: {exc}", file=sys.stderr)
        return 2

    violations = []
    if nominal["overlap_mm3"] > args.max_overlap:
        violations.append("nominal_overlap")
    if args.min_clearance is not None and nominal["clearance_mm"] < args.min_clearance:
        violations.append("nominal_clearance")
    if probe is not None and probe["overlap_mm3"] < probe_minimum:
        violations.append("probe_overlap")

    requirements = {"max_overlap_mm3": args.max_overlap, "min_clearance_mm": args.min_clearance,
                    "min_probe_overlap_mm3": probe_minimum}
    result = {"status": "failed" if violations else "passed", "inputs": {"moving": moving_info, "fixed": fixed_info},
              "nominal": nominal, "probe": probe, "requirements": requirements, "violations": violations}

    if args.json:
        print(json.dumps(result, indent=2, allow_nan=False))
    else:
        for role, info in result["inputs"].items():
            print(f"{role.capitalize()} {info['file']} ({info['solid_count']} solid(s)), SHA-256 {info['sha256']}")
        for label, measurement in (("Nominal", nominal), ("Probe", probe)):
            if measurement is not None:
                xyz = ", ".join(f"{coordinate:g}" for coordinate in measurement["moving_translation_mm"])
                print(f"{label} translation ({xyz}) mm, overlap {measurement['overlap_mm3']:.8g} mm³, "
                      f"clearance {measurement['clearance_mm']:.8g} mm")
        print(f"Maximum nominal overlap {args.max_overlap:g} mm³")
        if args.min_clearance is not None:
            print(f"Minimum nominal clearance {args.min_clearance:g} mm")
        if probe is not None:
            print(f"Minimum probe overlap {probe_minimum:g} mm³")
        if violations:
            print("Requirements violated: " + ", ".join(item.replace("_", " ") for item in violations))
        else:
            print("CAD fit requirements met")
    return 1 if violations else 0


if __name__ == "__main__":
    sys.exit(main())
