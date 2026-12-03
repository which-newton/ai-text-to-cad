"""Find where a print needs support: every unsupported region, its true reach and a verdict.

    uv run scripts/support_check.py part.stl [more.stl ...] [--json out.json] [--png map.png]
    uv run scripts/support_check.py --gcode plate.gcode.3mf [--png map.png]

Check an STL in print orientation (Z up, bed at Z=0) before slicing it.
The toolpath mode reads Bambu Studio annotated .gcode and single-plate .gcode.3mf
files. It requires continuous layer heights from the bed, feature names and
line widths, space-delimited absolute XY positions in millimetres, relative
extrusion (M83), and recognisable model extrusion. XY arcs using relative I/J
centres are sampled. Other slicer dialects and unsupported motion modes
cannot be assessed.

Method. The mesh is sectioned at the middle of every layer. A layer's region is
supported where the layer below, grown by --tol (how far one layer may step out
on its own: 0.2 mm is a 45 degree wall at 0.2 mm layers), lies under it. Each
unsupported region is classed by the edges that anchor it to supported material:

  floating    no anchor at all: an island in mid-air. Always needs support.
  cantilever  one anchor covering under half its outline: a ledge. Needs support
              when its reach (the farthest point from the anchor) exceeds
              --cantilever.
  bridge      anchored on two or more separate edges, or around most of its
              outline. span = 2 x reach. Needs support past --bridge.
  broken bridge  a bridge with an unanchored hole inside it (a slot or hole
              cut through the bridged layer, e.g. a counterbore's screw hole).
              The strands beside the hole can hang from one end and sag into
              it. Needs support past --cantilever, otherwise REVIEW.

Broken bridges within the limit, and bridges longer than --review mm that need no
support, are listed as REVIEW: each
needs a recorded decision (acceptable here, support it, or redesign), because the
tool cannot tell a hidden ceiling from a functional seat.

The thresholds are starting values for PETG/PLA on a 0.4 mm nozzle at 0.2 mm
layers, not qualified limits. A bridge under the limit still droops: the report
lists every bridge so a functional surface (a seat, a bore, a mating face) can be
judged, supported or redesigned. A clean report is not proof of print quality.

Shallow slopes are reported separately: connected patches of downward faces
5-35 degrees from horizontal, above the first layer, that face one way (an arch
facing both ways is a bridge) and run further than --cantilever downhill.
Each layer of such a slope steps out less than a flat ledge, so the layer test can
pass it; the slicer's default support threshold is 30 degrees.

Exit status: 0 if nothing needs support, 1 if something does, 2 on bad input.
"""
import argparse
from collections import defaultdict
from dataclasses import dataclass, field
import json
import math
import re
import sys
from pathlib import Path
import zipfile

import numpy as np
import shapely
import trimesh
from shapely.geometry import Polygon
from shapely.ops import unary_union

from artifacts import protect_inputs

LAYER = 0.2
TOL = 0.2              # one layer may step out this far unsupported (45 deg at 0.2 mm)
CANTILEVER_MM = 1.0    # flat ledge reach that still prints acceptably (starting value)
BRIDGE_MM = 10.0       # bridge span for PETG/PLA at 0.4 mm (starting value)
REVIEW_MM = 3.0        # bridges longer than this get a recorded decision
MIN_AREA = 0.3         # mm^2: smaller regions are tessellation noise or tiny chamfer steps
SLOPE_DEG = (5.0, 35.0)
NEAR_BED = 1.0         # mm: a slope entirely below this is reviewed, not supported


def _polys(geom):
    if geom.is_empty:
        return []
    if isinstance(geom, Polygon):
        return [geom]
    return [g for g in getattr(geom, "geoms", []) if isinstance(g, Polygon)]


def layer_region(bodies, z):
    """Solid cross-section at height z (world XY), the union over separate bodies."""
    parts = []
    for body in bodies:
        lo, hi = body.bounds[:, 2]
        if not lo < z < hi:
            continue
        sec = body.section(plane_origin=[0, 0, z], plane_normal=[0, 0, 1])
        if sec is None or len(sec.vertices) == 0 or len(sec.entities) == 0:
            continue
        if all(getattr(e, "closed", True) for e in sec.entities):
            flat = trimesh.path.Path2D(entities=sec.entities, vertices=sec.vertices[:, :2])
            parts.extend(flat.polygons_full)
        else:
            # Dense, short segments may prevent stitching. Rebuild the section
            # from the raw segments using the even-odd rule.
            parts.extend(_polys(_even_odd_section(body, z)))
    if not parts:
        return Polygon()
    return unary_union([p.buffer(0) for p in parts])


