"""Render a six-panel STL review sheet and screen it for print issues.

Usage: uv run scripts/preview.py part.stl [--output review.png] [--section AXIS=MM ...]

The sheet includes an isometric view, cross-section, face-on view and three
orthogonal views. Its colours distinguish geometry. The sheet shows the part
in its own coordinates without a simulated print surface or filament finish.
The default envelope check uses the Bambu Lab P2S build volume (256 mm cubed)
and assumes STL dimensions in millimetres. It does not check bed coordinates
or keep-outs for a slicer project.

For an off-centre hole, catch or wall, add up to three exact section planes.
For example, --section y=12.5 adds a section where Y equals 12.5 mm. A zero
exit means that the review ran and found no issue within these limited checks.
"""

import argparse
import sys
import tempfile
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import trimesh
from PIL import Image
from mpl_toolkits.mplot3d.art3d import Poly3DCollection
from artifacts import input_digest, protect_inputs
from inspect_mesh import load_mesh_exact, mesh_validation_issues, stl_integrity
import support_check

BUILD_VOLUME = (256, 256, 256)  # Bambu Lab P2S, mm

ORTHO_VIEWS = {
    "top": (90, -90),
    "front": (0, -90),
    "right": (0, 0),
}

# Requested section planes: the 3D->2D frame (right-handed, so nothing is
# mirrored), the drawn axes, and where the viewer stands.
SECTION_FRAMES = {
    "x": (np.array([[0, 1.0, 0, 0], [0, 0, 1.0, 0], [1.0, 0, 0, 0], [0, 0, 0, 1.0]]),
          "Y", "Z", "seen from +X"),
    "y": (np.array([[1.0, 0, 0, 0], [0, 0, 1.0, 0], [0, -1.0, 0, 0], [0, 0, 0, 1.0]]),
          "X", "Z", "seen from -Y (front)"),
    "z": (np.eye(4), "X", "Y", "seen from above"),
}
MAX_SECTIONS = 3


def parse_section(text: str) -> tuple[str, float]:
    """`y=12.5` -> ('y', 12.5); the plane where that coordinate equals the value, in mm."""
    axis, sep, value = text.partition("=")
    axis = axis.strip().lower()
    if not sep or axis not in SECTION_FRAMES:
        raise argparse.ArgumentTypeError(f"expected AXIS=MM with AXIS x, y or z, got {text!r}")
    try:
        number = float(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"section coordinate is not a number: {text!r}") from None
    if not np.isfinite(number):
        raise argparse.ArgumentTypeError(f"section coordinate is not finite: {text!r}")
    return axis, number


def _grid(pos):
    """add_subplot arguments: an int on the standard 2 x 3 sheet, else a SubplotSpec."""
    return (2, 3, pos) if isinstance(pos, int) else (pos,)


def _draw_polygons(ax, polys) -> None:
    from shapely.ops import unary_union

    merged = unary_union(polys)
    for poly in (merged.geoms if hasattr(merged, "geoms") else [merged]):
        xs, ys = poly.exterior.xy
        ax.fill(xs, ys, facecolor="#5a8fd0", edgecolor="#12325c", linewidth=0.7)
        for ring in poly.interiors:
            xi, yi = ring.xy
            ax.fill(xi, yi, facecolor="white", edgecolor="#12325c", linewidth=0.7)


def plane_section(mesh, axis: str, value: float):
    """Exact capped section where `axis` = `value`: (polygons, failure text or None).

    An empty list with no failure means the plane crosses no material there.
    """
    index = "xyz".index(axis)
    normal = np.zeros(3)
    normal[index] = 1.0
    origin = mesh.bounds.mean(axis=0)
    origin[index] = value
    sec = mesh.section(plane_origin=origin, plane_normal=normal)
    if sec is None:
        return [], None
    p2, _ = sec.to_2D(to_2D=SECTION_FRAMES[axis][0], check=False)
    found = [p for p in p2.polygons_full if p is not None]
    if not p2.is_closed or not found or any(not p.is_valid for p in found):
        return found, "open, missing or invalid contours"
    return found, None


