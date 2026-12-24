from __future__ import annotations

import atexit
import os
import shutil
import subprocess
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator, Literal


FileKind = Literal["text-dxf", "binary-dxf", "dwg", "other"]


class InputError(RuntimeError):
    """Raised when input preparation cannot produce a readable DXF."""


class UnsupportedDxfError(InputError):
    """Raised for DWG or binary inputs that the caller did not allow."""


@dataclass(frozen=True)
class PreparedInput:
    original: Path
    path: Path
    kind: FileKind
    note: str


def detect_file_kind(path: str | Path) -> FileKind:
    source = Path(path).expanduser()
    if not source.is_file():
        raise InputError(f"输入文件不存在: {source}")
    with open(source, "rb") as stream:
        head = stream.read(64)
    if head.startswith(b"AutoCAD Binary DXF"):
        return "binary-dxf"
    if source.suffix.lower() == ".dwg":
        return "dwg"
    if source.suffix.lower() == ".dxf":
        return "text-dxf"
    return "other"


def _ascii_temp_parent() -> Path:
    base = Path(tempfile.gettempdir())
    if not str(base).isascii():
        base = Path(r"C:\Temp")
        base.mkdir(parents=True, exist_ok=True)
    return base


def _convert_dwg(source: Path, workdir: Path, *, auto_install_oda: bool) -> Path:
    from setup_oda import find_oda, install_oda

    oda = find_oda()
    if not oda:
        if not auto_install_oda:
            raise InputError(f"找不到 ODA 且已禁用自动安装: {source}")
        try:
            oda = install_oda()
        except Exception as exc:
            raise InputError(f"找不到 ODA，自动安装也失败: {exc}") from exc
    incoming = workdir / "in"
    outgoing = workdir / "out"
    incoming.mkdir()
    outgoing.mkdir()
    staged = incoming / "drawing.dwg"
    shutil.copy2(source, staged)
    result = subprocess.run(
        [oda, str(incoming), str(outgoing), "ACAD2018", "DXF", "0", "1", "*.dwg"],
        capture_output=True,
        timeout=900,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    outputs = sorted(outgoing.glob("*.dxf"))
    if not outputs:
        detail = result.stdout.decode("utf-8", "replace")[:300]
        raise InputError(f"ODA 未产出 DXF（exit={result.returncode}）: {detail}")
    return outputs[0]


@contextmanager
def prepared_dxf(
    path: str | Path,
    *,
    allow_dwg: bool = False,
    auto_install_oda: bool = True,
) -> Iterator[PreparedInput]:
    original = Path(path).expanduser().resolve(strict=False)
    kind = detect_file_kind(original)
    if kind == "binary-dxf":
        raise UnsupportedDxfError(f"二进制 DXF 不受支持，请先另存 ASCII DXF: {original}")
    if kind == "other":
        raise UnsupportedDxfError(f"无法识别的输入类型: {original}")
    if kind == "dwg" and not allow_dwg:
        raise UnsupportedDxfError(f"该工具只接受 DXF；DWG 请先转换: {original}")
    if kind == "text-dxf":
        yield PreparedInput(original, original, kind, "")
        return

    work_root = _ascii_temp_parent()
    with tempfile.TemporaryDirectory(prefix="dxfskill_input_", dir=work_root) as td:
        workdir = Path(td)
        notes: list[str] = []
        prepared = original
        prepared_kind = detect_file_kind(prepared)
        if prepared_kind == "binary-dxf":
            raise UnsupportedDxfError(f"解密后的文件仍是二进制 DXF: {original}")
        if prepared_kind == "dwg":
            if not allow_dwg:
                raise UnsupportedDxfError(f"该工具只接受 DXF；DWG 请先转换: {original}")
            prepared = _convert_dwg(
                prepared,
                workdir,
                auto_install_oda=auto_install_oda,
            )
            notes.append("DWG → DXF（ODA）")
        yield PreparedInput(original, prepared, kind, "；".join(notes))


def prepare_dxf_path(
    path: str | Path,
    *,
    allow_dwg: bool = False,
    auto_install_oda: bool = True,
) -> PreparedInput:
    """Prepare input for a one-shot CLI and clean its temp files at process exit."""
    manager = prepared_dxf(
        path,
        allow_dwg=allow_dwg,
        auto_install_oda=auto_install_oda,
    )
    prepared = manager.__enter__()
    atexit.register(manager.__exit__, None, None, None)
    return prepared