def _even_odd_section(body, z):
    """Solid section from the raw plane/triangle segments, independent of loop
    stitching: every face of the segment arrangement whose interior point sees
    an odd number of crossings is solid."""
    from trimesh.intersections import mesh_plane
    seg = mesh_plane(body, plane_normal=[0, 0, 1], plane_origin=[0, 0, z])
    if len(seg) == 0:
        return Polygon()
    seg = np.asarray(seg)[:, :, :2]
    # snap: segment ends from neighbouring triangles differ in the last bits,
    # which leaves rings open and polygonize drops them
    noded = shapely.union_all(shapely.set_precision(shapely.linestrings(seg), 1e-5))
    faces = shapely.get_parts(shapely.polygonize(shapely.get_parts(noded)))
    a, b = seg[:, 0, :], seg[:, 1, :]
    solid = []
    for f in faces:
        p = f.representative_point()
        px, py = p.x, p.y
        cross = (a[:, 1] > py) != (b[:, 1] > py)
        if not cross.any():
            continue
        xa, ya, xb, yb = a[cross, 0], a[cross, 1], b[cross, 0], b[cross, 1]
        xs = xa + (py - ya) * (xb - xa) / (yb - ya)
        if int((xs > px).sum()) % 2 == 1:
            solid.append(f)
    return unary_union(solid) if solid else Polygon()


def _merged_lines(geom, min_len=0.3):
    """The line pieces of any geometry, joined end to end, longer than min_len."""
    parts = [g for g in shapely.get_parts(geom) if g.geom_type in ("LineString", "LinearRing")]
    if not parts:
        return []
    merged = shapely.line_merge(shapely.multilinestrings(parts))
    return [g for g in shapely.get_parts(merged) if g.length >= min_len]


def _sample(poly, step):
    """Points covering a polygon: its densified outline plus an interior grid."""
    pts = list(shapely.get_coordinates(shapely.segmentize(poly.boundary, step)))
    x0, y0, x1, y1 = poly.bounds
    xs, ys = np.arange(x0, x1 + step, step), np.arange(y0, y1 + step, step)
    if xs.size * ys.size <= 250_000:
        gx, gy = np.meshgrid(xs, ys)
        cand = shapely.points(gx.ravel(), gy.ravel())
        pts.extend(shapely.get_coordinates(cand[shapely.contains(poly, cand)]))
    return np.asarray(pts)


def _grown(region, tol):
    """`region` grown by `tol`, as a valid geometry.

    GEOS can return an invalid polygon (nested shells) from the buffer of a valid
    one. Grow the polygons one by one and take their union in that case. The union
    of nested shells stays filled, as supported material occupies the inner ring.
    """
    out = region.buffer(tol)
    if out.is_valid:
        return out
    parts = [p.buffer(tol) for p in _polys(region)]
    if parts:
        out = unary_union([p if p.is_valid else shapely.make_valid(p, method="structure", keep_collapsed=False)
                           for p in parts])
    return out if out.is_valid else shapely.make_valid(out, method="structure", keep_collapsed=False)


def classify(region, supported, *, cantilever=CANTILEVER_MM, bridge=BRIDGE_MM):
    """Kind, reach (mm), span (bridges) and verdict of one unsupported region."""
    edge = region.boundary
    anchor = edge.intersection(supported.buffer(1e-3)) if not supported.is_empty else Polygon()
    lines = _merged_lines(anchor)
    if not lines:
        x0, y0, x1, y1 = region.bounds
        return {"kind": "floating", "reach_mm": round(max(x1 - x0, y1 - y0), 2), "span_mm": None,
                "needs_support": True}
    anchors = unary_union(lines)
    step = max(0.05, min(0.25, math.sqrt(region.area) / 20))
    pts = _sample(region, step)
    reach = float(shapely.distance(shapely.points(pts), anchors).max()) if len(pts) else 0.0
    frac = anchors.length / edge.length if edge.length else 0.0
    if len(lines) >= 2 or frac >= 0.5:
        span = 2 * reach
        holes = [r for r in region.interiors if r.length > 1.0
                 and (supported.is_empty or r.intersection(supported.buffer(1e-3)).length < 0.5 * r.length)]
        if holes:
            # strands beside the hole hang from one end: judge them as cantilevers
            return {"kind": "broken bridge", "reach_mm": round(reach, 2), "span_mm": round(span, 2),
                    "free_hole_mm": round(max(h.length for h in holes), 2), "needs_support": reach > cantilever}
        return {"kind": "bridge", "reach_mm": round(reach, 2), "span_mm": round(span, 2),
                "needs_support": span > bridge}
    return {"kind": "cantilever", "reach_mm": round(reach, 2), "span_mm": None,
            "needs_support": reach > cantilever}


