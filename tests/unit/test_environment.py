from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from skillcore.environment import build_environment_report, dependency_hint


ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "scripts"


class EnvironmentContractTests(unittest.TestCase):
    def test_report_marks_current_python_and_runtime_dependencies_usable(self) -> None:
        report = build_environment_report()

        self.assertTrue(report["ok"], report)
        self.assertEqual(report["python"]["executable"], sys.executable)
        packages = {item["distribution"]: item for item in report["dependencies"]}
        self.assertEqual(
            set(packages),
            {"ezdxf", "matplotlib", "openpyxl", "Pillow"},
        )
        self.assertTrue(all(item["ok"] for item in packages.values()), packages)

    def test_dependency_hint_uses_current_interpreter_and_portable_recovery(self) -> None:
        hint = dependency_hint("ezdxf")

        self.assertIn(sys.executable, hint)
        self.assertIn("scripts/check_env.py", hint)
        self.assertIn("requirements.txt", hint)

    @unittest.skipUnless(os.name == "nt", "Windows interpreter discovery")
    def test_find_python_returns_a_working_interpreter(self) -> None:
        shell = shutil.which("powershell") or shutil.which("pwsh")
        self.assertIsNotNone(shell)
        result = subprocess.run(
            [
                shell,
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(SCRIPTS / "find_python.ps1"),
                "-Json",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=120,
        )
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
        report = json.loads(result.stdout)
        self.assertTrue(Path(report["python"]).is_file())
        self.assertTrue(report["ok"], report)

    @unittest.skipUnless(os.name == "nt", "Windows interpreter discovery")
    def test_find_python_distinguishes_missing_dependencies_from_missing_python(self) -> None:
        shell = shutil.which("powershell") or shutil.which("pwsh")
        self.assertIsNotNone(shell)
        with tempfile.TemporaryDirectory() as td:
            wrapper = Path(td) / "python_without_site.cmd"
            wrapper.write_text(
                '@echo off\r\n"%s" -S %%*\r\n' % sys.executable,
                encoding="utf-8",
            )
            result = subprocess.run(
                [
                    shell,
                    "-NoProfile",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-File",
                    str(SCRIPTS / "find_python.ps1"),
                    "-Python",
                    str(wrapper),
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=60,
            )
            self.assertEqual(result.returncode, 1, result.stdout or result.stderr)
            command = re.search(r'"([^"]+)" -m pip install', result.stderr)
            self.assertIsNotNone(command, result.stderr)
            # Windows can report an 8.3 alias for the same interpreter path.
            self.assertTrue(os.path.samefile(wrapper, command.group(1)), result.stderr)

        self.assertIn("Python found but environment is incomplete", result.stderr)
        self.assertIn("missing ezdxf", result.stderr)
        self.assertIn("requirements.txt", result.stderr)

    def test_requirements_manifest_declares_runtime_dependencies(self) -> None:
        manifest = ROOT / "requirements.txt"
        self.assertTrue(manifest.is_file())
        normalized = manifest.read_text(encoding="utf-8").lower()
        for package in ("ezdxf", "matplotlib", "openpyxl", "pillow"):
            self.assertIn(package, normalized)

    def test_missing_dependency_report_includes_install_command(self) -> None:
        env = os.environ.copy()
        env["PYTHONUTF8"] = "1"
        result = subprocess.run(
            [sys.executable, "-S", str(SCRIPTS / "check_env.py")],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
            env=env,
        )

        self.assertEqual(result.returncode, 2, result.stdout or result.stderr)
        self.assertIn(sys.executable, result.stdout)
        self.assertIn("pip install -r", result.stdout)
        self.assertIn("requirements.txt", result.stdout)

    def test_active_skill_sources_reject_machine_specific_python_paths(self) -> None:
        files = [
            ROOT / "SKILL.md",
            ROOT / "README.md",
            ROOT / "AGENTS.md",
            ROOT / "tests" / "README.md",
            ROOT / "docs" / "superpowers" / "plans" / "2026-10-30-skill-architecture-refactor.md",
        ]
        files.extend(sorted((ROOT / "references").rglob("*.md")))
        files.extend(sorted((ROOT / "scripts").rglob("*.py")))
        files = [path for path in files if path.is_file()]

        machine_python = re.compile(
            r"[A-Za-z]:\\Users\\[^\\\r\n]+\\[^\r\n]*python\.exe",
            re.IGNORECASE,
        )
        failures = []
        for path in files:
            match = machine_python.search(path.read_text(encoding="utf-8-sig"))
            if match:
                failures.append(f"{path.relative_to(ROOT)}: {match.group(0)}")
        self.assertEqual(failures, [])

    def test_skill_entry_documents_probe_and_check_commands(self) -> None:
        for relative in ("SKILL.md", "README.md"):
            text = (ROOT / relative).read_text(encoding="utf-8")
            normalized = text.replace("\\", "/")
            self.assertIn("scripts/find_python.ps1", normalized)
            self.assertIn("scripts/check_env.py", normalized)


if __name__ == "__main__":
    unittest.main()
