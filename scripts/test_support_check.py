"""Regressions for scripts/support_check.py: each case is a shape whose support need is known."""
import sys
from pathlib import Path

import pytest
import trimesh

sys.path.insert(0, str(Path(__file__).resolve().parent))
from support_check import analyse


def box(x, y, z, cx=0.0, cy=0.0, z0=0.0):
    m = trimesh.creation.box((x, y, z))
    m.apply_translation((cx, cy, z0 + z / 2))
    return m


def union(*ms):
    return trimesh.boolean.union(list(ms), engine="manifold")


def test_plain_block_needs_nothing():
    res = analyse(box(20, 20, 10))
    assert not res["needs_support"] and res["regions"] == [] and res["shallow_slopes"] == []


def test_cylinder_needs_nothing():
    res = analyse(trimesh.creation.cylinder(radius=8, height=12).apply_translation((0, 0, 6)))
    assert not res["needs_support"]


def test_45_degree_chamfer_is_self_supporting():
    # an inverted cone frustum: walls at 45 degrees overhang outwards
    cone = trimesh.creation.cone(radius=10, height=10, sections=64)
    cone.apply_transform(trimesh.transformations.rotation_matrix(3.14159265, (1, 0, 0)))
    cone.apply_translation((0, 0, 10 - cone.bounds[0, 2] - 10))
    cone = cone.slice_plane((0, 0, 2.0), (0, 0, 1))      # frustum, flat foot of radius 2
    cone = trimesh.convex.convex_hull(cone)
    cone.apply_translation((0, 0, -cone.bounds[0, 2]))
    res = analyse(cone)
    assert not res["needs_support"], res


def test_cantilever_ledge_reach_is_true_distance():
    # a 6 mm ledge off one side of a column, 5 mm up: the full 6 mm hangs in air
    part = union(box(4, 10, 8), box(6, 10, 2, cx=5.0, z0=5.0))
    res = analyse(part)
    worst = res["regions"][0]
    assert worst["kind"] == "cantilever" and worst["needs_support"]
    assert worst["reach_mm"] == pytest.approx(6.0, abs=0.35)
    assert worst["z_mm"] == pytest.approx(5.0, abs=0.21)


def test_short_ledge_within_limit_passes():
    part = union(box(4, 10, 8), box(0.8, 10, 2, cx=2.4, z0=5.0))
    assert not analyse(part)["needs_support"]


def test_bridge_span_is_twice_the_reach():
    # two pillars 8 mm apart joined by a deck: an 8 mm bridge, within the 10 mm limit
    part = union(box(3, 10, 6, cx=-5.5), box(3, 10, 6, cx=5.5), box(14, 10, 1.5, z0=6.0))
    res = analyse(part)
    bridges = [r for r in res["regions"] if r["kind"] == "bridge"]
    assert bridges and not res["needs_support"]
    assert bridges[0]["span_mm"] == pytest.approx(8.0 - 2 * 0.2, abs=0.5)


def test_long_bridge_needs_support():
    part = union(box(3, 10, 6, cx=-11.5), box(3, 10, 6, cx=11.5), box(26, 10, 1.5, z0=6.0))
    res = analyse(part)
    assert res["needs_support"] and res["regions"][0]["kind"] == "bridge"


def test_ceiling_over_a_bore_is_a_bridge():
    # a 6 mm blind bore opening to the bed: its ceiling is anchored all round
    block = box(14, 14, 8)
    bore = trimesh.creation.cylinder(radius=3, height=5, sections=48).apply_translation((0, 0, 2.5 - 0.01))
    part = trimesh.boolean.difference([block, bore], engine="manifold")
    res = analyse(part)
    ceil = [r for r in res["regions"] if r["kind"] == "bridge"]
    assert ceil and ceil[0]["span_mm"] == pytest.approx(6.0 - 0.4, abs=0.5) and not res["needs_support"]


def test_floating_island_always_needs_support():
    part = trimesh.util.concatenate([box(10, 10, 3), box(4, 4, 2, cx=20, z0=6)])
    res = analyse(part)
    assert res["needs_support"] and res["regions"][0]["kind"] == "floating"


def test_shallow_slope_is_flagged():
    # a wedge whose underside rises at 20 degrees from horizontal off a column
    import numpy as np
    run = 8.0
    rise = run * np.tan(np.radians(20))
    v = np.array([[0, 0, 3], [run, 0, 3 + rise], [run, 0, 3 + rise + 2], [0, 0, 5],
                  [0, 6, 3], [run, 6, 3 + rise], [run, 6, 3 + rise + 2], [0, 6, 5]], float)
    wedge = trimesh.convex.convex_hull(v)
    part = union(box(4, 6, 6, cx=-2.0, cy=3.0), wedge)
    res = analyse(part)
    assert res["needs_support"] and res["shallow_slopes"], res