def slope_patches(mesh, *, cantilever=CANTILEVER_MM, first_layer=LAYER):
    """Connected downward patches 5-35 deg from horizontal, wider than `cantilever`."""
    n = mesh.face_normals
    tilt = np.degrees(np.arccos(np.clip(-n[:, 2], -1, 1)))     # 0 = flat ceiling
    zc = mesh.triangles_center[:, 2]
    zmin = mesh.bounds[0, 2]
    # Build patches from everything flatter than the limit, apex included: cutting
    # out the flat top of a horizontal hole would split its arch into two
    # one-way "slopes".
    sel = (n[:, 2] < 0) & (tilt <= SLOPE_DEG[1]) & (zc > zmin + first_layer)
    out = []
    if not sel.any():
        return out
    for patch in mesh.submesh([np.where(sel)[0]], append=True).split(only_watertight=False):
        proj = unary_union([Polygon(t[:, :2]).buffer(0) for t in patch.triangles
                            if Polygon(t[:, :2]).area > 1e-9])
        if proj.is_empty or proj.area < MIN_AREA:
            continue
        # Which way the slope faces. An arch (the top of a horizontal hole, a
        # valley) faces both ways and is anchored on both sides: the layer test
        # measures it as a bridge, so it is not a slope here.
        ptilt = np.degrees(np.arccos(np.clip(-patch.face_normals[:, 2], -1, 1)))
        h = patch.face_normals[:, :2]
        hn = np.linalg.norm(h, axis=1)
        keep = (hn > 1e-6) & (ptilt >= SLOPE_DEG[0])
        if not keep.any() or patch.area_faces[keep].sum() < 0.5 * patch.area_faces.sum():
            continue                                     # flat: the layer test measures it
        u = (h[keep] / hn[keep, None]) * patch.area_faces[keep, None]
        mean = u.sum(axis=0) / patch.area_faces[keep].sum()
        if np.linalg.norm(mean) < 0.7:
            continue
        d = mean / np.linalg.norm(mean)
        along = patch.triangles[keep].reshape(-1, 3)[:, :2] @ d
        run = float(along.max() - along.min())          # horizontal run down the slope
        if run <= cantilever:
            continue
        out.append({"z_mm": [round(float(patch.bounds[0, 2]), 2), round(float(patch.bounds[1, 2]), 2)],
                    "area_mm2": round(float(proj.area), 1), "run_mm": round(run, 2),
                    "tilt_deg": round(float(np.average(ptilt[keep], weights=patch.area_faces[keep])), 1),
                    "centre_xy": [round(c, 1) for c in proj.centroid.coords[0]],
                    # Within NEAR_BED of the plate a slope cannot be supported (support
                    # needs a layer and a gap) and the bed limits the droop: review it,
                    # and flatten it if the surface matters.
                    "needs_support": bool(patch.bounds[1, 2] > zmin + NEAR_BED),
                    "_geom": proj})
    return out


