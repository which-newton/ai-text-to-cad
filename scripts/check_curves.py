"""Check the curves in one world-axis section of a STEP solid.

The checker samples B-rep curve derivatives at evenly spaced parameters in
each twice-differentiable span. The minimum is an observed section radius.
The CAD kernel may approximate a surface intersection as a spline.
Tangent direction changes above 0.1° are reported separately, including at
internal spline joins. Straight spans and inflections have no finite radius.
Use more samples and check additional sections for local features.

Exit codes: 0 measured, 1 sampled radius below --min-radius, 2 incomplete input
or section. The radius threshold checks curved spans; review corners separately.
"""

import argparse
from dataclasses import dataclass
import json
import math
from pathlib import Path
import sys

from build123d import Plane, import_step, section
from OCP.BRepAdaptor import BRepAdaptor_Curve
from OCP.BRepTools import BRepTools_WireExplorer
from OCP.GeomAbs import GeomAbs_C2
from OCP.gp import gp_Pnt, gp_Vec
from OCP.Message import Message, Message_PrinterOStream
from OCP.TColStd import TColStd_Array1OfReal
from OCP.TopAbs import TopAbs_FORWARD, TopAbs_REVERSED


AXES = {"x": (1, 0, 0), "y": (0, 1, 0), "z": (0, 0, 1)}
JOIN_TOLERANCE_MM = 1e-5
TURN_TOLERANCE_DEG = 0.1


@dataclass(frozen=True)
class Span:
    start: gp_Pnt
    end: gp_Pnt
    incoming: gp_Vec
    outgoing: gp_Vec
    minimum: float
    location: tuple[float, float, float] | None


def edge_spans(edge, orientation, samples):
    curve = BRepAdaptor_Curve(edge)
    count = curve.NbIntervals(GeomAbs_C2)
    bounds = TColStd_Array1OfReal(1, count + 1)
    curve.Intervals(bounds, GeomAbs_C2)
    spans = []
    for index in range(1, count + 1):
        low, high = bounds.Value(index), bounds.Value(index + 1)
        if not math.isfinite(low) or not math.isfinite(high) or high <= low:
            raise ValueError("section has an invalid curve interval")
        # Trim to each C² interval so endpoint derivatives come from that side.
        local = curve.Trim(low, high, 1e-12)
        minimum, location = math.inf, None
        point, first, second = gp_Pnt(), gp_Vec(), gp_Vec()
        incoming, outgoing = gp_Vec(), gp_Vec()
        for index_sample in range(samples):
            parameter = low + (high - low) * (index_sample / (samples - 1))
            local.D2(parameter, point, first, second)
            speed = first.Magnitude()
            if not math.isfinite(speed) or speed == 0:
                raise ValueError("section has an undefined tangent at a sample")
            tangent = first.Divided(speed)
            if index_sample == 0:
                incoming = tangent
            if index_sample == samples - 1:
                outgoing = tangent
            curvature = tangent.Crossed(second.Divided(speed)).Magnitude() / speed
            if not math.isfinite(curvature):
                raise ValueError("section has undefined curvature at a sample")
            if curvature > 0 and (radius := 1 / curvature) < minimum:
                minimum, location = radius, point.Coord()
        spans.append(Span(local.Value(low), local.Value(high), incoming, outgoing, minimum, location))

    if orientation == TopAbs_FORWARD:
        return spans
    if orientation == TopAbs_REVERSED:
        return [Span(span.end, span.start, span.outgoing.Reversed(), span.incoming.Reversed(),
                     span.minimum, span.location) for span in reversed(spans)]
    raise ValueError("section has an unoriented edge")


