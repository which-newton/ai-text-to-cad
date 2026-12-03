"""Regressions for false-success paths in mesh inspection and preview."""
import contextlib
import hashlib
import io
import json
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
import trimesh
from PIL import Image

import preview


SCRIPTS = Path(__file__).resolve().parent


def bed_box(extents=(4, 4, 2)):
    mesh = trimesh.creation.box(extents=extents)
    mesh.apply_translation([0, 0, extents[2] / 2])
    return mesh


def mixed_shells(*, nested=False, invert=True):
    outer = bed_box()
    inner = (bed_box((1, 1, 1)).apply_translation([0, 0, 0.5]) if nested
             else bed_box((0.2, 0.2, 0.2)).apply_translation([4, 0, 0]))
    if invert:
        inner.invert()
    return trimesh.util.concatenate([outer, inner])


class AuditDiagnostics(unittest.TestCase):
    def test_small_detached_part_above_a_gap_is_flagged(self):
        base = bed_box((40, 40, 2))
        floating = bed_box((2, 2, 2)).apply_translation([0, 0, 10])
        issues = preview.printability_audit(trimesh.util.concatenate([base, floating]))
        self.assertTrue(any('floating' in issue.lower() for issue in issues), issues)

    def test_entire_solid_above_bed_is_flagged(self):
        issues = preview.printability_audit(bed_box().apply_translation([0, 0, 5]))
        self.assertTrue(any('bed' in issue.lower() or 'z=0' in issue.lower() for issue in issues), issues)

    def test_geometry_below_bed_is_flagged(self):
        issues = preview.printability_audit(bed_box().apply_translation([0, 0, -1]))
        self.assertTrue(any('below' in issue.lower() for issue in issues), issues)

    def test_inverted_watertight_mesh_is_not_accepted(self):
        mesh = bed_box()
        mesh.invert()
        issues = preview.printability_audit(mesh)
        self.assertTrue(any('volume' in issue.lower() or 'winding' in issue.lower() for issue in issues), issues)

    def test_empty_mesh_has_diagnostic_instead_of_crashing(self):
        issues = preview.printability_audit(trimesh.Trimesh())
        self.assertTrue(any('empty' in issue.lower() for issue in issues), issues)

    def test_nonfinite_mesh_has_diagnostic(self):
        mesh = bed_box()
        mesh.vertices[0, 0] = np.nan
        issues = preview.printability_audit(mesh)
        self.assertTrue(any('finite' in issue.lower() for issue in issues), issues)

    def test_open_mesh_skips_closed_shell_analysis(self):
        mesh = bed_box()
        mesh.update_faces(np.arange(len(mesh.faces) - 1))
        with patch.object(trimesh.graph, 'connected_component_labels',
                          side_effect=AssertionError('shell analysis should not run')):
            issues = preview.mesh_validation_issues(mesh)
        self.assertTrue(any('not watertight' in issue for issue in issues), issues)
        self.assertFalse(any('shell orientation' in issue for issue in issues), issues)

    def test_section_exception_is_inconclusive_not_success(self):
        mesh = bed_box()
        with patch.object(mesh, 'section', side_effect=RuntimeError('section failed')):
            issues = preview.printability_audit(mesh)
        self.assertTrue(any('incomplete' in issue.lower() for issue in issues), issues)

    def test_no_usable_sections_is_inconclusive_not_success(self):
        mesh = bed_box((4, 4, 0.1))
        with patch.object(mesh, 'section', return_value=None):
            issues = preview.printability_audit(mesh)
        self.assertTrue(any('incomplete' in issue.lower() for issue in issues), issues)

    def test_thin_bed_solid_is_audited(self):
        mesh = bed_box((4, 4, 0.1))
        self.assertEqual(preview.printability_audit(mesh), [])

    def test_main_fails_if_audit_raises(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'box.stl'
            bed_box().export(path)
            with patch.object(sys, 'argv', ['preview.py', str(path)]), \
                 patch.object(preview, 'printability_audit', side_effect=RuntimeError('audit failed')), \
                 patch.object(preview, 'render', return_value=[]), contextlib.redirect_stdout(io.StringIO()):
                result = preview.main()
            self.assertNotEqual(result, 0)

    def test_main_fails_if_review_panel_is_incomplete(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'box.stl'
            bed_box().export(path)
            with patch.object(sys, 'argv', ['preview.py', str(path)]), \
                 patch.object(preview, 'render', return_value=['review incomplete: cross-section failed']), \
                 contextlib.redirect_stdout(io.StringIO()):
                result = preview.main()
            self.assertNotEqual(result, 0)

    def test_ceiling_outline_failure_is_inconclusive(self):
        base = bed_box((40, 40, 2))
        floating = bed_box((10, 10, 2)).apply_translation([0, 0, 10])
        with patch.object(trimesh.Trimesh, 'outline', side_effect=RuntimeError('outline failed')):
            issues = preview.printability_audit(trimesh.util.concatenate([base, floating]))
        self.assertTrue(any('incomplete' in issue.lower() and 'ceiling' in issue.lower()
                            for issue in issues), issues)

    def test_cross_section_failure_is_visible_in_render_diagnostics(self):
        mesh = bed_box()
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / 'review.png'
            with patch.object(mesh, 'section', side_effect=RuntimeError('section failed')):
                issues = preview.render(mesh, output, 'Synthetic fixture')
            self.assertTrue(output.is_file())
            self.assertTrue(any('incomplete' in issue.lower() for issue in issues), issues)

    def test_explicitly_skipped_audit_never_returns_success(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'box.stl'
            bed_box().export(path)
            with patch.object(preview, 'render', return_value=[]), contextlib.redirect_stdout(io.StringIO()):
                result = preview.main([str(path), '--skip-audit'])
            self.assertNotEqual(result, 0)

    def test_output_cannot_overwrite_mesh(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'box.stl'
            bed_box().export(path)
            original = path.read_bytes()
            with contextlib.redirect_stdout(io.StringIO()):
                result = preview.main([str(path), '--output', str(path)])
            self.assertNotEqual(result, 0)
            self.assertEqual(path.read_bytes(), original)

    def test_output_hardlink_cannot_truncate_source_mesh(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'box.stl'
            output = Path(directory) / 'review.png'
            bed_box().export(source)
            output.hardlink_to(source)
            original = source.read_bytes()
            def destructive_renderer(mesh, output_path, title, sections=()):
                Image.new('RGB', (20, 20)).save(output_path, format='PNG')
                return []
            with patch.object(preview, 'render', side_effect=destructive_renderer), \
                 contextlib.redirect_stdout(io.StringIO()):
                result = preview.main([str(source), '--output', str(output)])
            self.assertNotEqual(result, 0)
            self.assertEqual(source.read_bytes(), original)
            self.assertEqual(output.read_bytes(), original)

    def test_output_symlink_cannot_truncate_source_mesh(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'box.stl'
            output = Path(directory) / 'review.png'
            bed_box().export(source)
            output.symlink_to(source)
            original = source.read_bytes()
            with contextlib.redirect_stdout(io.StringIO()):
                result = preview.main([str(source), '--output', str(output)])
            self.assertNotEqual(result, 0)
            self.assertEqual(source.read_bytes(), original)

    def test_render_failure_preserves_existing_review(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'box.stl'
            output = Path(directory) / 'review.png'
            bed_box().export(source)
            original = source.read_bytes()
            output.write_bytes(b'previous review')
            def interrupted_renderer(mesh, output_path, title, sections=()):
                output_path.write_bytes(b'partial new image')
                raise RuntimeError('render interrupted')
            with patch.object(preview, 'render', side_effect=interrupted_renderer), \
                 contextlib.redirect_stdout(io.StringIO()):
                result = preview.main([str(source), '--output', str(output)])
            self.assertNotEqual(result, 0)
            self.assertEqual(output.read_bytes(), b'previous review')
            self.assertEqual(source.read_bytes(), original)
            self.assertFalse(list(Path(directory).glob('.preview-*')))

    def test_invalid_rendered_png_preserves_existing_review(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'box.stl'
            output = Path(directory) / 'review.png'
            bed_box().export(source)
            output.write_bytes(b'previous review')
            def corrupt_renderer(mesh, output_path, title, sections=()):
                output_path.write_bytes(b'not png')
                return []
            with patch.object(preview, 'render', side_effect=corrupt_renderer), \
                 contextlib.redirect_stdout(io.StringIO()):
                result = preview.main([str(source), '--output', str(output)])
            self.assertNotEqual(result, 0)
            self.assertEqual(output.read_bytes(), b'previous review')

    def test_completed_review_publishes_without_changing_source(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'box.stl'
            output = Path(directory) / 'review.png'
            bed_box().export(source)
            original = source.read_bytes()
            with contextlib.redirect_stdout(io.StringIO()):
                result = preview.main([str(source), '--output', str(output)])
            self.assertEqual(result, 0)
            self.assertEqual(source.read_bytes(), original)
            with Image.open(output) as image:
                self.assertEqual(image.format, 'PNG')
                image.verify()

    def test_positive_outer_volume_cannot_hide_inverted_external_shell_in_preview(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'mixed.stl'
            output = Path(directory) / 'mixed.png'
            mesh = mixed_shells()
            self.assertTrue(mesh.is_volume)  # Reproduces the misleading aggregate predicate.
            mesh.export(source)
            messages = io.StringIO()
            with contextlib.redirect_stdout(messages):
                result = preview.main([str(source), '--output', str(output)])
            self.assertNotEqual(result, 0)
            self.assertIn('volume unverified', messages.getvalue())


class InspectionCli(unittest.TestCase):
    def run_inspection(self, path):
        return subprocess.run([sys.executable, str(SCRIPTS / 'inspect_mesh.py'), str(path), '--json'],
                              text=True, capture_output=True, timeout=30)

    def test_closed_box_reports_geometry_without_modifying_input(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'box.stl'
            bed_box().export(path)
            before = hashlib.sha256(path.read_bytes()).hexdigest()
            result = self.run_inspection(path)
            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
            report = json.loads(result.stdout)
            self.assertEqual(report['triangle_count'], 12)
            self.assertEqual(report['vertex_count'], 8)
            self.assertEqual(report['dimensions_mm'], [4.0, 4.0, 2.0])
            self.assertAlmostEqual(report['signed_volume_mm3'], 32.0)
            self.assertTrue(report['watertight'])
            self.assertTrue(report['winding_consistent'])
            self.assertEqual(report['stl_integrity']['status'], 'complete')
            self.assertTrue(report['limitations'])
            self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), before)

    def test_truncated_binary_stl_is_not_silently_accepted(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'broken.stl'
            data = bytearray(bed_box().export(file_type='stl'))
            struct.pack_into('<I', data, 80, 99)
            path.write_bytes(data)
            result = self.run_inspection(path)
            self.assertNotEqual(result.returncode, 0)
            report = json.loads(result.stdout)
            self.assertEqual(report['stl_integrity']['status'], 'incomplete')
            self.assertTrue(report['issues'])

    def test_nonfinite_stl_is_not_cleaned_into_a_success(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'nonfinite.stl'
            data = bytearray(bed_box().export(file_type='stl'))
            struct.pack_into('<f', data, 96, float('nan'))
            path.write_bytes(data)
            result = self.run_inspection(path)
            self.assertNotEqual(result.returncode, 0)
            report = json.loads(result.stdout)
            self.assertFalse(report['finite_coordinates'])

    def test_open_mesh_does_not_report_solid_volume_as_reliable(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'open.stl'
            mesh = bed_box()
            mesh.update_faces(np.arange(len(mesh.faces) - 1))
            mesh.export(path)
            result = self.run_inspection(path)
            self.assertNotEqual(result.returncode, 0)
            report = json.loads(result.stdout)
            self.assertFalse(report['watertight'])
            self.assertIsNone(report['volume_mm3'])
            self.assertGreater(report['boundary_edge_count'], 0)

    def test_positive_total_cannot_hide_inverted_external_shell(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'mixed.stl'
            mixed_shells().export(path)
            result = self.run_inspection(path)
            self.assertNotEqual(result.returncode, 0)
            report = json.loads(result.stdout)
            self.assertEqual(report['status'], 'inconclusive')
            self.assertTrue(report['watertight'])
            self.assertTrue(report['winding_consistent'])
            self.assertGreater(report['signed_volume_mm3'], 0)
            self.assertIsNone(report['volume_mm3'])
            self.assertFalse(report['positive_volume'])

    def test_nested_negative_cavity_shell_is_unresolved_not_declared_invalid(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'cavity.stl'
            mixed_shells(nested=True).export(path)
            result = self.run_inspection(path)
            report = json.loads(result.stdout)
            self.assertEqual(report['status'], 'inconclusive')
            self.assertIsNone(report['volume_mm3'])
            self.assertTrue(any('cavity' in issue and 'incomplete' in issue
                                for issue in report['issues']), report['issues'])

    def test_connected_hollow_solid_still_passes(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'tube.stl'
            tube = trimesh.creation.annulus(r_min=1, r_max=2, height=2)
            tube.apply_translation([0, 0, 1])
            tube.export(path)
            result = self.run_inspection(path)
            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
            self.assertGreater(json.loads(result.stdout)['volume_mm3'], 0)

    def test_multiple_outward_shells_still_pass(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'separate.stl'
            mixed_shells(invert=False).export(path)
            result = self.run_inspection(path)
            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)

    def test_positive_total_cannot_hide_closed_zero_volume_shell(self):
        # A flattened tetrahedron remains topologically closed and consistently
        # wound, but encloses no material. Aggregate is_volume misses this shell.
        flat = trimesh.Trimesh(vertices=[[4, 0, 0.1], [5, 0, 0.1],
                                         [4, 1, 0.1], [5, 1, 0.1]],
                               faces=[[0, 2, 1], [0, 1, 3], [0, 3, 2], [1, 2, 3]],
                               process=False)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'zero-shell.stl'
            trimesh.util.concatenate([bed_box(), flat]).export(path)
            result = self.run_inspection(path)
            report = json.loads(result.stdout)
            self.assertEqual(report['status'], 'inconclusive')
            self.assertIsNone(report['volume_mm3'])
            self.assertTrue(any('1 zero/uncertain-volume' in issue for issue in report['issues']),
                            report['issues'])


if __name__ == '__main__':
    unittest.main()
