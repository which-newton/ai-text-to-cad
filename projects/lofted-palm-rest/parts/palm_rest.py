"""Build a B-spline loft for a low, asymmetric desk palm rest in millimetres."""

from dataclasses import dataclass
from math import cos, pi, sin
from pathlib import Path
import sys

from build123d import Edge, Face, Plane, Wire, import_step, loft, section

ROOT = next(path for path in Path(__file__).resolve().parents if (path / "scripts" / "workspace.py").is_file())
sys.path.insert(0, str(ROOT / "scripts"))
from workspace import export_checked, export_dir, write_manifest

PROJECT = Path(__file__).resolve().parents[1].name
VERSION = 1
LENGTH_LIMIT = 104.0
WIDTH_LIMIT = 56.0
HEIGHT_LIMIT = 20.0
MIN_SOLE_AREA = 3500.0
ENVELOPE_TOLERANCE = 0.02
PROFILE_CHECK_X = (-32.0, -16.0, 0.0, 16.0, 32.0)


@dataclass(frozen=True)
class Station:
    x: float
    near_y: float
    far_y: float
    crown_y: float
    height: float


STATIONS = (
    Station(-52.0, -10.0, 11.0, 0.7, 5.2),
    Station(-32.0, -22.0, 24.0, 2.0, 15.3),
    Station(0.0, -25.0, 27.0, 3.8, 18.5),
    Station(32.0, -20.5, 23.0, 2.4, 14.0),
    Station(52.0, -8.5, 12.0, 2.0, 4.6),
)


def profile(station: Station) -> Face:
    """Close one curved arch with a straight desk datum."""
    half_width = (station.far_y - station.near_y) / 2
    bias = (station.far_y + station.near_y) / 2 - station.crown_y
    # The quadratic lateral map gives separate crown and footprint controls.
    if station.height <= 0 or half_width <= 2 * abs(bias):
        raise ValueError(f"Station X={station.x:g} needs a positive height and a monotone arch")

    parameters = [index * pi / 6 for index in range(7)]
    points = []
    tangents = []
    for angle in parameters:
        across = -cos(angle)
        y = station.crown_y + half_width * across + bias * across**2
        z = station.height * sin(angle)
        points.append((station.x, y, z))
        tangents.append((0, (half_width + 2 * bias * across) * sin(angle), station.height * cos(angle)))

    # Keep both endpoints exactly on the sole despite round-off in sin(pi).
    points[0] = (station.x, station.near_y, 0)
    points[-1] = (station.x, station.far_y, 0)
    crown = Edge.make_spline(points, tangents=tangents, parameters=parameters, scale=False)
    base = Edge.make_line(points[-1], points[0])
    return Face(Wire([crown, base]))


def make_rest(stations: tuple[Station, ...] = STATIONS):
    if len(stations) < 3 or any(a.x >= b.x for a, b in zip(stations, stations[1:])):
        raise ValueError("Give at least three stations in strictly increasing X order")
    return loft([profile(station) for station in stations])


def section_bounds(part, x: float):
    outline = section(part, Plane.YZ.offset(x))
    if len(outline.faces()) != 1:
        raise ValueError(f"Expected a single closed section at X={x:g} mm")
    return outline.bounding_box()


def validate_envelope(part):
    """Check the result against the desk envelope and measure its planar sole."""
    if not part.is_valid or len(part.solids()) != 1:
        raise ValueError("Palm rest must be one valid CAD solid")
    bounds = part.bounding_box()
    if (
        abs(bounds.min.Z) > ENVELOPE_TOLERANCE
        or bounds.size.X > LENGTH_LIMIT + ENVELOPE_TOLERANCE
        or bounds.size.Y > WIDTH_LIMIT + ENVELOPE_TOLERANCE
        or bounds.max.Z > HEIGHT_LIMIT + ENVELOPE_TOLERANCE
    ):
        raise ValueError("Palm rest exceeds the desk envelope or misses the Z=0 datum")

    sole = [face for face in part.faces() if all(abs(z) < 1e-4 for z in (
        face.bounding_box().min.Z, face.bounding_box().max.Z
    ))]
    if len(sole) != 1 or sole[0].area < MIN_SOLE_AREA:
        raise ValueError("Palm rest needs one continuous flat sole of at least 3500 mm²")
    return bounds, sole[0].area


def main():
    name = Path(__file__).stem
    part = make_rest()
    validate_envelope(part)
    out = export_dir(name, PROJECT, VERSION)
    checked = export_checked(part, out, name)
    step = import_step(out / f"{name}.step")
    bounds, sole_area = validate_envelope(step)
    summary = [
        f"STEP envelope {bounds.size.X:.2f} × {bounds.size.Y:.2f} × {bounds.size.Z:.2f} mm",
        f"STEP flat sole at Z=0, {sole_area:.1f} mm²",
        *checked,
    ]
    for x in PROFILE_CHECK_X:
        measured = section_bounds(step, x)
        summary.append(
            f"STEP section X={x:g}: near Y={measured.min.Y:.2f}, far Y={measured.max.Y:.2f}, "
            f"crown Z={measured.max.Z:.2f} mm"
        )
    summary.append("Physical status: untested.")
    write_manifest(out, name, PROJECT, VERSION, summary)
    print(f"{name} v{VERSION} -> {out.relative_to(ROOT)}")
    print("\n".join(summary))


if __name__ == "__main__":
    main()
