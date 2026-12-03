"""Regressions for scripts/fit.py, including the build123d moved-Compound bug it guards."""
import sys
from pathlib import Path

import pytest
from build123d import Box, Compound, Pos, Rot

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fit import collides_when_moved, interference, min_distance, overlap_volume, placed_solids


def moved_into(target_offset=(0, 0, 0)):
    """A children-Compound built 100 mm away, then moved as a whole onto the origin."""
    asm = Compound(children=[Pos(100, 0, 0) * Box(10, 10, 10)], label="asm")
    return Pos(-100 + target_offset[0], target_offset[1], target_offset[2]) * asm


@pytest.mark.xfail(strict=True, reason="build123d 0.11.1: intersect() ignores a moved children-Compound's "
                   "placement. If this XPASSes, build123d fixed it: update scripts/fit.py's docstring, "
                   "docs/WORKFLOW.md")
def test_canary_native_intersect_honours_assembly_placement():
    hit = Box(10, 10, 10).intersect(moved_into())
    assert hit is not None and sum(s.volume for s in hit.solids()) == pytest.approx(1000)


def test_overlap_sees_assembly_moved_into_collision():
    assert overlap_volume(Box(10, 10, 10), moved_into()) == pytest.approx(1000)
    assert overlap_volume(moved_into(), Box(10, 10, 10)) == pytest.approx(1000)


def test_overlap_ignores_children_left_behind_by_a_move():
    asm = Compound(children=[Box(10, 10, 10)], label="asm")       # sits on the probe until moved
    assert overlap_volume(Box(10, 10, 10), Pos(100, 0, 0) * asm) == 0


def test_nested_rotated_assemblies_keep_full_placement():
    inner = Compound(children=[Pos(5, 0, 0) * Box(2, 2, 2)], label="inner")
    outer = Pos(0, 0, 50) * Compound(children=[Rot(0, 0, 90) * inner], label="outer")
    (solid,) = placed_solids(outer)
    assert tuple(round(v, 6) for v in solid.center()) == (0, 5, 50)
    assert overlap_volume(Pos(0, 5, 50) * Box(2, 2, 2), outer) == pytest.approx(8)


def test_contact_is_zero_overlap_and_zero_distance_but_a_gap_is_not():
    base = Box(10, 10, 10)
    touching = Pos(10, 0, 0) * Box(10, 10, 10)
    apart = Pos(10.5, 0, 0) * Box(10, 10, 10)
    assert overlap_volume(base, touching) == pytest.approx(0, abs=1e-9)
    assert min_distance(base, touching) == pytest.approx(0, abs=1e-9)
    assert min_distance(base, apart) == pytest.approx(0.5)


def test_interference_reports_only_unintended_pairs():
    parts = {"plate": Box(40, 40, 4), "pin": Pos(0, 0, 3) * Box(2, 2, 6),
             "lid": Pos(0, 0, 3) * Box(40, 40, 3)}      # z 1.5..4.5: 0.5 mm into the plate
    found = interference(parts, allowed=[("plate", "pin")])
    assert set(found) == {("plate", "lid"), ("pin", "lid")}
    with pytest.raises(KeyError):
        interference(parts, allowed=[("plate", "bolt")])


def test_seating_proof_detects_a_part_floating_above_its_seat():
    floor = Box(20, 20, 2)                          # centred: top face at z=1
    seated = Pos(0, 0, 3.5) * Box(5, 5, 5)          # underside at z=1
    floating = Pos(0, 0, 4.0) * Box(5, 5, 5)        # 0.5 mm above the floor
    assert overlap_volume(seated, floor) == pytest.approx(0, abs=1e-9)
    assert collides_when_moved(seated, floor, (0, 0, -0.3))
    assert not collides_when_moved(floating, floor, (0, 0, -0.3))


def test_planted_overlaps_are_caught_down_to_a_tenth_of_a_millimetre():
    """Detection power, not just a clean result: push a part into its neighbour by known depths."""
    wall = Box(10, 10, 10)
    for depth in (0.1, 0.3, 1.0):
        neighbour = moved_into((10 - depth, 0, 0))
        assert overlap_volume(wall, neighbour) == pytest.approx(100 * depth, rel=1e-6)