def test_mesh_off_the_bed_is_refused():
    with pytest.raises(ValueError):
        analyse(box(5, 5, 5, z0=3))


def test_bridge_with_a_slot_through_it_is_broken():
    # A slot cuts through a bridged bore ceiling.
    block = box(14, 14, 8)
    bore = trimesh.creation.cylinder(radius=3, height=5, sections=48).apply_translation((0, 0, 2.5 - 0.01))
    slot = box(1.3, 3.6, 4, z0=4.0)
    part = trimesh.boolean.difference([block, bore, slot], engine="manifold")
    res = analyse(part)
    assert res["needs_support"] and res["regions"][0]["kind"] == "broken bridge", res["regions"][:2]


def test_long_bridge_within_limit_is_for_review():
    part = union(box(3, 10, 6, cx=-5.5), box(3, 10, 6, cx=5.5), box(14, 10, 1.5, z0=6.0))
    res = analyse(part)
    assert not res["needs_support"] and res["review"] and res["review"][0]["span_mm"] > 3.0


def test_horizontal_hole_top_is_not_a_slope():
    # a horizontal 3.5 mm hole: its top arch faces both ways, so it is a short bridge, not a slope
    block = box(12, 10, 10)
    hole = trimesh.creation.cylinder(radius=1.75, height=14, sections=48)
    hole.apply_transform(trimesh.transformations.rotation_matrix(1.5707963, (1, 0, 0)))
    hole.apply_translation((0, 0, 5))
    part = trimesh.boolean.difference([block, hole], engine="manifold")
    res = analyse(part)
    assert res["shallow_slopes"] == [] and not res["needs_support"], res


def test_ceiling_exactly_at_a_mid_layer_height_is_found():
    # a blind recess from the bed whose ceiling sits at Z1.5, exactly a mid-layer plane
    block = box(20, 20, 2.4)
    recess = trimesh.creation.cylinder(radius=3, height=1.5, sections=48).apply_translation((0, 0, 0.75 - 1e-4))
    part = trimesh.boolean.difference([block, recess], engine="manifold")
    res = analyse(part)
    assert [r for r in res["regions"] if r["kind"] == "bridge"], res["regions"]


# --- the same test on sliced toolpaths (synthetic gcode in the P2S/Bambu layout) ---
from support_check import analyse_gcode


def _loop(x0, y0, x1, y1):
    return [(x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)]


def _gcode(layers):
    """layers: [(z, [(feature, width, [points]), ...])] -> gcode text with relative E."""
    out = ["M83", "G90"]
    for z, paths in layers:
        out += ["; CHANGE_LAYER", f"; Z_HEIGHT: {z:.2f}", "; LAYER_HEIGHT: 0.2"]
        for feat, w, pts in paths:
            out += [f"; FEATURE: {feat}", f"; LINE_WIDTH: {w}", f"G0 X{pts[0][0]:.3f} Y{pts[0][1]:.3f}"]
            out += [f"G1 X{x:.3f} Y{y:.3f} E0.05" for x, y in pts[1:]]
    return "\n".join(out) + "\n"


def _infill(x0, y0, x1, y1, pitch, z):
    lines = []
    x = x0 + pitch / 2
    while x < x1:
        lines.append(("Sparse infill", 0.45, [(x, y0), (x, y1)]))
        x += pitch
    return lines


def _block_layers(x1=10.0, top=2.0, infill_pitch=3.0, extra=()):
    layers, z = [], 0.2
    while z <= top + 1e-6:
        paths = [("Outer wall", 0.42, _loop(0.21, 0.21, x1 - 0.21, 9.79)),
                 ("Inner wall", 0.45, _loop(0.64, 0.64, x1 - 0.64, 9.36))]
        paths += _infill(0.9, 0.9, x1 - 0.9, 9.1, infill_pitch, z)
        paths += [p for zz, p in extra if abs(zz - z) < 1e-6]
        layers.append((round(z, 2), paths))
        z += 0.2
    return layers


def _ledge_layer(z):
    paths = [("Outer wall", 0.42, _loop(0.21, 0.21, 15.79, 9.79))]
    y = 0.4
    while y < 9.7:
        paths.append(("Bridge", 0.45, [(0.5, y), (15.6, y)]))
        y += 0.45
    return (z, paths)


