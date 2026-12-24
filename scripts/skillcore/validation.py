from __future__ import annotations

import collections
import contextlib
import io
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

from skillcore.handles import max_dxf_handle


@dataclass(frozen=True)
class ValidationReport:
    errors: tuple[str, ...]
    new_fixes: tuple[str, ...]
    duplicate_handles: tuple[str, ...]
    handseed_ok: bool
    oda_ok: bool | None


def _scan_handseed(path: Path) -> int | None:
    section = ""
    pending_section = False
    pending_seed = False
    handseed: int | None = None
    with open(path, "rb") as source:
        while True:
            code_line = source.readline()
            if not code_line:
                break
            value_line = source.readline()
            if not value_line:
                break
            try:
                code = int(code_line.strip())
            except ValueError:
                continue
            value = value_line.strip()
            if code == 0:
                pending_section = value.upper() == b"SECTION"
                pending_seed = False
                if value.upper() == b"ENDSEC":
                    section = ""
                continue
            if pending_section:
                if code == 2:
                    section = value.decode("latin-1", "replace").upper()
                    pending_section = False
                continue
            if code == 9 and value.upper() == b"$HANDSEED":
                pending_seed = True
                continue
            if pending_seed and code == 5:
                pending_seed = False
                try:
                    handseed = int(value, 16)
                except ValueError:
                    handseed = None
                continue
            pending_seed = False
    return handseed


def _new_fix_messages(
    fixes: Sequence[object],
    baseline_fixes: Sequence[str],
) -> tuple[str, ...]:
    def normalize(message: object) -> str:
        text = str(getattr(message, "message", message))
        return re.sub(r"#[0-9A-Fa-f]+", "#HANDLE", text)

    baseline = collections.Counter(normalize(item) for item in baseline_fixes)
    remaining: list[str] = []
    for fix in fixes:
        message = normalize(fix)
        if baseline[message] > 0:
            baseline[message] -= 1
        else:
            remaining.append(str(getattr(fix, "message", fix)))
    return tuple(remaining)


def audit_fixes(path: str | Path) -> tuple[str, ...]:
    import ezdxf

    stderr = io.StringIO()
    with contextlib.redirect_stderr(stderr):
        doc = ezdxf.readfile(path)
    return tuple(str(getattr(item, "message", item)) for item in doc.audit().fixes)


def _ascii_temp_parent() -> Path:
    base = Path(tempfile.gettempdir())
    if not str(base).isascii():
        base = Path(r"C:\Temp")
        base.mkdir(parents=True, exist_ok=True)
    return base


def _validate_with_oda(path: Path, *, auto_install_oda: bool) -> str | None:
    try:
        from setup_oda import find_oda, install_oda

        oda = find_oda()
        if not oda:
            if not auto_install_oda:
                return "找不到 ODA，且已禁用自动安装"
            oda = install_oda()
    except Exception as exc:
        return f"ODA 不可用: {exc}"

    with tempfile.TemporaryDirectory(prefix="dxfskill_oda_verify_", dir=_ascii_temp_parent()) as td:
        root = Path(td)
        incoming = root / "in"
        outgoing = root / "out"
        incoming.mkdir()
        outgoing.mkdir()
        shutil.copy2(path, incoming / "output.dxf")
        try:
            result = subprocess.run(
                [
                    oda,
                    str(incoming),
                    str(outgoing),
                    "ACAD2018",
                    "DWG",
                    "0",
                    "1",
                    "*.dxf",
                ],
                capture_output=True,
                timeout=900,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            return f"ODA DXF→DWG 失败: {exc}"
        errors = sorted(outgoing.glob("*.err"))
        if errors:
            detail = errors[0].read_text(encoding="utf-8", errors="replace")[:500]
            return f"ODA 报告错误: {detail}"
        if not sorted(outgoing.glob("*.dwg")):
            detail = (result.stdout or b"").decode("utf-8", "replace")[:300]
            return f"ODA 未生成 DWG（exit={result.returncode}）: {detail}"
    return None


def validate_dxf(
    path: str | Path,
    *,
    baseline_fixes: Sequence[str] = (),
    oda_check: bool = False,
    auto_install_oda: bool = True,
) -> ValidationReport:
    target = Path(path)
    errors: list[str] = []
    fixes: tuple[str, ...] = ()
    duplicates: tuple[str, ...] = ()
    handseed_ok = False
    oda_ok: bool | None = None

    try:
        handseed = _scan_handseed(target)
        maximum = max_dxf_handle(target)
        handseed_ok = handseed is not None and handseed > maximum
        if not handseed_ok:
            errors.append(f"$HANDSEED 无效: seed={handseed}, max={maximum}")
    except Exception as exc:
        errors.append(f"handle 检查失败: {exc}")

    try:
        import ezdxf

        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            doc = ezdxf.readfile(target)
        warning_text = stderr.getvalue()
        duplicates = tuple(sorted(set(
            handle.upper()
            for handle in re.findall(
                r"non-unique entity handle #([0-9A-Fa-f]+)",
                warning_text,
                flags=re.IGNORECASE,
            )
        )))
        if duplicates:
            errors.append("发现重复 handle: " + ", ".join(duplicates[:20]))
        auditor = doc.audit()
        errors.extend(str(getattr(item, "message", item)) for item in auditor.errors)
        fixes = _new_fix_messages(auditor.fixes, baseline_fixes)
        if fixes:
            errors.append(f"audit 新增修复 {len(fixes)} 项")
    except Exception as exc:
        errors.append(f"DXF 重开失败: {exc}")

    if oda_check:
        oda_error = _validate_with_oda(
            target,
            auto_install_oda=auto_install_oda,
        )
        oda_ok = oda_error is None
        if oda_error:
            errors.append(oda_error)

    return ValidationReport(
        errors=tuple(errors),
        new_fixes=fixes,
        duplicate_handles=duplicates,
        handseed_ok=handseed_ok,
        oda_ok=oda_ok,
    )


def report_ok(report: ValidationReport) -> bool:
    return (
        not report.errors
        and not report.new_fixes
        and not report.duplicate_handles
        and report.handseed_ok
        and report.oda_ok is not False
    )
