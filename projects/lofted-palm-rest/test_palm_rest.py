"""Check the exported loft against independent nominal section dimensions."""

from dataclasses import replace
from pathlib import Path
import sys

from build123d import GeomType, Plane, export_step, import_step, section
import pytest

sys.path.insert(0, str(Path(__file__).parent / "parts"))
from palm_rest import STATIONS, make_rest, section_bounds, validate_envelope


@pytest.fixture
def step_rest(tmp_path):
    path = tmp_path / "palm_rest.step"
    export_step(make_rest(), path)
    return import_step(path)


def test_exported_sections_keep_station_dimensions(step_rest):
    expected = (
        (-32, -22.0, 24.0, 15.3),
        (0, -25.0, 27.0, 18.5),
        (32, -20.5, 23.0, 14.0),
    )
    for x, near, far, crown in expected:
        bounds = section_bounds(step_rest, x)
        assert (bounds.min.Y, bounds.max.Y, bounds.max.Z) == pytest.approx(
            (near, far, crown), abs=0.05
        )
        assert bounds.min.Z == pytest.approx(0, abs=0.01)

    span, sole_area = validate_envelope(step_rest)
    assert span.size.X == pytest.approx(104, abs=0.02)
    assert sole_area >= 3500


def test_between_stations_remains_a_curved_closed_section(step_rest):
    outline = section(step_rest, Plane.YZ.offset(16))
    assert len(outline.faces()) == 1
    sole, arch = sorted(outline.edges(), key=lambda edge: edge.bounding_box().max.Z)
    sole_bounds = sole.bounding_box()
    assert (sole_bounds.min.Z, sole_bounds.max.Z) == pytest.approx((0, 0), abs=0.01)
    assert arch.geom_type == GeomType.BSPLINE
    bounds = outline.bounding_box()
    assert 16.5 < bounds.max.Z < 18.0


def test_an_excessive_crown_fails_the_envelope_check():
    stations = list(STATIONS)
    stations[2] = replace(stations[2], height=21.0)
    changed = make_rest(tuple(stations))
    assert changed.is_valid and len(changed.solids()) == 1
    assert section_bounds(changed, 0).max.Z == pytest.approx(21.0, abs=0.05)
    with pytest.raises(ValueError, match="exceeds the desk envelope"):
        validate_envelope(changed)
