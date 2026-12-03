"""Versioned STL and STEP exports with measured geometry and build records.

Part programs live in projects/<project>/parts/. Their generated geometry and
review evidence go together in projects/<project>/exports/<part>_v<N>/.
The manifest records the source, imported project modules, library versions,
artifact hashes and measurements. Keep prior versions and human observations
so a new build cannot erase the record of what was checked and printed.
"""

from datetime import date
import hashlib
import importlib.metadata
import os
from pathlib import Path
import sys
import tempfile
from urllib.parse import quote

REPO = Path(__file__).resolve().parents[1]

# STEP's FILE_NAME header carries a write time, so an unchanged rebuild used to
# change the STEP's SHA256 (verified 2026-11-05: two identical builds differed in
# that one line). Pinning it, as text-to-cad does, keeps a hash change meaning a
# geometry change. The value says nothing about when the file was made.
STEP_TIMESTAMP = "2000-01-01T00:00:00"

# Libraries whose versions decide the geometry and its meshes.
GEOMETRY_LIBRARIES = ("build123d", "cadquery-ocp-novtk", "trimesh")


def export_checked(part, directory: Path, name: str, *, tolerance: float = 0.001,
                   angular_tolerance: float = 0.1) -> list[str]:
    """Write <name>.stl and <name>.step, read both back, and fail if either lost the part.

    A valid in-memory solid is not a correct file: text-to-cad recorded a STEP
    round trip that grew a 988 mm spike, and bearings that lost 7-22 % of their
    volume while still passing BRepCheck. So the written files are compared with
    the part: solid count, envelope and volume. Returns summary lines for the
    manifest; raises ValueError rather than leaving a bad file looking good.
    """
    from build123d import export_step, export_stl, import_step
    import trimesh

    directory = Path(directory)
    stl, step = directory / f"{name}.stl", directory / f"{name}.step"
    export_stl(part, str(stl), tolerance=tolerance, angular_tolerance=angular_tolerance)
    export_step(part, str(step), timestamp=STEP_TIMESTAMP)
    volume, solids = part.volume, len(part.solids())
    box = part.bounding_box()
    problems = []

    back = import_step(str(step))
    back_box = back.bounding_box()
    step_drift = max(abs(a - b) for a, b in zip((*box.min, *box.max), (*back_box.min, *back_box.max)))
    step_change = abs(back.volume - volume) / volume if volume else float("inf")
    if len(back.solids()) != solids:
        problems.append(f"STEP read back {len(back.solids())} solids, the part has {solids}")
    if step_drift > 0.01:
        problems.append(f"STEP envelope moved {step_drift:.3f} mm on read-back")
    if step_change > 1e-3:
        problems.append(f"STEP volume changed {100 * step_change:.2f} % on read-back")

    mesh = trimesh.load_mesh(stl)
    mesh_drift = max(abs(a - b) for a, b in zip((*box.min, *box.max), (*mesh.bounds[0], *mesh.bounds[1])))
    mesh_change = abs(mesh.volume - volume) / volume if volume else float("inf")
    if not mesh.is_watertight:
        problems.append("STL is not watertight (a face may have been left untriangulated)")
    if mesh_drift > 0.01 + 2 * tolerance:
        problems.append(f"STL envelope differs from the part by {mesh_drift:.3f} mm")
    if mesh_change > 0.01:
        problems.append(f"STL volume differs from the part by {100 * mesh_change:.2f} %")
    if problems:
        raise ValueError(f"{name}: exported files do not match the part: " + "; ".join(problems)
                         + ". The files are left for inspection; the manifest was not refreshed.")
    return [f"exports read back: STEP {solids} solid(s), volume within {100 * step_change:.4f} %; "
            f"STL watertight, volume within {100 * mesh_change:.3f} % at {tolerance} mm tolerance"]


def _imported_project_modules(source: Path) -> list[Path]:
    """Project modules this build imported, other than its own source."""
    projects = (REPO / "projects").resolve()
    found = set()
    for module in list(sys.modules.values()):
        filename = getattr(module, "__file__", None)
        if not filename:
            continue
        path = Path(filename).resolve()
        if path.suffix == ".py" and path != source.resolve() and projects in path.parents:
            found.add(path)
    return sorted(found)


def _library_versions() -> str:
    versions = []
    for name in GEOMETRY_LIBRARIES:
        try:
            versions.append(f"{name} {importlib.metadata.version(name)}")
        except importlib.metadata.PackageNotFoundError:
            versions.append(f"{name} not installed")
    return ", ".join(versions)


