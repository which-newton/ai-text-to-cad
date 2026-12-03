"""Read-only mesh diagnostics; manifold checks do not establish printability.

Usage: python scripts/inspect_mesh.py model.stl [--json] [--walls [--wall-samples N]]
Exit 0: basic checks passed; 1: geometry issues; 2: incomplete/unreadable input.
Coordinates are reported in assumed millimetres (STL does not encode units).
--walls adds a sampled wall-thickness measurement. It reports facts, never a
pass/fail verdict; compare it with the project's wall requirement and the slice.
"""

import argparse
import json
from pathlib import Path
import struct

import numpy as np
import trimesh


LIMITATIONS = [
    'Coordinates assume millimetres; STL does not encode units.',
    'No self-intersection, overlapping-shell, support or printer-fit check; '
    'wall thickness only with --walls, as a sampled measurement.',
    'Disconnected negative or zero-volume shells need review; cavity containment is not checked.',
    'Watertightness and positive signed volume do not establish printability or physical fit.',
    'Counts use exact coordinate equality; no vertices are moved and no faces are repaired.',
]


def stl_integrity(path: Path) -> dict:
    """Check the binary STL byte count before a tolerant parser can hide damage."""
    if path.suffix.lower() != '.stl':
        return {'format': path.suffix.lower().lstrip('.'), 'status': 'not_applicable'}
    size = path.stat().st_size
    with path.open('rb') as stream:
        prefix = stream.read(1024)
    # Binary STL headers may also start with 'solid'. ASCII requires actual text
    # syntax beyond the header; binary facet floats normally contain NUL bytes.
    ascii_stl = (prefix.lstrip().lower().startswith(b'solid') and b'\x00' not in prefix
                 and (b'facet' in prefix.lower() or b'endsolid' in prefix.lower()))
    if ascii_stl:
        return {'format': 'ascii_stl', 'status': 'not_checked',
                'detail': 'ASCII completeness is not checked; geometry parsing only.'}
    if size < 84:
        return {'format': 'binary_stl', 'status': 'incomplete', 'actual_bytes': size,
                'detail': 'Binary STL header/count is incomplete.'}
    declared = struct.unpack_from('<I', prefix, 80)[0]
    expected = 84 + 50 * declared
    status = 'complete' if size == expected else 'incomplete'
    return {'format': 'binary_stl', 'status': status, 'declared_triangles': declared,
            'expected_bytes': expected, 'actual_bytes': size,
            'detail': ('Header triangle count matches file size.' if status == 'complete'
                       else 'File size does not match the binary STL triangle count.')}


def load_mesh_exact(path: Path) -> trimesh.Trimesh:
    """Load without sanitization, then share only bit-identical vertex positions."""
    mesh = trimesh.load_mesh(path, process=False)
    if not isinstance(mesh, trimesh.Trimesh):
        raise ValueError('input did not contain a single mesh')
    if len(mesh.vertices) and np.isfinite(mesh.vertices).all():
        vertices, inverse = np.unique(np.asarray(mesh.vertices), axis=0, return_inverse=True)
        mesh = trimesh.Trimesh(vertices=vertices, faces=inverse[mesh.faces], process=False)
    return mesh


def shell_orientation_issues(mesh) -> list[str]:
    """Check closed-shell signs without allocating a separate mesh per shell.

    Call only after the finite/watertight/winding/aggregate-volume checks pass.
    An inner cavity boundary legitimately has negative volume. Without a robust
    containment check, neither that case nor an inverted external shell earns
    a clean verdict; no shell is flipped, removed or declared invalid here.
    """
    try:
        labels = trimesh.graph.connected_component_labels(
            mesh.face_adjacency, node_count=len(mesh.faces))
        _, first = np.unique(labels, return_index=True)
        if len(first) < 2:
            return []
        # Shift each shell to a vertex on that shell to avoid cancellation from
        # large world coordinates. Chunk the tetrahedral sums to bound memory.
        origins = mesh.vertices[mesh.faces[first, 0]]
        volumes = np.zeros(len(first), dtype=np.float64)
        absolute_sums = np.zeros(len(first), dtype=np.float64)
        for start in range(0, len(mesh.faces), 65536):
            stop = min(start + 65536, len(mesh.faces))
            shell = labels[start:stop]
            triangles = mesh.vertices[mesh.faces[start:stop]] - origins[shell, None, :]
            contributions = np.einsum(
                'ij,ij->i', triangles[:, 0],
                np.cross(triangles[:, 1], triangles[:, 2])) / 6.0
            volumes += np.bincount(shell, weights=contributions, minlength=len(first))
            absolute_sums += np.bincount(shell, weights=np.abs(contributions), minlength=len(first))
        tolerance = 64 * np.finfo(np.float64).eps * absolute_sums
        finite = np.isfinite(volumes) & np.isfinite(tolerance)
        negative = int(np.count_nonzero(finite & (volumes < -tolerance)))
        uncertain = int(np.count_nonzero(~finite | (np.abs(volumes) <= tolerance)))
        if negative or uncertain:
            return [f'shell orientation incomplete: {negative} negative-volume and '
                    f'{uncertain} zero/uncertain-volume closed shell(s); these may be '
                    'cavity boundaries or inverted disconnected geometry. '
                    'Containment needs review; solid volume is unverified']
    except Exception as exc:
        return [f'shell orientation incomplete: {type(exc).__name__}: {exc}']
    return []