def add_plane_section(fig, pos, mesh, axis: str, value: float) -> list[str]:
    """One requested exact section; an unusable cut is a visible, reported failure."""
    ax = fig.add_subplot(*_grid(pos))
    label = f"{axis}={value:g}"
    try:
        polys, failure = plane_section(mesh, axis, value)
    except Exception as exc:
        polys, failure = [], f"{type(exc).__name__}: {exc}"
    if polys:
        _draw_polygons(ax, polys)
    elif not failure:
        ax.text(0.5, 0.5, "no material in this plane", ha="center", transform=ax.transAxes)
    if failure:
        ax.text(0.02, 0.98, "INCOMPLETE section review", va="top", color="darkred",
                transform=ax.transAxes)
    _, horizontal, vertical, seen = SECTION_FRAMES[axis]
    ax.set_aspect("equal")
    ax.grid(alpha=0.3, linewidth=0.5)
    ax.set_title(f"SECTION {axis.upper()}={value:g} mm — exact plane, {seen}", fontsize=9)
    ax.set_xlabel(horizontal)
    ax.set_ylabel(vertical)
    return [f"review incomplete: section {label} ({failure})"] if failure else []


def add_mesh_axes(fig, pos, mesh, colors, elev, azim, title):
    ax = fig.add_subplot(*_grid(pos), projection="3d")
    ax.add_collection3d(
        Poly3DCollection(mesh.vertices[mesh.faces], facecolors=colors, edgecolor="none")
    )
    lo, hi = mesh.bounds
    center, span = (lo + hi) / 2, (hi - lo).max() * 0.6
    ax.set_xlim(center[0] - span, center[0] + span)
    ax.set_ylim(center[1] - span, center[1] + span)
    ax.set_zlim(center[2] - span, center[2] + span)
    ax.set_box_aspect((1, 1, 1))
    ax.view_init(elev=elev, azim=azim)
    ax.set_title(title)
    ax.set_xlabel("X")
    ax.set_ylabel("Y")
    ax.set_zlabel("Z")


def add_cross_section(fig, pos, mesh) -> list[str]:
    """A composite center section that exposes internal features."""
    ax = fig.add_subplot(*_grid(pos))
    # The slice lies in the XZ plane. Identity would project it onto XY and
    # collapse it to a line, so map x->x, z->y explicitly.
    xz = np.array([[1.0, 0, 0, 0],
                   [0, 0, 1.0, 0],
                   [0, -1.0, 0, 0],
                   [0, 0, 0, 1.0]])
    lo, hi = mesh.bounds
    centre = (lo + hi) / 2
    span = (hi[1] - lo[1]) * 0.02          # sweep ~2% of the part's depth

    # Sweep nearby planes and union contours to show the solid envelope.
    # Use an exact section when a particular slot or bore matters.
    polys, failures = [], []
    for dy in np.linspace(-span, span, 9):
        try:
            sec = mesh.section(plane_origin=[centre[0], centre[1] + dy, centre[2]],
                               plane_normal=[0, 1, 0])
            if sec is None:
                continue
            p2, _ = sec.to_2D(to_2D=xz, check=False)
            found = [p for p in p2.polygons_full if p is not None]
            if not p2.is_closed or not found or any(not p.is_valid for p in found):
                raise ValueError("section has open, missing or invalid contours")
            polys += found
        except Exception as exc:
            failures.append(type(exc).__name__)

    if polys:
        _draw_polygons(ax, polys)
    else:
        failures.append("no usable sections")
        ax.text(0.5, 0.5, "section unavailable", ha="center", transform=ax.transAxes)
    if failures:
        ax.text(0.02, 0.98, "INCOMPLETE section review", va="top", color="darkred",
                transform=ax.transAxes)
    ax.set_aspect("equal")
    ax.grid(alpha=0.3, linewidth=0.5)
    ax.set_title("CROSS-SECTION — solid envelope, perforations filled", fontsize=9)
    ax.set_xlabel("X")
    ax.set_ylabel("Z")
    return ([f"review incomplete: cross-section ({len(failures)} failed sample(s); "
             f"{', '.join(sorted(set(failures)))})"] if failures else [])