def analyse(mesh, *, layer=LAYER, tol=TOL, cantilever=CANTILEVER_MM, bridge=BRIDGE_MM, review=REVIEW_MM):
    """Every unsupported region of a mesh in print orientation, worst first."""
    if mesh.bounds[0, 2] < -1e-3 or mesh.bounds[0, 2] > 0.05:
        raise ValueError(f"mesh is not on the bed: min Z {mesh.bounds[0, 2]:.3f} (expected 0)")
    mesh = trimesh.Trimesh(mesh.vertices, mesh.faces, process=False)
    mesh.merge_vertices(digits_vertex=6)       # STL is triangle soup: weld it, or every facet is a "body"
    bodies = mesh.split(only_watertight=False) if mesh.body_count > 1 else [mesh]
    top = mesh.bounds[1, 2]
    # Section just off mid-layer: CAD faces sit at round heights (a recess ceiling
    # at exactly Z1.5), and a plane through a horizontal face gives a degenerate
    # section that hides the ceiling.
    zs = np.arange(layer / 2, top, layer) + 0.0137
    regions, below = [], None
    for z in zs:
        here = layer_region(bodies, z)
        if below is not None and not here.is_empty:
            supported = _grown(below, tol)
            free = here.difference(supported)
            for r in _polys(free):
                if r.area < MIN_AREA:
                    continue
                c = classify(r, supported, cantilever=cantilever, bridge=bridge)
                if c["kind"] != "floating" and c["reach_mm"] < 0.5 * cantilever:
                    continue                       # an ordinary steep wall step
                c.update({"z_mm": round(float(z - 0.0137 - layer / 2), 2), "area_mm2": round(r.area, 1),
                          "centre_xy": [round(v, 1) for v in r.representative_point().coords[0]], "_geom": r})
                regions.append(c)
        below = here
    order = {"floating": 0, "broken bridge": 1, "cantilever": 2, "bridge": 3}
    regions.sort(key=lambda r: (not r["needs_support"], order[r["kind"]], -(r["span_mm"] or r["reach_mm"])))
    slopes = slope_patches(mesh, cantilever=cantilever, first_layer=layer)
    need = [r for r in regions if r["needs_support"]] + [s for s in slopes if s["needs_support"]]
    for r in regions:
        r["review"] = not r["needs_support"] and (r["kind"] == "broken bridge"
                                                   or (r["kind"] == "bridge" and r["span_mm"] > review))
    for s in slopes:
        s["review"] = not s["needs_support"]
    return {"needs_support": bool(need), "review": [r for r in regions if r["review"]] + [s for s in slopes if s["review"]],
            "regions": regions, "shallow_slopes": slopes, "_mesh": mesh,
            "limits": {"layer_mm": layer, "tol_mm": tol, "cantilever_mm": cantilever,
                       "bridge_span_mm": bridge, "review_span_mm": review}}


MODEL_FEATURES = {"Inner wall", "Outer wall", "Overhang wall", "Bottom surface", "Top surface",
                  "Sparse infill", "Internal solid infill", "Gap infill", "Bridge",
                  "Internal bridge", "Floating vertical shell", "Ironing"}
SUPPORT_FEATURES = {"Support", "Support interface", "Support transition"}
AIR_FEATURES = {"Bridge", "Overhang wall"}
# A bore or pocket is ringed by an outer wall. A space between infill lines is not a bore.
WALL_FEATURES = {"Outer wall", "Overhang wall"}
OTHER_FEATURES = {"Custom", "Prime tower", "Skirt", "Brim", "Skirt/Brim", "Wipe tower", "Purge"}
MOTION = {"G0", "G1", "G2", "G3", "G00", "G01", "G02", "G03"}
ARCS = {"G2", "G3", "G02", "G03"}
MOTION_WORD = re.compile(r"[A-Z][-+]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)")
Z_TOL_MM = 0.005

def _arc_points(x0, y0, x1, y1, i, j, cw, step=0.5):
    cx, cy = x0 + i, y0 + j
    r = math.hypot(i, j)
    a0, a1 = math.atan2(y0 - cy, x0 - cx), math.atan2(y1 - cy, x1 - cx)
    if cw and a1 >= a0:
        a1 -= 2 * math.pi
    if not cw and a1 <= a0:
        a1 += 2 * math.pi
    n = max(2, int(abs(a1 - a0) * r / step) + 1)
    return [(cx + r * math.cos(a), cy + r * math.sin(a)) for a in np.linspace(a0, a1, n)]


def read_gcode(path):
    """Read a plain G-code file or a Bambu archive with exactly one plate."""
    path = Path(path)
    if path.name.lower().endswith(".gcode.3mf"):
        try:
            with zipfile.ZipFile(path) as archive:
                plates = [name for name in archive.namelist() if re.fullmatch(r"Metadata/plate_\d+\.gcode", name)]
                if len(plates) != 1:
                    raise ValueError(f"expected one plate in the archive; found {len(plates)}")
                return archive.read(plates[0]).decode("utf-8-sig")
        except zipfile.BadZipFile as exc:
            raise ValueError(f"invalid G-code archive: {exc}") from exc
    if path.suffix.lower() != ".gcode":
        raise ValueError("expected a .gcode or single-plate .gcode.3mf file")
    return path.read_text(encoding="utf-8-sig")