def measure_section(shape, axis, at, samples, minimum_required):
    direction = AXES[axis]
    profile = section(shape, Plane(origin=tuple(at * component for component in direction), z_dir=direction))
    wires = profile.wires()
    if not wires or not profile.faces():
        raise ValueError("the plane does not produce a closed section with area")

    minimum, location = math.inf, None
    tangent_breaks = []
    total_edges = total_spans = 0
    for wire in wires:
        explorer = BRepTools_WireExplorer(wire.wrapped)
        spans = []
        edge_count = 0
        while explorer.More():
            spans.extend(edge_spans(explorer.Current(), explorer.Orientation(), samples))
            explorer.Next()
            edge_count += 1
        if not spans or edge_count != len(wire.edges()):
            raise ValueError("could not follow every edge on the section boundary")
        total_edges += edge_count
        total_spans += len(spans)

        for before, after in zip(spans, spans[1:] + spans[:1], strict=True):
            if before.end.Distance(after.start) > JOIN_TOLERANCE_MM:
                raise ValueError("section boundary is open or has a gap")
            turn = math.degrees(before.outgoing.Angle(after.incoming))
            if turn > TURN_TOLERANCE_DEG:
                tangent_breaks.append({"point_xyz_mm": before.end.Coord(), "turn_deg": turn})
            if before.minimum < minimum:
                minimum, location = before.minimum, before.location

    threshold_met = None
    if minimum_required is not None:
        threshold_met = minimum >= minimum_required or math.isclose(minimum, minimum_required, rel_tol=1e-9)
    return {
        "axis": axis,
        "coordinate_mm": at,
        "loop_count": len(wires),
        "edge_count": total_edges,
        "samples_per_span": samples,
        "sample_count": total_spans * samples,
        "minimum_sampled_radius_mm": None if location is None else minimum,
        "radius_location_xyz_mm": location,
        "tangent_break_threshold_deg": TURN_TOLERANCE_DEG,
        "tangent_breaks": tangent_breaks,
        "required_sampled_radius_mm": minimum_required,
        "sampled_radius_threshold_met": threshold_met,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("step", type=Path, help="STEP solid (.step or .stp)")
    parser.add_argument("--axis", choices=AXES, required=True, help="world axis normal to the section")
    parser.add_argument("--at", type=float, required=True, help="world coordinate along that axis, in mm")
    parser.add_argument("--samples", type=int, default=65, help="samples per smooth parameter span (default 65)")
    parser.add_argument("--min-radius", type=float, help="minimum allowed sampled radius in mm")
    parser.add_argument("--json", action="store_true", help="write the measurement as JSON to stdout")
    args = parser.parse_args()
    if not math.isfinite(args.at):
        parser.error("--at needs a finite coordinate")
    if args.samples < 3:
        parser.error("--samples must be at least 3")
    if args.min_radius is not None and (not math.isfinite(args.min_radius) or args.min_radius <= 0):
        parser.error("--min-radius needs a finite positive value")

    if args.json:
        # OCCT's default printer writes import diagnostics to stdout.
        Message.DefaultMessenger_s().RemovePrinters(Message_PrinterOStream.get_type_descriptor_s())
    try:
        if not args.step.is_file() or args.step.suffix.lower() not in (".step", ".stp"):
            raise ValueError("expected an existing .step or .stp file")
        shape = import_step(args.step)
        if not shape.solids() or not shape.is_valid:
            raise ValueError("STEP must contain valid solid geometry")
        result = measure_section(shape, args.axis, args.at, args.samples, args.min_radius)
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"Section check incomplete: {exc}", file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(result, indent=2, allow_nan=False))
    else:
        print(f"{args.step.name}, {args.axis.upper()} = {args.at:g} mm: {result['loop_count']} closed loop(s), "
              f"{result['sample_count']} curve sample(s)")
        radius = result["minimum_sampled_radius_mm"]
        if radius is None:
            print("No finite radius at the samples")
        else:
            xyz = ", ".join(f"{value:.4f}" for value in result["radius_location_xyz_mm"])
            print(f"Minimum sampled radius: {radius:.4f} mm at ({xyz}) mm")
        print(f"Tangent breaks over {TURN_TOLERANCE_DEG:g}°: {len(result['tangent_breaks'])}")
        for join in result["tangent_breaks"]:
            xyz = ", ".join(f"{value:.4f}" for value in join["point_xyz_mm"])
            print(f"  {join['turn_deg']:.3f}° at ({xyz}) mm")
        if args.min_radius is not None:
            outcome = "met" if result["sampled_radius_threshold_met"] else "below threshold"
            print(f"Sampled radius threshold {args.min_radius:g} mm: {outcome}")
    return 1 if result["sampled_radius_threshold_met"] is False else 0


if __name__ == "__main__":
    sys.exit(main())
