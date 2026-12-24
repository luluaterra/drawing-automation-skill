import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import ezdxf

from tests.fixtures.dxf_factory import make_line_drawing


HEAVY = os.environ.get("RUN_HEAVY_TESTS") == "1"


class RealDrawingTests(unittest.TestCase):
    @property
    def project(self):
        return Path(__file__).resolve().parents[2]

    def test_clean_plan_rejects_same_input_and_output(self):
        with tempfile.TemporaryDirectory() as td:
            path = make_line_drawing(Path(td) / "source.dxf")
            before = path.read_bytes()
            result = subprocess.run(
                [
                    sys.executable,
                    str(self.project / "scripts" / "clean_plan.py"),
                    str(path),
                    str(path),
                    "--profile",
                    "pure",
                    "--no-oda-check",
                ],
                cwd=self.project,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=120,
            )
            combined = result.stdout + result.stderr
            self.assertNotEqual(result.returncode, 0, combined)
            self.assertIn("输出路径", combined)
            self.assertEqual(path.read_bytes(), before)

    def test_clean_plan_dry_run_does_not_write_final_dxf(self):
        with tempfile.TemporaryDirectory() as td:
            source = make_line_drawing(Path(td) / "source.dxf")
            output = Path(td) / "output.dxf"
            result = subprocess.run(
                [
                    sys.executable,
                    str(self.project / "scripts" / "clean_plan.py"),
                    str(source),
                    str(output),
                    "--profile",
                    "pure",
                    "--dry-run",
                    "--no-oda-check",
                ],
                cwd=self.project,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=120,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertFalse(output.exists())

    def test_clean_plan_writes_valid_output_atomically(self):
        with tempfile.TemporaryDirectory() as td:
            source = make_line_drawing(Path(td) / "source.dxf")
            output = Path(td) / "output.dxf"
            result = subprocess.run(
                [
                    sys.executable,
                    str(self.project / "scripts" / "clean_plan.py"),
                    str(source),
                    str(output),
                    "--profile",
                    "pure",
                    "--keep",
                    "BASE",
                    "--no-oda-check",
                ],
                cwd=self.project,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=120,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertTrue(output.is_file())
            self.assertEqual(len(ezdxf.readfile(output).modelspace()), 1)

    @unittest.skipUnless(HEAVY, "set RUN_HEAVY_TESTS=1 for large drawing regressions")
    def test_b4_pure_geometry_and_text_contract(self):
        source = (
            self.project
            / "新增功能测试"
            / "20261028测试-减去多余字"
            / "B4B1F10.dwg"
        )
        with tempfile.TemporaryDirectory() as td:
            output = Path(td) / "b4_pure.dxf"
            text_report = Path(td) / "text.csv"
            result = subprocess.run(
                [
                    sys.executable,
                    str(self.project / "scripts" / "clean_plan.py"),
                    str(source),
                    str(output),
                    "--profile",
                    "pure",
                    "--text-report-csv",
                    str(text_report),
                ],
                cwd=self.project,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=900,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            doc = ezdxf.readfile(output)
            layers = {}
            for entity in doc.modelspace():
                layers[entity.dxf.layer] = layers.get(entity.dxf.layer, 0) + 1
            text_values = []
            for entity in doc.modelspace():
                if entity.dxftype() in ("TEXT", "MTEXT", "ATTDEF"):
                    text_values.append(str(entity.dxf.get("text", "")))
                elif entity.dxftype() == "INSERT":
                    text_values.extend(str(attrib.dxf.text) for attrib in entity.attribs)
            self.assertEqual(len(doc.modelspace()), 14913)
            self.assertEqual(len(text_values), 331)
            expected_text = set(
                json.loads(
                    (
                        self.project
                        / "tests"
                        / "fixtures"
                        / "b4_text_expected.json"
                    ).read_text(encoding="utf-8")
                )
            )
            self.assertEqual(set(text_values), expected_text)
            self.assertEqual(layers.get("WALL"), 5992)
            self.assertEqual(layers.get("WINDOW"), 3345)
            self.assertEqual(layers.get("COLUMN"), 1031)
            self.assertEqual(layers.get("000_Kuang"), 3)
            for forbidden in ("消防救援窗", "强电", "弱电", "绿化", "物流"):
                self.assertFalse(any(value == forbidden for value in text_values))


class DocumentationTests(unittest.TestCase):
    @property
    def project(self):
        return Path(__file__).resolve().parents[2]

    def test_skill_contains_no_legacy_b12_regex(self):
        text = (self.project / "SKILL.md").read_text(encoding="utf-8")
        self.assertNotIn(r"B[12]\d{4}", text)

    def test_skill_has_one_dt_policy(self):
        text = (self.project / "SKILL.md").read_text(encoding="utf-8")
        self.assertNotIn("DT01…` 这类标签删掉", text)
        self.assertIn("`LT-*` 与 `DT*` 默认保留", text)

    def test_skill_links_all_three_workflows(self):
        text = (self.project / "SKILL.md").read_text(encoding="utf-8")
        for name in (
            "three-in-one.md",
            "pure-building.md",
            "print-frames.md",
            "full-print.md",
        ):
            self.assertIn(f"references/workflows/{name}", text)

    def test_agents_and_skill_agree_on_dt_and_lt(self):
        agents = (self.project / "AGENTS.md").read_text(encoding="utf-8")
        skill = (self.project / "SKILL.md").read_text(encoding="utf-8")
        for text in (agents, skill):
            self.assertIn("LT", text)
            self.assertIn("DT", text)
        self.assertIn("`LT-*` 与 `DT*` 默认保留", agents)


if __name__ == "__main__":
    unittest.main()
