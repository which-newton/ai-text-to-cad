"""Planted-defect regressions for inspect_mesh --walls: known walls, known artefacts."""
import json
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest
import trimesh

sys.path.insert(0, str(Path(__file__).resolve().parent))
from inspect_mesh import inspect_mesh_file, wall_thickness

SCRIPTS = Path(__file__).resolve().parent


def box(extents, centre=(0, 0, 0)):
    mesh = trimesh.creation.box(extents=extents)
    mesh.apply_translation(centre)
    return mesh


def open_box_with_rib():
    """40 x 30 x 20 open-top box, 1.2 mm walls and floor, a 0.6 mm rib across it."""
    from build123d import Box, Pos
    shell = Box(40, 30, 20) - Pos(0, 0, 1.2) * Box(37.6, 27.6, 20)
    rib = Pos(0, 0, -3.8) * Box(0.6, 27.6, 8)
    return shell + rib


def to_mesh(shape, tmp_path, name="part.stl"):
    from build123d import export_stl
    path = tmp_path / name
    export_stl(shape, str(path))
    return path, trimesh.load_mesh(path)


def test_finds_a_thin_rib_and_the_nominal_walls(tmp_path):
    _, mesh = to_mesh(open_box_with_rib(), tmp_path)
    walls = wall_thickness(mesh)
    assert walls['status'] == 'measured'
    assert walls['min_mm'] == pytest.approx(0.6, abs=0.01)
    assert walls['median_mm'] == pytest.approx(1.2, abs=0.01)
    thinnest = walls['thinnest_sites'][0]
    assert thinnest['thickness_mm'] == pytest.approx(0.6, abs=0.01)
    assert abs(thinnest['location_mm'][0]) == pytest.approx(0.3, abs=0.01)   # on a rib face


def test_acute_edges_are_not_reported_as_thin_walls():
    """A solid block with a 12-degree sloped top: every true wall is >15 mm.

    An unfiltered inward ray from just under the 78-degree top edge reads a few
    hundredths of a millimetre; it must be counted as an edge reading instead.
    """
    corners = [(x, y, 0) for x in (0, 20) for y in (0, 20)]
    corners += [(x, y, 16 + 4 * y / 20) for x in (0, 20) for y in (0, 20)]
    block = trimesh.convex.convex_hull(np.array(corners, dtype=float))
    walls = wall_thickness(block)
    assert walls['edge_readings'] > 0
    assert walls['min_mm'] > 15


def test_enclosed_cavity_walls_end_at_the_cavity_shell():
    """Splitting bodies before casting would let the outer wall's ray cross the void."""
    outer = box((20, 20, 20))
    inner = box((17.6, 17.6, 17.6))
    inner.invert()
    hollow = trimesh.util.concatenate([outer, inner])
    walls = wall_thickness(hollow)
    assert walls['p05_mm'] == pytest.approx(1.2, abs=1e-6)
    assert walls['median_mm'] == pytest.approx(1.2, abs=1e-6)
    assert walls['body_count'] == 2


def test_a_clearance_gap_between_bodies_is_never_a_wall():
    left = box((10, 10, 2), (-5.15, 0, 1))
    right = box((10, 10, 2), (5.15, 0, 1))                 # 0.3 mm gap at x=0
    walls = wall_thickness(trimesh.util.concatenate([left, right]))
    assert walls['min_mm'] == pytest.approx(2.0, abs=1e-6)
    assert {b['body'] for b in walls['per_body']} == {0, 1}


def test_measurement_is_reproducible_with_its_seed(tmp_path):
    _, mesh = to_mesh(open_box_with_rib(), tmp_path)
    assert wall_thickness(mesh) == wall_thickness(mesh)


def test_cli_reports_walls_without_changing_the_verdict(tmp_path):
    path, _ = to_mesh(open_box_with_rib(), tmp_path)
    result = subprocess.run([sys.executable, str(SCRIPTS / 'inspect_mesh.py'), str(path), '--walls',
                             '--json'], capture_output=True, text=True)
    report = json.loads(result.stdout)
    assert result.returncode == 0, report['issues']
    assert report['wall_thickness']['status'] == 'measured'
    plain = subprocess.run([sys.executable, str(SCRIPTS / 'inspect_mesh.py'), str(path)],
                           capture_output=True, text=True)
    assert plain.returncode == 0 and 'walls:' not in plain.stdout


def test_open_mesh_is_not_measured_and_says_so(tmp_path):
    mesh = box((10, 10, 2))
    mesh.update_faces(np.arange(len(mesh.faces) - 1))      # punch a hole
    path = tmp_path / 'open.stl'
    mesh.export(path)
    report = inspect_mesh_file(path, walls=True)
    assert report['wall_thickness']['status'] == 'not_measured'
    assert report['status'] == 'issues_found'
    assert any(i.startswith('wall thickness not measured') for i in report['issues'])