def render(mesh: trimesh.Trimesh, out_png: Path, title: str, sections=()) -> list[str]:
    # Simple lambert shading from face normals for the orthographic views
    light = np.array([0.4, -0.6, 0.7])
    light = light / np.linalg.norm(light)
    intensity = np.clip(mesh.face_normals @ light, 0, 1) * 0.65 + 0.3
    colors = np.outer(intensity, np.array([0.35, 0.55, 0.85]))

    if len(sections) > MAX_SECTIONS:
        raise ValueError(f"at most {MAX_SECTIONS} sections fit the sheet's extra row")
    # Without requested sections the sheet is the standard 2 x 3 layout, unchanged.
    rows = 3 if sections else 2
    fig = plt.figure(figsize=(18, 6 * rows))
    if sections:
        # One 6-column grid, so every row divides evenly (tight_layout refuses
        # mixed 3- and 2-column specs): the six panels span two columns each.
        grid = fig.add_gridspec(3, 6)
        cell = lambda i: grid[(i - 1) // 3, 2 * ((i - 1) % 3):2 * ((i - 1) % 3) + 2]
    else:
        cell = lambda i: i

    add_mesh_axes(fig, cell(1), mesh, colors, 30, -60, "Isometric")
    issues = add_cross_section(fig, cell(2), mesh)
    add_mesh_axes(fig, cell(3), mesh, colors, 90, -90, "Face-on down the print axis")
    for i, (view_name, (elevation, azimuth)) in enumerate(ORTHO_VIEWS.items(), 4):
        add_mesh_axes(fig, cell(i), mesh, colors, elevation, azimuth, view_name)

    # The section row is shared out across the full sheet width: one plane gets
    # all 1800 px, so a 1.5 mm wall on a 200 mm part is legible, not 6 px wide.
    width = 6 // len(sections) if sections else 0
    for j, (axis, value) in enumerate(sections):
        issues += add_plane_section(fig, grid[2, j * width:(j + 1) * width], mesh, axis, value)

    fig.suptitle(title, fontsize=14)
    fig.tight_layout()
    fig.savefig(out_png, dpi=100)
    plt.close(fig)
    return issues


def printability_audit(mesh) -> list[str]:
    """Report sampled support risks and incomplete checks; never certify a print.

    Sampling is at 0.2 mm with a first sample inside even a thinner part. Small
    features between sample planes can be missed. Slicer and human review remain
    necessary. Invalid meshes cannot produce trustworthy polygon sections.
    """
    issues = mesh_validation_issues(mesh)
    if issues:
        return issues + ['audit incomplete: structural mesh checks failed']
    try:
        return _printability_audit(mesh)
    except Exception as exc:
        return [f'audit incomplete: {type(exc).__name__}: {exc}']


def _printability_audit(mesh) -> list[str]:
    """Find sampled geometry risks in this orientation.

    The slicer's `support_used` flag is NOT this check: it only says whether
    supports were GENERATED, and generation is off by default — so unsupported
    geometry slices "clean" and then prints into thin air. That is exactly how
    a lid shipped with a 50x24 mm panel bridging over ten tiny letter pillars.

    Reports (a) floating islands: a layer region with no material beneath it,
    and (b) near-horizontal ceilings, which need a bridge.
    """
    from shapely.ops import unary_union

    issues = []
    zmin, zmax = mesh.bounds[0][2], mesh.bounds[1][2]
    if zmin < -1e-6:
        issues.append(f'geometry extends below the Z=0 bed (min Z={zmin:.3f} mm)')
    elif zmin > 1e-6:
        issues.append(f'geometry floats above the Z=0 bed (min Z={zmin:.3f} mm)')

    def polys_at(z):
        sec = mesh.section(plane_origin=[0, 0, z], plane_normal=[0, 0, 1])
        if sec is None:
            return []
        # MUST pass an explicit frame. Bare to_2D() fits a plane to each
        # section INDEPENDENTLY and picks its own in-plane origin/rotation, so
        # consecutive layers come back in different 2D frames and the overlap
        # test compares misaligned coordinates. That reported 272 phantom
        # islands on a plain revolved shell. Identity keeps every layer in
        # world XY, which is the only frame in which "is there material
        # underneath" means anything.
        p2, _ = sec.to_2D(to_2D=np.eye(4), check=False)
        src = p2.polygons_full if hasattr(p2, "polygons_full") else p2.polygons_closed
        polys = [p for p in src if p is not None]
        if not p2.is_closed or not polys or any(not p.is_valid for p in polys):
            raise ValueError(f'section at Z={z:.3f} has open, missing or invalid contours')
        return polys

    # Compare each region with the layer below. Estimate the unsupported
    # distance as 2 * area / perimeter, which is approximately the width of
    # a long strip. An area fraction for the whole layer can hide a long ledge.
    prev, ledges, layer, section_count, floating = None, [], 0.2, 0, []
    if (zmax - zmin) / layer > 2000:
        return issues + ['audit incomplete: more than 2000 sample layers required']
    start = zmin + min(layer / 2, (zmax - zmin) / 2)
    for z in np.arange(start, zmax, layer):
        cur = polys_at(z)
        if cur:
            section_count += 1
            if prev is not None:
                below = unary_union(prev).buffer(0.02)
                for poly in cur:
                    if not poly.intersects(below):
                        floating.append((z, poly.area))
                unsup = unary_union(cur).difference(below)
                if not unsup.is_empty and unsup.area > 0.5:
                    per = unsup.length
                    reach = 2 * unsup.area / per if per > 0 else 0.0
                    frac = 1 - unsup.area / max(unary_union(cur).area, 1e-9)
                    ledges.append((z, unsup.area, reach, frac))
        # Empty sections represent an actual air gap. Keeping the preceding
        # nonempty section here falsely supports a detached part many mm above it.
        prev = cur
    if not section_count:
        issues.append('audit incomplete: no usable horizontal sections')
    if floating:
        z, area = floating[0]
        issues.append(f'floating island: {len(floating)} sampled region(s) have no '
                      f'material in the preceding layer; first at Z={z:.3f} mm '
                      f'({area:.3f} mm2)')

    if ledges:
        ledges.sort(key=lambda t: -t[2])          # worst reach first
        bad = [l for l in ledges if l[2] > 0.8 and l[1] > 3.0]
        if bad:
            z0, a, w, f = bad[0]
            issues.append(
                f"{len(bad)} unsupported ledge(s) — worst reaches {w:.2f} mm out "
                f"over air at z={z0:.1f} mm ({a:.0f} mm2, layer only {f * 100:.0f}% "
                f"supported). Overhang >0.8 mm strings; a thin supported ring is "
                f"also a structural neck")
        print("note: widest unsupported reach per layer (worst 3) — "
              + ", ".join(f"{w:.2f} mm at z={z0:.1f}" for z0, a, w, f in ledges[:3]))

    # Judge ceilings by CONNECTED PATCHES, not single facets: tessellation can
    # shred a wide flat ceiling into slivers that each duck a per-facet
    # threshold (a Ø5.6 horizontal bore once hid a ~200 mm2 crown that way),
    # while debossed text is thousands of narrow glyph patches that bridge
    # trivially. Per patch, estimate the span that must bridge as
    # 2*area/perimeter (= strip width for long strips, D/4 for discs):
    # > 4 mm is a real unsupported span; 2-4 mm bridges but sags (note only).
    n, cen = mesh.face_normals, mesh.triangles_center
    ceiling = (n[:, 2] < -0.95) & (cen[:, 2] > zmin + 0.5)
    if ceiling.any():
        patches = mesh.submesh([np.where(ceiling)[0]], append=True).split(
            only_watertight=False)
        bad, saggy = [], []
        for p in patches:
            try:
                perim = p.outline().length
            except Exception as exc:
                issues.append(f'audit incomplete: ceiling outline failed ({type(exc).__name__})')
                continue
            if perim <= 0:
                issues.append('audit incomplete: ceiling patch has no measurable boundary')
                continue
            w_est = 2 * p.area / perim
            if w_est > 4.0 and p.area > 5.0:
                bad.append((p.area, w_est))
            elif w_est > 2.0 and p.area > 10.0:
                saggy.append((p.area, w_est))
        if bad:
            a, w = max(bad)
            issues.append(
                f"unsupported ceiling: {len(bad)} flat patch(es), worst "
                f"{a:.0f} mm2 spanning ~{w:.1f} mm — needs bridging or support")
        elif saggy:
            a, w = max(saggy)
            print(f"note: {len(saggy)} ceiling patch(es) span 2-4 mm (worst "
                  f"{a:.0f} mm2, ~{w:.1f} mm) — bridging performance is unverified; "
                  f"inspect the slice and consider a teardrop/chamfer")
    return issues


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('path', type=Path)
    parser.add_argument('--output', type=Path, help='review PNG destination (default: beside mesh)')
    parser.add_argument('--skip-audit', action='store_true',
                        help='render only; exits nonzero because the support audit is unknown')
    parser.add_argument('--section', action='append', type=parse_section, default=[],
                        metavar='AXIS=MM',
                        help=f'add an exact section where x, y or z equals MM (repeat, up to '
                             f'{MAX_SECTIONS}); choose a plane through the interface, not exactly on a face')
    args = parser.parse_args(argv)
    if len(args.section) > MAX_SECTIONS:
        parser.error(f'at most {MAX_SECTIONS} --section planes fit the review sheet')
    stl_path = args.path
    out_png = args.output or stl_path.resolve().with_suffix('.png')
    try:
        protect_inputs(out_png, [stl_path])
        source_digest = input_digest(stl_path)
        output_digest = input_digest(out_png) if out_png.is_file() else None
        integrity = stl_integrity(stl_path)
        if integrity['status'] == 'incomplete':
            print(f"ERROR: {integrity['detail']}")
            return 2
        mesh = load_mesh_exact(stl_path)
    except Exception as exc:
        print(f'ERROR: mesh inspection incomplete ({type(exc).__name__}: {exc})')
        return 2

    structural_issues = mesh_validation_issues(mesh)
    problems = list(structural_issues)
    if not len(mesh.faces) or not len(mesh.vertices) or not np.isfinite(mesh.vertices).all():
        for problem in problems:
            print(f'WARNING: {problem}')
        print('Review incomplete: mesh cannot be rendered or audited reliably.')
        return 1
    for axis, value in args.section:
        lo, hi = mesh.bounds[:, "xyz".index(axis)]
        if not lo < value < hi:
            # Refuse before rendering: a sheet with an empty panel looks like a reviewed one.
            print(f'ERROR: section {axis}={value:g} lies outside the part '
                  f'({axis} {lo:.3f} to {hi:.3f} mm); no review written')
            return 2
    if integrity['status'] == 'not_checked':
        problems.append(f"source integrity incomplete: {integrity['detail']}")
    if args.skip_audit:
        problems.append('audit incomplete: explicitly skipped; support risks are unknown')
    else:
        try:
            problems.extend(printability_audit(mesh))
        except Exception as exc:
            problems.append(f'audit incomplete: {type(exc).__name__}: {exc}')

    # Keep the support verdict visible on the review sheet.
    support_verdict = 'support check not run'
    if not args.skip_audit and not structural_issues and abs(mesh.bounds[0][2]) <= 0.05:
        try:
            sres = support_check.analyse(mesh)
            line = support_check.summary_line(stl_path.stem, sres).split(': ', 1)[1]
            support_verdict = ('NEEDS SUPPORT' if sres['needs_support'] else
                               'support: REVIEW bridges' if sres['review'] else 'support: none needed')
            if sres['needs_support'] or sres['review']:
                problems.append(f'support check: {line}')
                map_png = out_png.with_name(out_png.stem + '_support.png')
                support_check.plot({stl_path.stem: sres}, map_png)
                print(f'support map: {map_png}')
        except Exception as exc:
            problems.append(f'support check incomplete: {type(exc).__name__}: {exc}')
            support_verdict = 'support check INCOMPLETE'

    size = mesh.extents
    if any(s > b + 1e-6 for s, b in zip(size, BUILD_VOLUME)):
        problems.append(
            f'exceeds P2S build volume {BUILD_VOLUME}: {size[0]:.1f} x {size[1]:.1f} x {size[2]:.1f}'
        )
    if mesh.bounds[0][2] < -1e-6:
        problems.append(f'geometry extends below Z=0 (min Z={mesh.bounds[0][2]:.3f} mm)')
    elif mesh.bounds[0][2] > 1e-6:
        problems.append(f'geometry floats above Z=0 (min Z={mesh.bounds[0][2]:.3f} mm)')
    if mesh.bounds[1][2] > BUILD_VOLUME[2] + 1e-6:
        problems.append(f'geometry extends above P2S maximum Z={BUILD_VOLUME[2]} mm')

    volume_text = (f'{mesh.volume / 1000:.1f} cm3'
                   if mesh.is_volume and not structural_issues else 'volume unverified')
    title = (
        f'{stl_path.stem}  |  {size[0]:.1f} x {size[1]:.1f} x {size[2]:.1f} mm  |  '
        f'{volume_text}  |  {len(mesh.faces)} tris  |  '
        f"{'watertight' if mesh.is_watertight else 'NOT WATERTIGHT'}  |  {support_verdict}"
    )
    try:
        out_png.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix='.preview-', dir=out_png.parent) as directory:
            staged = Path(directory) / 'review.png'
            problems.extend(render(mesh, staged, title, sections=args.section) or [])
            with Image.open(staged) as image:
                if image.format != 'PNG':
                    raise ValueError('renderer did not produce a PNG review')
                image.verify()
            with Image.open(staged) as image:
                image.load()
            protect_inputs(out_png, [stl_path])
            if input_digest(stl_path) != source_digest:
                raise RuntimeError('input mesh changed during review; previous output preserved')
            current_output_digest = input_digest(out_png) if out_png.is_file() else None
            if current_output_digest != output_digest:
                raise RuntimeError('review output changed during rendering; previous output preserved')
            if out_png.exists():
                staged.chmod(out_png.stat().st_mode & 0o777)
            staged.replace(out_png)
        print(f'preview: {out_png}')
    except Exception as exc:
        problems.append(f'review incomplete: render failed ({type(exc).__name__}: {exc})')
    print(title)
    print('Limits: sampled support checks at 0.2 mm; no self-intersection check and no wall '
          'thickness here (inspect_mesh.py --walls measures it). A clean review does not establish '
          'printability; inspect the slice and review sheet.')
    for problem in dict.fromkeys(problems):
        print(f'WARNING: {problem}')
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