def mesh_validation_issues(mesh) -> list[str]:
    """Basic structural checks only; do not infer support or printer readiness."""
    if not isinstance(mesh, trimesh.Trimesh):
        return ['input is not a triangle mesh']
    if not len(mesh.vertices) or not len(mesh.faces):
        return ['mesh is empty']
    if not np.isfinite(mesh.vertices).all():
        return ['mesh contains non-finite vertex coordinates']
    issues = []
    if not mesh.is_watertight:
        issues.append('mesh is not watertight; solid volume is unverified')
    if not mesh.is_winding_consistent:
        issues.append('mesh winding is inconsistent')
    volume = float(mesh.volume)
    if not np.isfinite(volume) or volume <= 0:
        issues.append('mesh has no finite positive signed volume')
    if not mesh.is_volume and not issues:
        issues.append('mesh does not bound a consistent positive volume')
    if not issues:
        issues.extend(shell_orientation_issues(mesh))
    return issues


WALL_LIMITATIONS = [
    'Wall thickness is sampled: a feature smaller than the sample spacing can be missed, '
    'so min_mm is the thinnest SAMPLE, not a guaranteed minimum. Raise --wall-samples for small features.',
    'Thickness is measured along each face normal. Walls tapering more than the allowed '
    'deviation per side are counted as edge readings, not walls.',
    'A thin wall in the mesh is not a thin printed wall, and a thick one is not a solid one: '
    'check the slice for wall loops, gap fill and dropped features.',
]


