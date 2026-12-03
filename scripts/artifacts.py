"""Keep diagnostic outputs separate from the source files."""

import hashlib
from pathlib import Path


def protect_inputs(output: Path, inputs) -> None:
    for source in inputs:
        source = Path(source)
        if not source.is_file():
            raise RuntimeError(f"input is not a file: {source}")
        if (output.resolve() == source.resolve()
                or (output.exists() and output.samefile(source))):
            raise RuntimeError(f"output must not replace an input (including links): {output}")
    if output.exists() and not output.is_file():
        raise RuntimeError(f"output is not a file: {output}")


def input_digest(path: Path) -> str:
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()
