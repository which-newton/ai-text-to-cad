"""preview.py --section: exact planes where the centre slice cannot see, default sheet unchanged."""
import argparse
import contextlib
import io
import math
import sys
import warnings
from pathlib import Path
from unittest.mock import patch

import pytest
import trimesh
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent))
import preview


@pytest.fixture(scope="module")
def bored_block(tmp_path_factory):
    """40 x 20 x 10 block on the bed with a vertical Ø4 through-bore at x=10, y=0.

    The default cross-section (the XZ plane through the centre, y=0) does pass
    the bore, so the planted feature is chosen off that plane: a second bore at
    y=6 that only a requested plane can show.
    """
    from build123d import Align, Box, Cylinder, Pos, export_stl
    body = Box(40, 20, 10, align=(Align.CENTER, Align.CENTER, Align.MIN))
    body -= Pos(10, 0, 0) * Cylinder(2, 10, align=(Align.CENTER, Align.CENTER, Align.MIN))
    body -= Pos(-10, 6, 0) * Cylinder(1, 10, align=(Align.CENTER, Align.CENTER, Align.MIN))
    path = tmp_path_factory.mktemp("sections") / "block.stl"
    export_stl(body, str(path))
    return path, trimesh.load_mesh(path)


@pytest.mark.parametrize("text,expected", [("y=12.5", ("y", 12.5)), (" X = -3 ", ("x", -3.0)),
                                           ("z=0.6", ("z", 0.6))])
def test_section_argument_parses(text, expected):
    assert preview.parse_section(text) == expected


@pytest.mark.parametrize("text", ["w=1", "y", "y=abc", "y=nan", "=4"])
def test_section_argument_rejects_bad_planes(text):
    with pytest.raises(argparse.ArgumentTypeError):
        preview.parse_section(text)


def test_the_requested_plane_is_the_one_cut(bored_block):
    _, mesh = bored_block
    area = lambda axis, value: sum(p.area for p in preview.plane_section(mesh, axis, value)[0])
    assert area("x", -15) == pytest.approx(20 * 10, rel=1e-6)          # solid
    assert area("x", 10) == pytest.approx((20 - 4) * 10, rel=1e-3)     # through the Ø4 bore
    assert area("y", 6) == pytest.approx(40 * 10 - 2 * 10, rel=1e-3)   # only this plane meets the Ø2 bore
    plan, failure = preview.plane_section(mesh, "z", 5)
    assert failure is None
    assert sum(len(p.interiors) for p in plan) == 2                    # both bores, seen from above
    assert sum(p.area for p in plan) == pytest.approx(800 - math.pi * (4 + 1), rel=2e-3)


def test_x_plane_is_drawn_with_y_across_and_z_up(bored_block):
    _, mesh = bored_block
    (poly,), _ = preview.plane_section(mesh, "x", -15)
    minx, miny, maxx, maxy = poly.bounds
    assert (maxx - minx, maxy - miny) == pytest.approx((20, 10))
    assert miny == pytest.approx(0)                                    # the bed is at the bottom


def run_preview(path, output, *extra):
    with contextlib.redirect_stdout(io.StringIO()) as out:
        code = preview.main([str(path), "--output", str(output), *extra])
    return code, out.getvalue()


@pytest.mark.parametrize("planes", [["y=6"], ["y=6", "z=5"], ["x=-15", "y=6", "z=5"]])
def test_default_sheet_is_unchanged_and_sections_add_one_row(bored_block, tmp_path, planes):
    path, _ = bored_block
    code, _ = run_preview(path, tmp_path / "plain.png")
    with Image.open(tmp_path / "plain.png") as image:
        assert image.size == (1800, 1200)
    with warnings.catch_warnings():
        warnings.simplefilter("error")                 # a skipped tight_layout is a messy sheet
        code_s, out = run_preview(path, tmp_path / "sections.png",
                                  *sum((["--section", p] for p in planes), []))
    assert code_s == code, out
    with Image.open(tmp_path / "sections.png") as image:
        assert image.size == (1800, 1800)


def test_a_plane_outside_the_part_is_refused_and_nothing_is_written(bored_block, tmp_path):
    path, _ = bored_block
    code, out = run_preview(path, tmp_path / "none.png", "--section", "z=12")
    assert code == 2 and "outside the part" in out
    assert not (tmp_path / "none.png").exists()


def test_an_unusable_section_is_reported_not_hidden(bored_block, tmp_path):
    path, _ = bored_block
    with patch.object(preview, "plane_section", return_value=([], "open, missing or invalid contours")):
        code, out = run_preview(path, tmp_path / "bad.png", "--section", "x=0")
    assert code == 1
    assert "review incomplete: section x=0 (open, missing or invalid contours)" in out


def test_too_many_sections_are_refused(bored_block, tmp_path):
    path, _ = bored_block
    with pytest.raises(SystemExit) as stop, contextlib.redirect_stderr(io.StringIO()):
        preview.main([str(path), *sum((["--section", f"x={v}"] for v in (1, 2, 3, 4)), [])])
    assert stop.value.code == 2