def wall_thickness(mesh, samples: int = 20000, max_deviation_deg: float = 30.0,
                   seed: int = 0, site_spacing_mm: float = 2.0) -> dict:
    """Sampled wall thickness: a ray inward from uniform surface points to the far face.

    Method after text-to-cad's dfam-check (Thompson Labs LLC, MIT).

    * Points are sampled uniformly ON the triangles. Sampling triangle centres
      gives a flat CAD mesh only as many distinct points as it has triangles.
    * A reading counts as a wall only when the far face is within
      `max_deviation_deg` of antiparallel to the near one. Near any acute
      convex edge (a chamfer meeting a face, a sloped top meeting a wall) the
      inward ray reaches the neighbouring face almost at once. Those hits
      are reported separately as edge readings.
    * Rays are cast against the WHOLE mesh. Splitting into bodies first makes
      an enclosed cavity's shell a separate body, so the outer wall's ray would
      pass through the void. Bodies are attributed afterwards, for reporting.
      A closed body's inward ray always meets its own far face first, so a
      clearance gap between bodies is never read as a wall.
    """
    if samples < 1:
        raise ValueError('samples must be positive')
    points, faces = trimesh.sample.sample_surface(mesh, int(samples), seed=seed)
    normals = mesh.face_normals[faces]
    origins = points - normals * 1e-4
    hits, ray_index, hit_faces = mesh.ray.intersects_location(
        ray_origins=origins, ray_directions=-normals, multiple_hits=False)
    # Measure from the surface point, not the nudged origin, or every wall reads 1e-4 mm short.
    thickness = np.linalg.norm(hits - points[ray_index], axis=1)
    cosine = np.einsum('ij,ij->i', normals[ray_index], -mesh.face_normals[hit_faces])
    deviation = np.degrees(np.arccos(np.clip(cosine, -1.0, 1.0)))
    usable = np.isfinite(thickness) & (thickness > 1e-3)
    wall = usable & (deviation <= max_deviation_deg)
    labels = trimesh.graph.connected_component_labels(mesh.face_adjacency, node_count=len(mesh.faces))
    report = {
        'status': 'measured', 'method': 'inward ray from uniform surface samples, whole mesh',
        'samples': int(samples), 'seed': seed, 'max_deviation_deg': max_deviation_deg,
        'rays_without_hit': int(samples - len(ray_index)),
        'wall_readings': int(wall.sum()), 'edge_readings': int((usable & ~wall).sum()),
        'limitations': list(WALL_LIMITATIONS),
    }
    if not wall.any():
        report['status'] = 'incomplete'
        report['detail'] = 'no ray met an opposite face within the allowed deviation'
        return report
    t, at = thickness[wall], points[ray_index][wall]
    body = labels[faces[ray_index]][wall]
    report.update(min_mm=float(t.min()), p05_mm=float(np.percentile(t, 5)),
                  p25_mm=float(np.percentile(t, 25)), median_mm=float(np.median(t)))
    sites = []
    for k in np.argsort(t, kind='stable'):
        if all(np.linalg.norm(at[k] - np.array(s['location_mm'])) > site_spacing_mm for s in sites):
            sites.append({'thickness_mm': round(float(t[k]), 3),
                          'location_mm': [round(float(v), 2) for v in at[k]], 'body': int(body[k])})
            if len(sites) == 8:
                break
    report['thinnest_sites'] = sites
    per_body = []
    for b in np.unique(body):
        tb = t[body == b]
        per_body.append({'body': int(b), 'wall_readings': int(len(tb)), 'min_mm': round(float(tb.min()), 3),
                         'p05_mm': round(float(np.percentile(tb, 5)), 3),
                         'median_mm': round(float(np.median(tb)), 3)})
    report['body_count'] = int(labels.max() + 1) if len(labels) else 0
    report['per_body'] = sorted(per_body, key=lambda r: r['min_mm'])
    return report


def inspect_mesh_file(path: Path, walls: bool = False, wall_samples: int = 20000) -> dict:
    """Return JSON-safe diagnostics without splitting into components or editing."""
    report = {'path': str(path.resolve()), 'status': 'inconclusive', 'issues': [],
              'limitations': list(LIMITATIONS), 'stl_integrity': None,
              'triangle_count': None, 'vertex_count': None, 'finite_coordinates': None,
              'bounds_mm': None, 'dimensions_mm': None, 'watertight': None,
              'winding_consistent': None, 'positive_volume': None,
              'signed_volume_mm3': None, 'volume_mm3': None,
              'boundary_edge_count': None, 'nonmanifold_edge_count': None,
              'zero_area_face_count': None, 'duplicate_face_count': None,
              'wall_thickness': None}
    try:
        report['file_bytes'] = path.stat().st_size
        integrity = stl_integrity(path)
        report['stl_integrity'] = integrity
        if integrity['status'] == 'incomplete':
            report['issues'].append(integrity['detail'])
            return report
        mesh = load_mesh_exact(path)
        report.update(triangle_count=len(mesh.faces), vertex_count=len(mesh.vertices),
                      finite_coordinates=bool(np.isfinite(mesh.vertices).all()))
        report['issues'].extend(mesh_validation_issues(mesh))
        if not len(mesh.faces) or not len(mesh.vertices) or not report['finite_coordinates']:
            report['status'] = 'issues_found'
            return report
        volume = float(mesh.volume)
        valid_volume = bool(not report['issues'] and mesh.is_volume
                            and np.isfinite(volume) and volume > 0)
        report.update(bounds_mm=mesh.bounds.tolist(), dimensions_mm=mesh.extents.tolist(),
                      watertight=bool(mesh.is_watertight),
                      winding_consistent=bool(mesh.is_winding_consistent),
                      positive_volume=valid_volume,
                      signed_volume_mm3=volume if np.isfinite(volume) else None,
                      volume_mm3=volume if valid_volume else None)
        # Sorting edge pairs is bounded by the source triangle count. Avoid split(),
        # which can construct thousands of objects for damaged downloaded meshes.
        edges = np.sort(mesh.faces[:, [0, 1, 1, 2, 2, 0]].reshape(-1, 2), axis=1)
        _, counts = np.unique(edges, axis=0, return_counts=True)
        report['boundary_edge_count'] = int(np.count_nonzero(counts == 1))
        report['nonmanifold_edge_count'] = int(np.count_nonzero(counts > 2))
        report['zero_area_face_count'] = int(np.count_nonzero(mesh.area_faces == 0))
        unique_faces = np.unique(np.sort(mesh.faces, axis=1), axis=0)
        report['duplicate_face_count'] = int(len(mesh.faces) - len(unique_faces))
        if report['zero_area_face_count']:
            report['issues'].append(f"{report['zero_area_face_count']} zero-area faces")
        if report['duplicate_face_count']:
            report['issues'].append(f"{report['duplicate_face_count']} duplicate faces")
        report['status'] = 'issues_found' if report['issues'] else 'basic_checks_passed'
        if report['issues'] and all(issue.startswith('shell orientation incomplete:')
                                    for issue in report['issues']):
            report['status'] = 'inconclusive'
        if integrity['status'] == 'not_checked':
            report['limitations'].append(integrity['detail'])
            if not report['issues']:
                report['status'] = 'inconclusive'
        if walls:
            _add_walls(report, mesh, wall_samples)
    except Exception as exc:
        report['issues'].append(f'inspection incomplete: {type(exc).__name__}: {exc}')
        report['status'] = 'inconclusive' if report['status'] == 'basic_checks_passed' else report['status']
    return report