@dataclass
class ToolpathLayer:
    z: float | None = None
    height: float | None = None
    starts_object: bool = False
    extrusions: list = field(default_factory=list)


def _number(text, line_number):
    value = float(text)
    if not math.isfinite(value):
        raise ValueError(f"line {line_number}: expected a finite number")
    return value


def bambu_toolpaths(gcode, *, allow_arcs=True):
    """Decode the measured subset of an annotated Bambu Studio slice."""
    layers, current = [], None
    x = y = None
    feature = width = None
    absolute_xy, relative_e, millimetres = True, False, True
    xy_arc, relative_centre = True, True
    has_model = False
    for line_number, raw in enumerate(gcode.splitlines(), 1):
        raw = raw.strip()
        if raw in ("; MACHINE_END_GCODE_START", "; EXECUTABLE_BLOCK_END"):
            break
        if raw == "; CHANGE_LAYER":
            current = ToolpathLayer()
            layers.append(current)
        elif raw.startswith("; Z_HEIGHT:") and current is not None:
            current.z = _number(raw.split(":", 1)[1], line_number)
        elif raw.startswith("; LAYER_HEIGHT:") and current is not None:
            current.height = _number(raw.split(":", 1)[1], line_number)
        elif raw.startswith("; FEATURE:"):
            feature = raw.split(":", 1)[1].strip()
        elif raw.startswith("; LINE_WIDTH:"):
            width = _number(raw.split(":", 1)[1], line_number)

        command = raw.split(";", 1)[0]
        words = command.split()
        if not words:
            continue
        op, *arguments = words
        if op in ("G90", "G91"):
            absolute_xy = op == "G90"
        elif op in ("M82", "M83"):
            relative_e = op == "M83"
        elif op in ("G20", "G21"):
            millimetres = op == "G21"
        elif op in ("G17", "G18", "G19"):
            xy_arc = op == "G17"
        elif op in ("G90.1", "G91.1"):
            relative_centre = op == "G91.1"
        elif op == "G92" and any(token.startswith(("X", "Y")) for token in arguments):
            if current is not None and feature not in OTHER_FEATURES:
                raise ValueError(f"line {line_number}: model paths reset the XY coordinates")
            x = y = None
        if op not in MOTION:
            if (current is not None and feature not in OTHER_FEATURES and op.upper().startswith("G")
                    and re.search(r"[XY][-+\d.]", command, re.I)):
                raise ValueError(f"line {line_number}: unsupported motion or compact G-code syntax")
            continue

        if current is not None and any(MOTION_WORD.fullmatch(word) is None for word in arguments):
            raise ValueError(f"line {line_number}: motion arguments must be separate letter-number words")
        coords = {token[0]: _number(token[1:], line_number)
                  for token in arguments if token[0] in "XYEIJR"}
        nx, ny = coords.get("X", x), coords.get("Y", y)
        if not absolute_xy:
            nx = x + coords.get("X", 0) if x is not None else None
            ny = y + coords.get("Y", 0) if y is not None else None
        arc = op in ARCS
        moving = ((x, y) != (nx, ny) or arc
                  or (not absolute_xy and (coords.get("X", 0) or coords.get("Y", 0))))
        deposition = moving and "E" in coords and (coords["E"] > 0 or not relative_e)
        if current is not None and deposition and feature not in OTHER_FEATURES:
            if feature not in MODEL_FEATURES and feature not in SUPPORT_FEATURES:
                raise ValueError(f"line {line_number}: missing or unrecognised Bambu feature {feature!r}")
            if current.z is None or current.z <= 0:
                raise ValueError(f"line {line_number}: missing positive Z_HEIGHT annotation")
            if not (absolute_xy and relative_e and millimetres):
                raise ValueError(f"line {line_number}: model paths require absolute XY in mm and relative extrusion (M83)")
            if None in (x, y, nx, ny):
                raise ValueError(f"line {line_number}: XY position before extrusion is unknown")
            if width is None or width <= 0:
                raise ValueError(f"line {line_number}: missing positive LINE_WIDTH annotation")
            points = [(x, y), (nx, ny)]
            if arc:
                if not (allow_arcs and xy_arc and relative_centre and "R" not in coords
                        and (coords.get("I", 0) or coords.get("J", 0))):
                    raise ValueError(f"line {line_number}: unsupported extrusion arc; disable arc fitting")
                points = _arc_points(x, y, nx, ny, coords.get("I", 0), coords.get("J", 0), op in {"G2", "G02"})
            current.extrusions.append((feature, width, points, coords["E"]))
            has_model |= feature in MODEL_FEATURES
        x, y = nx, ny

    if not has_model:
        raise ValueError("no recognised model extrusion in a Bambu-annotated layer")
    measured = [layer for layer in layers if layer.extrusions]
    previous_z = 0.0
    for layer in measured:
        if layer.height is None or layer.height <= 0:
            raise ValueError(f"missing positive LAYER_HEIGHT at Z={layer.z:g} mm")
        bottom = layer.z - layer.height
        layer.starts_object = abs(bottom) <= Z_TOL_MM
        if not layer.starts_object and abs(bottom - previous_z) > Z_TOL_MM:
            raise ValueError(f"layer at Z={layer.z:g} mm starts at {bottom:g} mm, "
                             f"above or below the previous surface at {previous_z:g} mm")
        previous_z = layer.z
    return measured


