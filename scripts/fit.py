"""B-rep interference and clearance between placed parts.

Import from a part or assembly script (the template's `sys.path` line already
reaches `scripts/`):

    from fit import overlap_volume, min_distance, interference, collides_when_moved

Why this exists instead of `a & b` / `a.intersect(b)`:

build123d 0.11.1 (OCP 7.9) ignores the placement of an assembly Compound built
with `children=` once that Compound is moved as a whole: `Pos(...) * asm`
updates the Compound's own location, but `intersect()` walks the children at
their unmoved locations. Measured 2026-11-05 on this workspace's lock:

    a.intersect(Pos(-100, 0, 0) * Compound(children=[Pos(100, 0, 0) * Box(10, 10, 10)]))
    -> 0 mm^3, although the placed solid sits exactly on `a` (1000 mm^3 overlap)

That is a FALSE CLEAR, the dangerous direction for a fit proof. The reverse
(a phantom collision when an assembly is moved away) happens too.
`Shape.solids()` returns copies with the full placement, so every function here
works on placed solids. `scripts/test_fit.py` keeps a strict-xfail canary that
fails once build123d fixes the native behaviour, so this note can be retired.

These are CAD facts about the model as built. A zero overlap does not prove a
printed fit: clearance per side, print error and the whole stack still decide
it (docs/DESIGN-QUALITY.md, section 2). Contact and overlap both measure 0 by
`min_distance`; use `overlap_volume` to tell them apart.
"""
from __future__ import annotations

from itertools import combinations
from typing import Iterable, Mapping

from build123d import Location, Shape, Vector


def placed_solids(shape: Shape) -> list:
    """Every solid in `shape`, carrying its accumulated placement."""
    solids = list(shape.solids())
    if not solids:
        raise ValueError(f"{type(shape).__name__} has no solids to measure")
    return solids


def _volume(result) -> float:
    if result is None:
        return 0.0
    if isinstance(result, (list, tuple)):
        return sum(_volume(r) for r in result)
    return float(sum(s.volume for s in result.solids()))


def _boxes_meet(a, b, margin: float = 0.0) -> bool:
    """Axis-aligned envelopes overlap (or come within `margin`); a cheap pre-filter."""
    ba, bb = a.bounding_box(), b.bounding_box()
    return (ba.min.X - margin <= bb.max.X and bb.min.X - margin <= ba.max.X
            and ba.min.Y - margin <= bb.max.Y and bb.min.Y - margin <= ba.max.Y
            and ba.min.Z - margin <= bb.max.Z and bb.min.Z - margin <= ba.max.Z)


def overlap_volume(a: Shape, b: Shape) -> float:
    """Exact intersection volume in mm^3 between two placed shapes; 0 for contact.

    Each solid of `a` is intersected with each solid of `b` whose envelope it
    meets. Solids inside one argument are not tested against each other.
    Kernel failures propagate: a check that cannot decide has shown nothing.
    """
    total = 0.0
    solids_b = placed_solids(b)
    for sa in placed_solids(a):
        for sb in solids_b:
            if _boxes_meet(sa, sb):
                total += _volume(sa.intersect(sb))
    return total


def min_distance(a: Shape, b: Shape) -> float:
    """Smallest distance in mm between two placed shapes; 0 when touching OR overlapping."""
    return min(sa.distance_to(sb) for sa in placed_solids(a) for sb in placed_solids(b))


def interference(parts: Mapping[str, Shape], allowed: Iterable[tuple[str, str]] = (),
                 tolerance_mm3: float = 1e-3) -> dict[tuple[str, str], float]:
    """Pairs of named parts whose overlap exceeds `tolerance_mm3`.

    `allowed` names intended overlaps (a press-fit pin, a part modelled through
    its mate); name them on purpose rather than inferring them from placement.
    An empty result means no unintended B-rep overlap, nothing more.
    """
    names = list(parts)
    unknown = {n for pair in allowed for n in pair} - set(names)
    if unknown:
        raise KeyError(f"allowed names parts that are not in the assembly: {sorted(unknown)}")
    permitted = {frozenset(pair) for pair in allowed}
    found = {}
    for left, right in combinations(names, 2):
        if frozenset((left, right)) in permitted:
            continue
        volume = overlap_volume(parts[left], parts[right])
        if volume > tolerance_mm3:
            found[(left, right)] = volume
    return found


def collides_when_moved(a: Shape, b: Shape, offset: tuple[float, float, float],
                        min_overlap_mm3: float = 1.0) -> bool:
    """True when `a`, moved by `offset` (mm), overlaps `b` by more than `min_overlap_mm3`.

    The other half of a seating or locating proof: zero overlap where the part
    sits, and a collision after a small displacement toward its stop, so the
    part is known to bear on (or be located by) its mate rather than float near it.
    """
    moved = a.moved(Location(Vector(*offset)))
    return overlap_volume(moved, b) > min_overlap_mm3