def test_gcode_ledge_without_support_fails():
    res = analyse_gcode(_gcode(_block_layers() + [_ledge_layer(2.2)]))
    worst = res["regions"][0]
    assert res["needs_support"] and worst["kind"] == "cantilever" and worst["reach_mm"] > 5
    assert not res["support_printed"]


def test_gcode_ledge_over_support_passes():
    support = []
    for i in range(1, 11):
        z = round(0.2 * i, 2)
        support += [(z, ("Support", 0.42, [(x, 0.4), (x, 9.6)])) for x in (10.6, 11.6, 12.6, 13.6, 14.6, 15.5)]
        support += [(z, ("Support interface", 0.42, [(10.5, y), (15.6, y)])) for y in (0.5, 2.5, 4.5, 6.5, 8.5, 9.5)]
    res = analyse_gcode(_gcode(_block_layers(extra=support) + [_ledge_layer(2.2)]))
    assert not res["needs_support"] and res["support_printed"], res["regions"][:2]


def test_gcode_solid_layer_over_sparse_infill_is_not_a_bridge():
    top = (2.2, [("Outer wall", 0.42, _loop(0.21, 0.21, 9.79, 9.79))]
           + [("Bridge", 0.45, [(0.5, y), (9.5, y)]) for y in [0.5 + 0.45 * i for i in range(20)]])
    res = analyse_gcode(_gcode(_block_layers(infill_pitch=3.0) + [top]))
    assert not res["needs_support"] and res["review"] == [], res["regions"][:3]


def test_gcode_wall_ringed_hole_in_an_infill_gap_stays_open():
    # a 6 mm pocket ringed by its own outer wall, floating in a sparse region, then roofed over
    hole = [("Outer wall", 0.42, _loop(7.0, 2.0, 13.0, 8.0))]
    layers = []
    for i in range(1, 8):
        z = round(0.2 * i, 2)
        layers.append((z, [("Outer wall", 0.42, _loop(0.21, 0.21, 19.79, 9.79))] + hole))
    roof = (1.6, [("Outer wall", 0.42, _loop(0.21, 0.21, 19.79, 9.79))]
            + [("Bridge", 0.45, [(0.5, y), (19.5, y)]) for y in [0.5 + 0.45 * i for i in range(20)]])
    res = analyse_gcode(_gcode(layers + [roof]))
    roofs = [r for r in res["regions"] if r["kind"] == "bridge"]
    assert roofs and roofs[0]["span_mm"] > 4.0, res["regions"][:3]


def test_grown_region_repairs_nested_shells_as_a_union(monkeypatch):
    """An invalid buffer must come back valid, with no hole inside nested shells."""
    import shapely
    import support_check as sc
    big, small = shapely.box(0, 0, 10, 10), shapely.box(4, 4, 6, 6)
    nested = shapely.MultiPolygon([big, small])                              # small lies inside big: "Nested shells"
    assert not nested.is_valid

    class Region:                                                            # its buffer is that multipolygon, and it has no pieces
        is_empty, geoms = False, []

        def buffer(self, tol):
            return nested

    grown = sc._grown(Region(), 0.2)
    assert grown.is_valid and grown.area == pytest.approx(100.0)


def test_gcode_sequential_objects_restart_on_the_bed():
    # two blocks printed one after the other: the second starts at Z0.2 again
    a = _block_layers()
    b = [(z, [(f, w, [(x + 30, y) for x, y in pts]) for f, w, pts in paths]) for z, paths in _block_layers()]
    res = analyse_gcode(_gcode(a + b))
    assert not res["needs_support"], res["regions"][:2]


def test_even_odd_section_matches_a_stitched_section():
    # the fallback for unstitchable sections must agree with the normal path on a clean part
    from support_check import _even_odd_section, layer_region
    block = box(14, 14, 8)
    bore = trimesh.creation.cylinder(radius=3, height=10, sections=48).apply_translation((0, 0, 4))
    part = trimesh.boolean.difference([block, bore], engine="manifold")
    a, b = _even_odd_section(part, 4.1), layer_region([part], 4.1)
    assert abs(a.area - b.area) < 0.05 and len(a.interiors) == 1


def test_gcode_arc_moves_are_read():
    # Arc fitting yields a mix of two-point paths and longer polylines.
    layers = _gcode(_block_layers())
    arc = ("\n; CHANGE_LAYER\n; Z_HEIGHT: 2.20\n; LAYER_HEIGHT: 0.2\n; FEATURE: Outer wall\n"
           "; LINE_WIDTH: 0.42\nG0 X5 Y0.21\nG2 X5 Y9.79 I0 J4.79 E0.5\nG2 X5 Y0.21 I0 J-4.79 E0.5\n")
    res = analyse_gcode(layers + arc)
    assert res["layers"] == 11
