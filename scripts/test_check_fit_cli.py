"""Exercise fit, clearance, and a stop probe on exported STEP geometry."""

import hashlib
import json
from pathlib import Path
import subprocess
import sys

import pytest
from build123d import Box, Compound, Face, Pos, export_step


SCRIPT = Path(__file__).with_name("check_fit.py")


@pytest.fixture(scope="module")
def models(tmp_path_factory):
    directory = tmp_path_factory.mktemp("fit-step")
    shapes = {
        "fixed": Box(10, 10, 10),
        "moving": Pos(X=13) * Box(10, 10, 10),
        "assembly": Compound(children=[Pos(X=13) * Box(10, 10, 10), Pos(Y=30) * Box(4, 4, 4)]),
        "surface": Face.make_rect(10, 10),
    }
    paths = {name: directory / f"{name}.step" for name in shapes}
    for name, shape in shapes.items():
        assert export_step(shape, paths[name])
    paths["corrupt"] = directory / "corrupt.step"
    paths["corrupt"].write_text("invalid STEP data")
    return paths


def run(moving, fixed, *args):
    return subprocess.run([sys.executable, str(SCRIPT), str(moving), str(fixed), *args, "--json"],
                          capture_output=True, text=True, timeout=30, check=False)


def report(models, *args, status=0, moving="moving"):
    result = run(models[moving], models["fixed"], *args)
    assert result.returncode == status, result.stdout + result.stderr
    return json.loads(result.stdout)


def test_nominal_contact_is_distinct_from_interference(models):
    measured = report(models, "--translate", "-3", "0", "0")

    assert measured["nominal"]["overlap_mm3"] == pytest.approx(0)
    assert measured["nominal"]["clearance_mm"] == pytest.approx(0)
    assert measured["probe"] is None


@pytest.mark.parametrize(("required", "status"), [("0.15", 0), ("0.25", 1)])
def test_zero_overlap_can_still_miss_the_clearance_requirement(models, required, status):
    measured = report(models, "--translate", "-2.8", "0", "0", "--min-clearance", required, status=status)

    assert measured["nominal"]["overlap_mm3"] == pytest.approx(0)
    assert measured["nominal"]["clearance_mm"] == pytest.approx(0.2, abs=1e-8)
    assert measured["violations"] == (["nominal_clearance"] if status else [])


def test_moved_compound_reports_a_known_collision(models):
    measured = report(models, "--translate", "-3.5", "0", "0", status=1, moving="assembly")

    assert measured["inputs"]["moving"]["solid_count"] == 2
    assert measured["nominal"]["overlap_mm3"] == pytest.approx(50, abs=1e-7)
    assert measured["nominal"]["clearance_mm"] == pytest.approx(0)
    assert measured["violations"] == ["nominal_overlap"]


def test_explicit_overlap_allowance_uses_the_measured_volume(models):
    measured = report(models, "--translate", "-3.5", "0", "0", "--max-overlap", "51")

    assert measured["nominal"]["overlap_mm3"] == pytest.approx(50, abs=1e-7)
    assert measured["requirements"]["max_overlap_mm3"] == 51


def test_probe_is_relative_to_nominal_and_artifacts_are_identified(models):
    moving, fixed = models["moving"], models["fixed"]
    hashes = {path: hashlib.sha256(path.read_bytes()).hexdigest() for path in (moving, fixed)}
    measured = report(models, "--translate", "-3", "0", "0", "--probe", "-0.25", "0", "0",
                      "--min-probe-overlap", "24")

    assert measured["nominal"]["moving_translation_mm"] == [-3, 0, 0]
    assert measured["nominal"]["overlap_mm3"] == pytest.approx(0)
    assert measured["probe"]["offset_from_nominal_mm"] == [-0.25, 0, 0]
    assert measured["probe"]["moving_translation_mm"] == [-3.25, 0, 0]
    assert measured["probe"]["overlap_mm3"] == pytest.approx(25, abs=1e-7)
    for role in ("moving", "fixed"):
        path = models[role]
        expected = hashes[path]
        assert measured["inputs"][role]["sha256"] == expected
        assert hashlib.sha256(path.read_bytes()).hexdigest() == expected


def test_probe_flags_a_missing_stop_even_when_nominal_clears(models):
    measured = report(models, "--translate", "-2.8", "0", "0", "--probe", "-0.1", "0", "0", status=1)

    assert measured["nominal"]["overlap_mm3"] == pytest.approx(0)
    assert measured["probe"]["overlap_mm3"] == pytest.approx(0)
    assert measured["probe"]["clearance_mm"] == pytest.approx(0.1, abs=1e-8)
    assert measured["violations"] == ["probe_overlap"]


@pytest.mark.parametrize("input_name", ["surface", "corrupt", "missing"])
def test_incomplete_step_does_not_emit_json(models, input_name):
    path = models.get(input_name, models["fixed"].with_name("missing.step"))
    result = run(models["moving"], path)

    assert result.returncode == 2
    assert not result.stdout
    assert "incomplete" in result.stderr.lower()


@pytest.mark.parametrize("args", [
    ("--min-clearance", "NaN"),
    ("--translate", "Infinity", "0", "0"),
    ("--min-probe-overlap", "1"),
    ("--probe", "0", "0", "0"),
])
def test_invalid_requirements_or_offsets_are_rejected(models, args):
    result = run(models["moving"], models["fixed"], *args)

    assert result.returncode == 2
    assert not result.stdout
    assert "error:" in result.stderr.lower()