def toolpath_layers(gcode):
    """Layer heights, model and support polygons, and starts on the bed."""
    def area(groups):
        return unary_union([shapely.buffer(shapely.MultiLineString(paths), width / 2, quad_segs=2)
                            for width, paths in groups.items()])

    regions = []
    for layer in bambu_toolpaths(gcode):
        model, support, air, wall = (defaultdict(list) for _ in range(4))
        for feature, width, points, _ in layer.extrusions:
            paths = support if feature in SUPPORT_FEATURES else model
            paths[width].append(points)
            if feature in AIR_FEATURES:
                air[width].append(points)
            if feature in WALL_FEATURES:
                wall[width].append(points)
        regions.append((layer.z, solid_region(area(model), area(wall)), area(air), area(support),
                        layer.starts_object))
    return regions

def solid_region(model, walls, wall_bound=0.7):
    """The layer's solid cross-section from its toolpaths. Gaps between infill
    lines and empty infill cores are filled; a hole ringed by the outer wall (a
    bore, a pocket) is real and stays open, including one whose own wall ring
    sits inside an infill gap (a counterbore in a sparse region)."""
    edge = walls.buffer(0.05) if not walls.is_empty else Polygon()
    polys = _polys(model)
    filled, voids = [], []
    for p in polys:
        holes = []
        for ring in p.interiors:
            hole = Polygon(ring)
            if hole.area < 0.5 or edge.is_empty:
                continue
            if shapely.LineString(ring.coords).intersection(edge).length / ring.length >= wall_bound:
                holes.append(ring)
                voids.append(hole)
        filled.append(Polygon(p.exterior, holes))
    if not filled:
        return Polygon()
    void = unary_union(voids) if voids else Polygon()
    inside = [f for f in filled if not void.is_empty and f.within(void.buffer(1e-6))]
    outside = [f for f in filled if not (not void.is_empty and f.within(void.buffer(1e-6)))]
    solid = unary_union(outside)
    if not void.is_empty:
        solid = solid.difference(void)
    return unary_union([solid] + inside)


