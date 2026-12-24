from __future__ import annotations

import importlib.metadata
import importlib.util
import sys
from dataclasses import dataclass
from pathlib import Path


MIN_PYTHON = (3, 9)


@dataclass(frozen=True)
class RuntimeDependency:
    distribution: str
    import_name: str


DEPENDENCIES = (
    RuntimeDependency("ezdxf", "ezdxf"),
    RuntimeDependency("matplotlib", "matplotlib"),
    RuntimeDependency("openpyxl", "openpyxl"),
    RuntimeDependency("Pillow", "PIL"),
)


def _package_version(distribution: str) -> str | None:
    try:
        return importlib.metadata.version(distribution)
    except importlib.metadata.PackageNotFoundError:
        return None


def _dependency_report(dependency: RuntimeDependency) -> dict[str, object]:
    available = importlib.util.find_spec(dependency.import_name) is not None
    version = _package_version(dependency.distribution) if available else None
    return {
        "distribution": dependency.distribution,
        "import_name": dependency.import_name,
        "ok": available,
        "version": version,
    }


def build_environment_report() -> dict[str, object]:
    python_ok = sys.version_info >= MIN_PYTHON
    dependencies = [_dependency_report(item) for item in DEPENDENCIES]
    return {
        "ok": python_ok and all(bool(item["ok"]) for item in dependencies),
        "python": {
            "executable": sys.executable,
            "version": ".".join(str(item) for item in sys.version_info[:3]),
            "minimum": ".".join(str(item) for item in MIN_PYTHON),
            "ok": python_ok,
        },
        "dependencies": dependencies,
    }


def dependency_hint(package: str | None = None) -> str:
    root = Path(__file__).resolve().parents[2]
    checker = root / "scripts" / "check_env.py"
    requirements = root / "requirements.txt"
    subject = f"缺少依赖 {package}" if package else "Python 环境不完整"
    return "\n".join(
        (
            f"[X] {subject}",
            f"    当前解释器: {sys.executable}",
            "    项目自检入口: scripts/check_env.py",
            "    依赖清单: requirements.txt",
            "    先运行环境自检:",
            f'      "{sys.executable}" "{checker}"',
            "    安装缺失依赖:",
            f'      "{sys.executable}" -m pip install -r "{requirements}"',
        )
    )