def export_dir(part_name: str, project: str, version: int, create: bool = True) -> Path:
    """projects/<project>/exports/<part>_v<N>/, created on demand."""
    for label, value in (("part", part_name), ("project", project)):
        if not isinstance(value, str) or value in ("", ".", "..") or Path(value).name != value or "\\" in value:
            raise ValueError(f"{label} must be a single directory name")
    if type(version) is not int or version < 1:
        raise ValueError("version must be a positive integer")
    d = REPO / "projects" / project / "exports" / f"{part_name}_v{version}"
    if create:
        d.mkdir(parents=True, exist_ok=True)
    return d


def _sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _write_text_atomic(path: Path, text: str) -> None:
    """A failed write must leave the prior human record intact."""
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                         prefix=f".{path.name}.", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(text)
        temporary.chmod(path.stat().st_mode & 0o777 if path.exists() else 0o644)
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def write_manifest(directory: Path, part_name: str, project: str, version: int,
                   summary: list[str]) -> Path:
    """Refresh build facts while retaining the entire historical record.

    Hashes describe files present now, not a qualification of those files. Old
    slice/print evidence remains historical; rebuilding does not revalidate it.
    """
    directory = Path(directory)
    p = directory / "MANIFEST.md"
    marker = "## Print record"
    record = "\n\n_Append slice estimates, reviews and physical trials separately; record the exact artifacts._\n"
    if p.exists():
        text = p.read_text(encoding="utf-8")
        if marker in text:
            record = text.split(marker, 1)[1]
        else:
            record = "\n\n_Prior unstructured record, preserved without revalidation:_\n\n" + text
    source = REPO / "projects" / project / "parts" / f"{part_name}.py"
    source_link = quote(os.path.relpath(source, directory))
    source_line = (f"- Source: [`parts/{part_name}.py`]({source_link})" if source.is_file()
                   else f"- Source: `projects/{project}/parts/{part_name}.py` — not found; verify source ownership.")
    identities = []
    if source.is_file():
        identities.append(f"- Source file SHA256: `{_sha256(source)}`")
        for module in _imported_project_modules(source):
            identities.append(f"- Imported `{module.relative_to(REPO.resolve()).as_posix()}` "
                              f"SHA256: `{_sha256(module)}`")
        identities.append(f"- Libraries: {_library_versions()}. Data files read during the "
                          "build are not covered by these hashes.")
    for artifact in sorted(directory.iterdir()):
        if artifact.is_file() and artifact.suffix.lower() in {".stl", ".step", ".stp"}:
            identities.append(f"- `{artifact.name}` SHA256: `{_sha256(artifact)}`")
    body = [
        f"# {part_name} v{version}",
        "",
        f"- Project: `{project}`",
        source_line,
        f"- Built: {date.today().isoformat()}",
        "",
        "## Geometry",
        "",
        *[f"- {line}" for line in summary],
        "",
        "## Artifact identity",
        "",
        *(identities or ["- No source or geometry identity available; build evidence is incomplete."]),
        "",
        "These hashes identify current files only. Existing previews, projects, slices and",
        "historical records are not revalidated by a rebuild. Re-run the relevant checks.",
        "",
        marker,
    ]
    _write_text_atomic(p, "\n".join(body) + record)
    return p


def append_manifest(directory: Path, line: str, *, artifacts: list[Path] | None = None) -> None:
    """Append evidence, optionally bound to the actual input/output file hashes.

    Same-day duplicate entries are suppressed only when both text and identities
    match. Missing evidence raises before writing a misleading record.
    """
    directory = Path(directory)
    identities = [f"`{os.path.relpath(Path(a), directory)}` SHA256 `{_sha256(Path(a))}`"
                  for a in (artifacts or [])]
    p = directory / "MANIFEST.md"
    text = p.read_text(encoding="utf-8") if p.exists() else f"# {directory.name}\n\n## Print record\n\n"
    entry = f"- {date.today().isoformat()} — {line}"
    if identities:
        entry += "\n  Artifacts: " + "; ".join(identities)
    if entry + "\n" in text:
        return
    _write_text_atomic(p, text.rstrip() + "\n" + entry + "\n")


def dir_for_output(output: Path) -> Path:
    """The directory an artefact should sit in, given a path a script was
    handed. Scripts write next to their input, which lands them in the right
    version folder without needing to know the project."""
    return output.resolve().parent