def analyse_gcode(gcode, *, tol=TOL, cantilever=CANTILEVER_MM, bridge=BRIDGE_MM, review=REVIEW_MM):
    """The support test on what will actually print: each layer's solid section,
    rebuilt from its toolpaths, against the section AND the support printed in
    the layer(s) below. Support up to 0.45 mm below counts (the slicer's top gap)."""
    layers = toolpath_layers(gcode)
    regions, prev_model, recent_support = [], None, []
    support_printed = False
    for z, model, air, support, starts_object in layers:
        if starts_object:
            # In sequential printing, each object starts again on the bed.
            prev_model, recent_support = None, []
        if prev_model is not None and not model.is_empty:
            under = unary_union([prev_model] + [s for zz, s in recent_support if z - zz <= 0.45 + 1e-6])
            supported = _grown(under, tol)
            # close the slivers between neighbouring lines, so one ledge is one region
            free = model.difference(supported).buffer(0.1, quad_segs=2).buffer(-0.1, quad_segs=2)
            for r in _polys(free):
                if r.area < MIN_AREA:
                    continue
                c = classify(r, supported, cantilever=cantilever, bridge=bridge)
                if c["kind"] != "floating" and c["reach_mm"] < 0.5 * cantilever:
                    continue
                c.update({"z_mm": round(z, 2), "area_mm2": round(r.area, 1),
                          "centre_xy": [round(v, 1) for v in r.representative_point().coords[0]], "_geom": r})
                regions.append(c)
        if not support.is_empty:
            support_printed = True
            recent_support.append((z, support))
            recent_support = recent_support[-4:]
        prev_model = model
    order = {"floating": 0, "broken bridge": 1, "cantilever": 2, "bridge": 3}
    regions.sort(key=lambda r: (not r["needs_support"], order[r["kind"]], -(r["span_mm"] or r["reach_mm"])))
    for r in regions:
        r["review"] = not r["needs_support"] and (r["kind"] == "broken bridge"
                                                   or (r["kind"] == "bridge" and r["span_mm"] > review))
    return {"needs_support": any(r["needs_support"] for r in regions),
            "review": [r for r in regions if r["review"]], "regions": regions, "shallow_slopes": [],
            "support_printed": support_printed, "layers": len(layers),
            "_footprint": unary_union([m for _, m, _, _, _ in layers[::max(1, len(layers) // 40)] if not m.is_empty]),
            "limits": {"tol_mm": tol, "cantilever_mm": cantilever, "bridge_span_mm": bridge,
                       "review_span_mm": review}}



def summary_line(name, res):
    need = [r for r in res["regions"] if r["needs_support"]]
    bridges = [r for r in res["regions"] if r["kind"] == "bridge" and not r["needs_support"]]
    review = res.get("review", [])
    bits = []
    if need:
        w = need[0]
        what = (f"{w['kind']} at Z{w['z_mm']}" + (f" span {w['span_mm']}" if w["span_mm"] else f" reach {w['reach_mm']}")
                + f" mm, {w['area_mm2']} mm² near {w['centre_xy']}")
        bits.append(f"NEEDS SUPPORT: {len(need)} region(s), worst {what}")
    slopes_need = [s for s in res["shallow_slopes"] if s["needs_support"]]
    if slopes_need:
        s = max(slopes_need, key=lambda p: p["run_mm"])
        bits.append(f"NEEDS SUPPORT: {len(slopes_need)} shallow slope(s), longest run {s['run_mm']} mm "
                    f"at {s['tilt_deg']} deg, Z{s['z_mm'][0]}-{s['z_mm'][1]}")
    if review:
        kinds = sorted({r.get("kind", "near-bed slope") for r in review})
        b = max(review, key=lambda r: r.get("span_mm") or r.get("run_mm") or 0)
        size = b.get("span_mm") or b.get("run_mm")
        bits.append(f"REVIEW: {len(review)} region(s) ({', '.join(kinds)}), largest {size} mm "
                    f"at Z{b['z_mm']} near {b['centre_xy']}: record a decision")
    elif bridges:
        b = max(bridges, key=lambda r: r["span_mm"])
        bits.append(f"{len(bridges)} short bridge(s), longest span {b['span_mm']} mm")
    return f"{name}: " + ("; ".join(bits) if bits else "no unsupported region beyond the limits")


def public(res):
    """The report without its geometry, for JSON."""
    strip = lambda d: {k: v for k, v in d.items() if not k.startswith("_")}
    out = strip(res)
    for key in ("regions", "review", "shallow_slopes"):
        out[key] = [strip(r) for r in res[key]]
    return out


def plot(report, out_png, only_flagged=True):
    """Support map: top view of each part, unsupported regions coloured by verdict."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.collections import PolyCollection
    from matplotlib.patches import Patch

    def flagged(res):
        return res["needs_support"] or res["review"] or (not only_flagged)
    items = [(n, r) for n, r in report.items() if flagged(r)]
    if not items:
        return None
    cols = min(3, len(items))
    rows = -(-len(items) // cols)
    fig, axes = plt.subplots(rows, cols, figsize=(6.2 * cols, 6.0 * rows), squeeze=False)
    for ax in axes.flat:
        ax.axis("off")
    for ax, (name, res) in zip(axes.flat, items):
        ax.axis("on")
        if "_mesh" in res:
            ax.add_collection(PolyCollection(res["_mesh"].triangles[:, :, :2], fc="#d9d9d9", ec="none", zorder=1))
        else:
            for p in _polys(res["_footprint"]):
                ax.fill(*p.exterior.xy, fc="#d9d9d9", ec="none", zorder=1)

        def draw(g, colour, label):
            for p in _polys(g):
                ax.fill(*p.exterior.xy, fc=colour, ec="k", lw=0.4, alpha=0.85, zorder=3)
                for hole in p.interiors:
                    ax.fill(*hole.xy, fc="#d9d9d9", ec="k", lw=0.4, zorder=4)
            if label:
                x, y = g.representative_point().coords[0]
                ax.annotate(label, (x, y), fontsize=7, zorder=5,
                            bbox=dict(boxstyle="round,pad=0.15", fc="white", ec="none", alpha=0.8))
        for r in res["regions"]:
            colour = "#d62728" if r["needs_support"] else "#ff9f1c" if r["review"] else "#f6e05e"
            size = f"span {r['span_mm']}" if r["span_mm"] else f"reach {r['reach_mm']}"
            label = f"Z{r['z_mm']} {r['kind']} {size}" if (r["needs_support"] or r["review"]) else None
            draw(r["_geom"], colour, label)
        for s in res["shallow_slopes"]:
            draw(s["_geom"], "#d62728" if s["needs_support"] else "#ff9f1c",
                 f"Z{s['z_mm'][0]}-{s['z_mm'][1]} slope {s['tilt_deg']}° run {s['run_mm']}")
        ax.set_aspect("equal")
        ax.autoscale_view()
        verdict = "NEEDS SUPPORT" if res["needs_support"] else "REVIEW" if res["review"] else "clear"
        ax.set_title(f"{name}: {verdict}", fontsize=10, color="#d62728" if res["needs_support"] else "k")
    fig.legend(handles=[Patch(fc="#d62728", label="needs support"), Patch(fc="#ff9f1c", label="review: record a decision"),
                        Patch(fc="#f6e05e", label="short bridge")], loc="lower center", ncol=3)
    fig.suptitle("Support map (top view in print orientation; regions with nothing under them)", fontsize=12)
    fig.tight_layout(rect=(0, 0.04, 1, 0.97))
    fig.savefig(out_png, dpi=90)
    plt.close(fig)
    return out_png


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("stl", nargs="*", type=Path, help="STL files in their print orientation")
    ap.add_argument("--gcode", type=Path, action="append", default=[],
                    help="Bambu-annotated .gcode or single-plate .gcode.3mf")
    ap.add_argument("--layer", type=float, default=LAYER)
    ap.add_argument("--tol", type=float, default=TOL)
    ap.add_argument("--cantilever", type=float, default=CANTILEVER_MM)
    ap.add_argument("--bridge", type=float, default=BRIDGE_MM)
    ap.add_argument("--review", type=float, default=REVIEW_MM)
    ap.add_argument("--json", type=Path, help="write the full report here")
    ap.add_argument("--png", type=Path, help="write a support map of every part with a finding")
    a = ap.parse_args(argv)
    if not a.stl and not a.gcode:
        ap.error("give STL files or --gcode")
    try:
        for output in (a.json, a.png):
            if output is not None:
                protect_inputs(output, [*a.stl, *a.gcode])
    except RuntimeError as exc:
        print(exc, file=sys.stderr)
        return 2
    report, worst = {}, 0
    for path in a.gcode:
        try:
            res = analyse_gcode(read_gcode(path), tol=a.tol, cantilever=a.cantilever, bridge=a.bridge,
                                review=a.review)
        except (ValueError, OSError, RuntimeError, shapely.errors.GEOSException) as exc:
            print(f"{path.name}: incomplete toolpath analysis: {exc}", file=sys.stderr)
            return 2
        report[path.name] = res
        print(summary_line(path.name, res) + ("" if res["support_printed"] else " [no support in this slice]"))
        worst = max(worst, int(res["needs_support"]))
    for path in a.stl:
        try:
            mesh = trimesh.load(path, force="mesh", process=False)
            res = analyse(mesh, layer=a.layer, tol=a.tol, cantilever=a.cantilever, bridge=a.bridge,
                          review=a.review)
        except (ValueError, OSError) as exc:
            print(f"{path.name}: error: {exc}", file=sys.stderr)
            return 2
        report[path.name] = res
        print(summary_line(path.name, res))
        worst = max(worst, int(res["needs_support"]))
    if a.json:
        a.json.write_text(json.dumps({k: public(v) for k, v in report.items()}, indent=1) + "\n")
    if a.png:
        plot(report, a.png)
    return worst


if __name__ == "__main__":
    sys.exit(main())
