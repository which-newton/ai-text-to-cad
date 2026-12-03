"""Regressions for versioned exports and evidence that survives rebuilds."""
import hashlib
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import workspace


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setattr(workspace, "REPO", tmp_path)
    source = tmp_path / "projects" / "sample" / "parts" / "part.py"
    source.parent.mkdir(parents=True)
    source.write_text("# sample CAD source\n")
    out = workspace.export_dir("part", "sample", 1)
    (out / "part.stl").write_bytes(b"first geometry")
    return source, out


def test_manifest_source_link_resolves_to_actual_source(project):
    source, out = project
    p = workspace.write_manifest(out, "part", "sample", 1, ["example"])
    target = re.search(r"Source:.*?\]\((.*?)\)", p.read_text()).group(1)
    assert (out / target).resolve() == source


def test_rebuild_preserves_entire_human_record(project):
    _, out = project
    p = workspace.write_manifest(out, "part", "sample", 1, ["before"])
    notes = "\n- 2026-10-20 — measured trial\n  Fit: tight at left corner.\n\n### Follow-up\n\nDo not erase this paragraph.\n"
    p.write_text(p.read_text() + notes)
    workspace.write_manifest(out, "part", "sample", 1, ["after"])
    assert notes in p.read_text()
    assert "- after" in p.read_text()
    assert "- before" not in p.read_text()


def test_rebuild_preserves_unstructured_old_manifest(project):
    _, out = project
    original = "# First trial\n\nMeasured 12.3 mm.\nKeep this custom record.\n"
    (out / "MANIFEST.md").write_text(original)
    p = workspace.write_manifest(out, "part", "sample", 1, ["new build"])
    assert original in p.read_text()


def test_geometry_change_updates_identity_but_retains_old_evidence(project):
    source, out = project
    p = workspace.write_manifest(out, "part", "sample", 1, ["before"])
    old_hash = hashlib.sha256(b"first geometry").hexdigest()
    assert old_hash in p.read_text()
    workspace.append_manifest(out, "Trial A", artifacts=[out / "part.stl"])
    (out / "part.stl").write_bytes(b"second geometry")
    workspace.write_manifest(out, "part", "sample", 1, ["after"])
    assert hashlib.sha256(b"second geometry").hexdigest() in p.read_text()
    assert hashlib.sha256(source.read_bytes()).hexdigest() in p.read_text()
    assert old_hash in p.read_text().split("## Print record", 1)[1]


def test_record_same_text_distinguishes_changed_artifact(project):
    _, out = project
    mesh = out / "part.stl"
    workspace.append_manifest(out, "checked", artifacts=[mesh])
    workspace.append_manifest(out, "checked", artifacts=[mesh])
    mesh.write_bytes(b"changed")
    workspace.append_manifest(out, "checked", artifacts=[mesh])
    assert (out / "MANIFEST.md").read_text().count("— checked") == 2


def test_missing_evidence_cannot_be_appended(project):
    _, out = project
    with pytest.raises(FileNotFoundError):
        workspace.append_manifest(out, "verified", artifacts=[out / "missing.stl"])
    assert not (out / "MANIFEST.md").exists()


@pytest.mark.parametrize("part,project_name,version", [
    ("../escape", "sample", 1), ("part", "../escape", 1),
    ("/tmp/part", "sample", 1), ("part", "sample", 0),
    ("part", "sample", True),
])
def test_export_path_rejects_invalid_components(tmp_path, monkeypatch, part, project_name, version):
    monkeypatch.setattr(workspace, "REPO", tmp_path)
    with pytest.raises(ValueError):
        workspace.export_dir(part, project_name, version)
    assert not list(tmp_path.iterdir())


def test_copied_template_builds_versioned_valid_exports(tmp_path):
    """Exercise the starter as a user copies it, without touching real exports."""
    root = Path(__file__).resolve().parents[1]
    (tmp_path / "scripts").mkdir()
    shutil.copy2(root / "scripts" / "workspace.py", tmp_path / "scripts" / "workspace.py")
    part = tmp_path / "projects" / "starter" / "parts" / "sample.py"
    part.parent.mkdir(parents=True)
    shutil.copy2(root / "templates" / "part_template.py", part)
    result = subprocess.run([sys.executable, str(part)], cwd=tmp_path,
                            text=True, capture_output=True, timeout=90)
    assert result.returncode == 0, result.stdout + result.stderr
    out = part.parent.parent / "exports" / "sample_v1"
    assert (out / "sample.stl").is_file()
    assert (out / "sample.step").is_file()
    assert (out / "MANIFEST.md").is_file()
    import trimesh
    mesh = trimesh.load_mesh(out / "sample.stl")
    assert mesh.is_volume
    assert mesh.extents == pytest.approx([40, 30, 15])
    assert mesh.bounds[0, 2] == pytest.approx(0)


def test_unchanged_template_rebuild_keeps_every_artifact_hash(tmp_path):
    """A hash change must mean a geometry change: the STEP header time used to break this."""
    root = Path(__file__).resolve().parents[1]
    (tmp_path / "scripts").mkdir()
    shutil.copy2(root / "scripts" / "workspace.py", tmp_path / "scripts" / "workspace.py")
    part = tmp_path / "projects" / "starter" / "parts" / "sample.py"
    part.parent.mkdir(parents=True)
    shutil.copy2(root / "templates" / "part_template.py", part)
    out = part.parent.parent / "exports" / "sample_v1"
    hashes = []
    for _ in range(2):
        result = subprocess.run([sys.executable, str(part)], cwd=tmp_path,
                                text=True, capture_output=True, timeout=90)
        assert result.returncode == 0, result.stdout + result.stderr
        hashes.append({p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                       for p in (out / "sample.stl", out / "sample.step")})
    assert hashes[0] == hashes[1]
    manifest = (out / "MANIFEST.md").read_text()
    assert "exports read back: STEP 1 solid(s)" in manifest
    assert "Libraries: build123d " in manifest


def test_export_check_refuses_a_file_that_lost_the_part(tmp_path, monkeypatch):
    from build123d import Box
    import build123d
    real = build123d.export_stl

    def lossy(shape, path, **kwargs):          # writes half the part, as a silent exporter bug would
        return real(Box(10, 10, 5), path, **kwargs)
    monkeypatch.setattr(build123d, "export_stl", lossy)
    with pytest.raises(ValueError, match="STL"):
        workspace.export_checked(Box(10, 10, 10), tmp_path, "part")


def test_manifest_lists_imported_project_modules(project, monkeypatch):
    _, out = project
    helper = workspace.REPO / "projects" / "sample" / "parts" / "shared_dims.py"
    helper.write_text("WALL = 1.6\n")
    fake = type(sys)("shared_dims")
    fake.__file__ = str(helper)
    monkeypatch.setitem(sys.modules, "shared_dims", fake)
    text = workspace.write_manifest(out, "part", "sample", 1, ["x"]).read_text()
    assert f"Imported `projects/sample/parts/shared_dims.py` SHA256: `{hashlib.sha256(helper.read_bytes()).hexdigest()}`" in text
    assert "Imported `projects/sample/parts/part.py`" not in text     # its own source is listed once, above
