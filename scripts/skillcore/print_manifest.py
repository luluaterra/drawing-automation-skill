from __future__ import annotations

import hashlib
import json
from pathlib import Path

from skillcore.paths import atomic_target


def sha256_file(path: str | Path, chunk_size: int = 1024 * 1024) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        while True:
            chunk = stream.read(chunk_size)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def file_info(path: str | Path, *, sha256: bool = True) -> dict:
    source = Path(path)
    data = {
        "path": str(source.resolve(strict=False)),
        "bytes": source.stat().st_size if source.is_file() else None,
    }
    if sha256 and source.is_file():
        data["sha256"] = sha256_file(source)
    return data


def write_json(path: str | Path, data: dict) -> None:
    text = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    with atomic_target(path) as temp:
        temp.write_text(text, encoding="utf-8")
