"""Run the public G-code checks on synthetic files, including unsuccessful input."""

import json
from pathlib import Path
import subprocess
import sys
import zipfile

import pytest


SCRIPTS = Path(__file__).resolve().parent
MODEL = """\
G90
M83
; CHANGE_LAYER
; Z_HEIGHT: 0.2
; LAYER_HEIGHT: 0.2
; FEATURE: Outer wall
; LINE_WIDTH: 0.42
G0 X120 Y120
G1 X136 Y120 E0.55
G1 X136 Y136 E0.55
G1 X120 Y136 E0.55
G1 X120 Y120 E0.55
"""


@pytest.fixture(params=["support_check.py", "fill_check.py"])
def script(request):
    return request.param


def run(script, source, output):
    flags = ["--gcode"] if script == "support_check.py" else []
    return subprocess.run([sys.executable, str(SCRIPTS / script), *flags, str(source),
                           "--json", str(output)], capture_output=True, text=True, timeout=20)


@pytest.mark.parametrize("text", [
    "G90\nM83\nG1 X128 Y128\n",
    MODEL.replace("Outer wall", "Support"),
    MODEL.replace(" E0.55", ""),
    MODEL.replace("; Z_HEIGHT: 0.2\n", ""),
    MODEL.replace("; FEATURE: Outer wall\n", ""),
    MODEL.replace("G1 X136 Y136 E0.55", "G91\nG1 X0 Y16 E0.55"),
    MODEL.replace("G1 X136 Y136 E0.55", "M82\nG1 X136 Y136 E0.55"),
    MODEL.replace("; Z_HEIGHT: 0.2", "; Z_HEIGHT: 8.2"),
    MODEL + MODEL.replace("; Z_HEIGHT: 0.2", "; Z_HEIGHT: 8.2"),
    MODEL.replace("G1 X136 Y136 E0.55", "G1X136Y136E0.55"),
    MODEL.replace("G1 X136 Y136 E0.55", "G1X132Y132\nG1 X136 Y136 E0.55"),
    MODEL.replace("G1 X136 Y136 E0.55", "G1 X136 Y136 F1000E0.55"),
    MODEL.replace("G1 X136 Y136 E0.55", "G5 X136 Y136 E0.55"),
], ids=["travel-only", "support-only", "feature-without-extrusion", "no-layer-height-marker",
        "unannotated-extrusion", "relative-xy", "absolute-extrusion", "first-layer-above-bed",
        "gap-between-layers", "compact-motion", "compact-travel", "compact-arguments",
        "unsupported-interpolation"])
def test_incomplete_gcode_produces_no_report(script, text, tmp_path):
    source, output = tmp_path / "input.gcode", tmp_path / "report.json"
    source.write_text(text)
    result = run(script, source, output)
    assert result.returncode == 2, result.stdout + result.stderr
    assert "incomplete" in result.stderr.lower()
    assert not output.exists()


@pytest.mark.parametrize("archive", [False, True], ids=["plain", "single-plate-archive"])
def test_recognised_model_layer_is_reported_without_touching_input(script, archive, tmp_path):
    source = tmp_path / ("input.gcode.3mf" if archive else "input.gcode")
    if archive:
        with zipfile.ZipFile(source, "w") as bundle:
            bundle.writestr("Metadata/plate_2.gcode", MODEL)
    else:
        source.write_text(MODEL)
    expected = source.read_bytes()
    output = tmp_path / "report.json"

    result = run(script, source, output)

    assert result.returncode == 0, result.stdout + result.stderr
    report = json.loads(output.read_text())
    report = report[source.name] if script == "support_check.py" else report[0]
    assert report["layers"] == 1
    assert source.read_bytes() == expected


def test_multi_plate_archive_produces_no_report(script, tmp_path):
    source, output = tmp_path / "input.gcode.3mf", tmp_path / "report.json"
    with zipfile.ZipFile(source, "w") as bundle:
        for number in (1, 2):
            bundle.writestr(f"Metadata/plate_{number}.gcode", MODEL)

    result = run(script, source, output)

    assert result.returncode == 2, result.stdout + result.stderr
    assert "one plate" in result.stderr.lower()
    assert not output.exists()


def test_feature_and_width_persist_across_layer_changes(script, tmp_path):
    source, output = tmp_path / "input.gcode", tmp_path / "report.json"
    source.write_text(MODEL + "; CHANGE_LAYER\n; Z_HEIGHT: 0.4\n; LAYER_HEIGHT: 0.2\n"
                              "G1 X136 Y120 E0.55\nG1 X136 Y136 E0.55\n"
                              "G1 X120 Y136 E0.55\nG1 X120 Y120 E0.55\n")

    result = run(script, source, output)

    assert result.returncode == 0, result.stdout + result.stderr
    report = json.loads(output.read_text())
    report = report[source.name] if script == "support_check.py" else report[0]
    assert report["layers"] == 2


def test_variable_layer_heights_and_sequential_restart(script, tmp_path):
    source, output = tmp_path / "input.gcode", tmp_path / "report.json"
    left = MODEL.replace("X120", "X100").replace("X136", "X116")
    right = MODEL.replace("X136", "X156").replace("X120", "X140")
    left_second_layer = left.replace("Z_HEIGHT: 0.2", "Z_HEIGHT: 0.350").replace("LAYER_HEIGHT: 0.2",
                                                                              "LAYER_HEIGHT: 0.1502")
    source.write_text(left + left_second_layer + right)

    result = run(script, source, output)

    assert result.returncode == 0, result.stdout + result.stderr
    report = json.loads(output.read_text())
    report = report[source.name] if script == "support_check.py" else report[0]
    assert report["layers"] == 3


def test_report_cannot_overwrite_the_user_file(script, tmp_path):
    source = tmp_path / "input.gcode"
    source.write_text(MODEL)

    result = run(script, source, source)

    assert result.returncode == 2, result.stdout + result.stderr
    assert source.read_text() == MODEL


def test_fill_check_refuses_arc_extrusion(tmp_path):
    source, output = tmp_path / "input.gcode", tmp_path / "report.json"
    source.write_text(MODEL.replace("G1 X136 Y136 E0.55", "G2 X136 Y136 I0 J8 E0.55"))

    result = run("fill_check.py", source, output)

    assert result.returncode == 2, result.stdout + result.stderr
    assert "arc" in result.stderr.lower()
    assert not output.exists()
