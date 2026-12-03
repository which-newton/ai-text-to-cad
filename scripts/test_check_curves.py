"""Measure known profiles through the public STEP section command."""

import json
from pathlib import Path
import subprocess
import sys

import pytest
from build123d import Box, Cylinder, Edge, Ellipse, Face, Pos, RectangleRounded, Wire, export_step, extrude


SCRIPT = Path(__file__).with_name("check_curves.py")


@pytest.fixture(scope="module")
def models(tmp_path_factory):
    directory = tmp_path_factory.mktemp("step-profiles")
    crown = Edge.make_bezier((0, 0, 0), (2, 4, 0), (4, 0, 0))
    sole = Edge.make_line((4, 0, 0), (0, 0, 0))
    parts = {
        "circle": Pos(15, 7, -4) * Cylinder(3, 10, rotation=(0, 90, 0)),
        "box": Box(10, 10, 10),
        "ellipse": extrude(Ellipse(10, 4), amount=6),
        "rounded": extrude(RectangleRounded(12, 10, 2), amount=6),
        "crown": extrude(Face(Wire([crown, sole])), amount=6, dir=(0, 0, 1)),
        "holed": Box(12, 12, 6) - Cylinder(2, 10),
    }
    paths = {}
    for name, part in parts.items():
        paths[name] = directory / f"{name}.step"
        assert export_step(part, paths[name])
    return paths


def run(path, *args):
    return subprocess.run([sys.executable, str(SCRIPT), str(path), *args, "--json"],
                          capture_output=True, text=True, timeout=30, check=False)


def report(path, *args, status=0):
    result = run(path, *args)
    assert result.returncode == status, result.stdout + result.stderr
    return json.loads(result.stdout)


def test_world_x_section_of_shifted_cylinder(models):
    measured = report(models["circle"], "--axis", "x", "--at", "15")
    assert measured["minimum_sampled_radius_mm"] == pytest.approx(3, abs=1e-6)
    assert measured["radius_location_xyz_mm"][0] == pytest.approx(15, abs=1e-6)
    assert measured["tangent_breaks"] == []


def test_flat_edges_report_no_finite_radius_and_four_quarter_turns(models):
    measured = report(models["box"], "--axis", "y", "--at", "0")
    assert measured["minimum_sampled_radius_mm"] is None
    assert [join["turn_deg"] for join in measured["tangent_breaks"]] == pytest.approx([90] * 4)
    assert all(abs(join["point_xyz_mm"][1]) < 1e-6 for join in measured["tangent_breaks"])


def test_line_arc_tangencies_remain_smooth_in_a_closed_section(models):
    measured = report(models["rounded"], "--axis", "z", "--at", "2")
    assert measured["minimum_sampled_radius_mm"] == pytest.approx(2, abs=1e-6)
    assert measured["tangent_breaks"] == []


def test_inner_boundary_is_also_measured(models):
    measured = report(models["holed"], "--axis", "z", "--at", "0")
    assert measured["minimum_sampled_radius_mm"] == pytest.approx(2, abs=1e-6)
    assert measured["loop_count"] == 2
    assert len(measured["tangent_breaks"]) == 4


def test_elliptic_section_can_flag_radius_threshold(models):
    # At a major-axis tip, the 10 by 4 mm semiaxes give radius 4²/10.
    measured = report(models["ellipse"], "--axis", "z", "--at", "2", "--samples", "65",
                      "--min-radius", "2", status=1)
    # OCCT can approximate the section of a swept surface as a B-spline.
    assert measured["minimum_sampled_radius_mm"] == pytest.approx(1.6, abs=0.0002)
    assert measured["tangent_breaks"] == []


def test_spline_apex_radius_and_reversed_edge_turns(models):
    # The quadratic Bézier defines y = 2x - x²/2. At its apex y'=0, y''=-1.
    measured = report(models["crown"], "--axis", "z", "--at", "2", "--samples", "65")
    assert measured["minimum_sampled_radius_mm"] == pytest.approx(1, abs=0.00002)
    assert [join["turn_deg"] for join in measured["tangent_breaks"]] == pytest.approx([116.565051] * 2, abs=0.001)


@pytest.mark.parametrize("args", [
    ("--axis", "x", "--at", "200"),
    ("--axis", "q", "--at", "15"),
    ("--axis", "x", "--at", "NaN"),
    ("--axis", "x", "--at", "15", "--samples", "1"),
    ("--axis", "x", "--at", "15", "--min-radius", "-2"),
])
def test_incomplete_section_or_invalid_arguments_exit_two(models, args):
    result = run(models["circle"], *args)
    assert result.returncode == 2, result.stdout + result.stderr
    assert not result.stdout
    assert result.stderr


def test_corrupt_step_does_not_write_a_json_report(tmp_path):
    path = tmp_path / "corrupt.step"
    path.write_text("invalid STEP data")
    result = run(path, "--axis", "z", "--at", "2")
    assert result.returncode == 2
    assert not result.stdout
    assert "incomplete" in result.stderr.lower()