def _add_walls(report: dict, mesh, samples: int) -> None:
    """Measure walls only where inward normals are trustworthy; never pass silently."""
    if not (mesh.is_watertight and mesh.is_winding_consistent):
        report['wall_thickness'] = {'status': 'not_measured',
                                    'detail': 'needs a watertight mesh with consistent winding'}
        report['issues'].append('wall thickness not measured: mesh is not watertight and consistently wound')
        return
    try:
        result = wall_thickness(mesh, samples)
    except Exception as exc:
        result = {'status': 'incomplete', 'detail': f'{type(exc).__name__}: {exc}'}
    report['wall_thickness'] = result
    if result['status'] != 'measured':
        report['issues'].append(f"wall thickness incomplete: {result.get('detail', result['status'])}")
        if report['status'] == 'basic_checks_passed':
            report['status'] = 'inconclusive'


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('path', type=Path)
    parser.add_argument('--json', action='store_true', help='emit one JSON object')
    parser.add_argument('--walls', action='store_true',
                        help='also measure sampled wall thickness (facts only, no verdict)')
    parser.add_argument('--wall-samples', type=int, default=20000,
                        help='surface samples for --walls (default 20000; raise for small features)')
    args = parser.parse_args(argv)
    if args.wall_samples < 1:
        parser.error('--wall-samples must be positive')
    report = inspect_mesh_file(args.path, walls=args.walls, wall_samples=args.wall_samples)
    if args.json:
        print(json.dumps(report, indent=2, allow_nan=False))
    else:
        print(f"{report['path']}: {report['status']}")
        for key in ('triangle_count', 'vertex_count', 'bounds_mm', 'dimensions_mm',
                    'watertight', 'winding_consistent', 'signed_volume_mm3',
                    'boundary_edge_count', 'nonmanifold_edge_count',
                    'zero_area_face_count', 'duplicate_face_count'):
            print(f'  {key}: {report[key]}')
        print(f"  stl_integrity: {report['stl_integrity']}")
        walls = report['wall_thickness']
        if walls and walls.get('status') == 'measured':
            print(f"  walls: min {walls['min_mm']:.3f}  p05 {walls['p05_mm']:.3f}  "
                  f"median {walls['median_mm']:.3f} mm from {walls['wall_readings']} wall readings "
                  f"({walls['edge_readings']} acute-edge readings excluded, "
                  f"{walls['rays_without_hit']} rays without a hit, {walls['body_count']} bodies)")
            for site in walls['thinnest_sites']:
                x, y, z = site['location_mm']
                print(f"    thin site: {site['thickness_mm']:.3f} mm at ({x}, {y}, {z}), body {site['body']}")
            for limitation in walls['limitations']:
                print(f'LIMIT: {limitation}')
        for issue in report['issues']:
            print(f'ISSUE: {issue}')
        for limitation in report['limitations']:
            print(f'LIMIT: {limitation}')
    return {'basic_checks_passed': 0, 'issues_found': 1, 'inconclusive': 2}[report['status']]


if __name__ == '__main__':
    raise SystemExit(main())
