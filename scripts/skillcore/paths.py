from __future__ import annotations

import os
import tempfile
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path


class UnsafeOutputError(ValueError):
    """Raised when an operation could overwrite one of its own inputs."""


def _canonical(path: str | Path) -> Path:
    return Path(path).expanduser().resolve(strict=False)


def assert_distinct_paths(
    input_paths: Iterable[str | Path],
    output_path: str | Path,
) -> None:
    """Reject lexical and filesystem aliases between inputs and output."""
    output = _canonical(output_path)
    for input_path in input_paths:
        source = _canonical(input_path)
        if source == output:
            raise UnsafeOutputError(f"输出路径不得与输入相同: {output}")
        if source.exists() and output.exists():
            try:
                if os.path.samefile(source, output):
                    raise UnsafeOutputError(
                        f"输出路径指向同一个文件: {source} -> {output}"
                    )
            except OSError:
                # resolve() already handled the common lexical-alias case.
                pass


@contextmanager
def atomic_target(final_path: str | Path) -> Iterator[Path]:
    """Yield a sibling temp file and atomically replace the target on success."""
    final = Path(final_path).expanduser().resolve(strict=False)
    final.parent.mkdir(parents=True, exist_ok=True)
    handle = tempfile.NamedTemporaryFile(
        prefix=f".{final.name}.",
        suffix=".tmp",
        dir=final.parent,
        delete=False,
    )
    temp_path = Path(handle.name)
    handle.close()
    try:
        yield temp_path
        os.replace(temp_path, final)
    finally:
        if temp_path.exists():
            temp_path.unlink()
