import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import ezdxf

from skillcore.registration import register_translation


def _doc_with_lines(lines, *, block=False):
    doc = ezdxf.new("R2010")
    doc.layers.add("WALL", color=7)
    doc.layers.add("FRAME", color=1)
    msp = doc.modelspace()
    for start, end, layer in lines:
        msp.add_line(start, end, dxfattribs={"layer": layer})
    if block:
        block_def = doc.blocks.new("WALL_BLOCK")
        block_def.add_line((0, 0), (10, 0), dxfattribs={"layer": "WALL"})
        msp.add_blockref("WALL_BLOCK", (20.25, 5.5), dxfattribs={"layer": "WALL"})
    return doc


class RegistrationTests(unittest.TestCase):
    def test_float_offset_bbox_layers_and_unique_target_matches(self):
        source = _doc_with_lines(
            [
                ((0, 0), (10, 0), "WALL"),
                ((0, 5), (10, 5), "WALL"),
                ((0, 10), (10, 10), "WALL"),
                ((100, 100), (110, 100), "FRAME"),
            ]
        )
        target = _doc_with_lines(
            [
                ((100.25, -20.5), (110.25, -20.5), "WALL"),
                ((100.25, -15.5), (110.25, -15.5), "WALL"),
                ((100.25, -10.5), (110.25, -10.5), "WALL"),
                ((0, 0), (10, 0), "FRAME"),
            ]
        )
        result = register_translation(
            source,
            target,
            (0, -1, 11, 11),
            (99, -22, 112, -9),
            layers={"WALL"},
            tolerance=0.01,
            min_matches=3,
        )
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["matches"], 3)
        self.assertAlmostEqual(result["offset"][0], 100.25)
        self.assertAlmostEqual(result["offset"][1], -20.5)
        self.assertEqual(result["max_residual"], 0.0)
        self.assertEqual(result["rms_residual"], 0.0)

    def test_insert_is_matched_after_virtual_entity_transform(self):
        source = _doc_with_lines([], block=True)
        target = _doc_with_lines([], block=True)
        # Move the target INSERT so the virtual line is offset from source.
        target.modelspace()[0].dxf.insert = (120.75, -9.25, 0)
        result = register_translation(
            source,
            target,
            (19, 4, 32, 8),
            (119, -11, 133, -8),
            layers={"WALL"},
            tolerance=0.001,
            min_matches=1,
        )
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["matches"], 1)
        self.assertAlmostEqual(result["offset"][0], 100.5)
        self.assertAlmostEqual(result["offset"][1], -14.75)

    def test_equal_translation_candidates_are_ambiguous(self):
        source = _doc_with_lines(
            [((0, 0), (10, 0), "WALL"), ((0, 5), (10, 5), "WALL")]
        )
        target = _doc_with_lines(
            [
                ((20, 0), (30, 0), "WALL"),
                ((20, 5), (30, 5), "WALL"),
                ((40, 0), (50, 0), "WALL"),
                ((40, 5), (50, 5), "WALL"),
            ]
        )
        result = register_translation(
            source,
            target,
            (-1, -1, 11, 6),
            (19, -1, 51, 6),
            layers={"WALL"},
            tolerance=0.001,
            min_matches=2,
        )
        self.assertEqual(result["status"], "ambiguous")
        self.assertEqual(result["matches"], 2)
        self.assertEqual(result["runner_up_matches"], 2)
        self.assertIsNone(result["offset"])

    def test_floor_plan_cli_enriches_config_and_reports_failure_status(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            source_path = root / "source.dxf"
            target_path = root / "target.dxf"
            _doc_with_lines(
                [
                    ((0, 0), (10, 0), "WALL"),
                    ((0, 5), (10, 5), "WALL"),
                    ((0, 10), (10, 10), "WALL"),
                ]
            ).saveas(source_path)
            _doc_with_lines(
                [
                    ((100, 2), (110, 2), "WALL"),
                    ((100, 7), (110, 7), "WALL"),
                    ((100, 12), (110, 12), "WALL"),
                ]
            ).saveas(target_path)
            config_path = root / "floors.json"
            report_path = root / "report.json"
            config_path.write_text(
                json.dumps(
                    {
                        "floors": [
                            {
                                "floor": "F1",
                                "source_bbox": [-1, -1, 11, 11],
                                "target_bbox": [99, 1, 111, 13],
                                "layers": ["WALL"],
                                "target_layer": "DEV",
                                "visible": False,
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )
            command = [
                sys.executable,
                str(Path(__file__).resolve().parents[2] / "scripts" / "vote_delta_by_content.py"),
                str(source_path),
                str(target_path),
                "--floor-plan",
                str(config_path),
                "--json-report",
                str(report_path),
            ]
            result = subprocess.run(command, capture_output=True, text=True, encoding="utf-8",
                                    env={**os.environ, "PYTHONIOENCODING": "utf-8"})
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            enriched = json.loads(report_path.read_text(encoding="utf-8"))
            floor = enriched["floors"][0]
            self.assertEqual(floor["floor"], "F1")
            self.assertEqual(floor["target_layer"], "DEV")
            self.assertEqual(floor["visible"], False)
            self.assertEqual(floor["offset"], [100.0, 2.0])
            self.assertEqual(floor["registration"]["status"], "ok")

    def test_floor_plan_requires_building_layers_before_registration(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            frames = [((0, 0), (50, 0), "FRAME"),
                      ((50, 0), (50, 50), "FRAME"),
                      ((50, 50), (0, 50), "FRAME"),
                      ((0, 50), (0, 0), "FRAME")]
            source_lines = [((10, y), (20, y), "WALL") for y in (100, 110, 120)]
            target_lines = [((110, y + 2), (120, y + 2), "WALL") for y in (100, 110, 120)]
            _doc_with_lines(frames + source_lines).saveas(root / "source.dxf")
            _doc_with_lines(frames + target_lines).saveas(root / "target.dxf")
            config = {"floors": [{"floor": "F1", "source_bbox": [-1, -1, 200, 200],
                                   "target_bbox": [-1, -1, 200, 200]}]}
            (root / "floors.json").write_text(json.dumps(config), encoding="utf-8")
            result = subprocess.run(
                [sys.executable, str(Path(__file__).resolve().parents[2] / "scripts" /
                                     "vote_delta_by_content.py"),
                 str(root / "source.dxf"), str(root / "target.dxf"),
                 "--floor-plan", str(root / "floors.json"),
                 "--json-report", str(root / "report.json")],
                capture_output=True, text=True, encoding="utf-8",
                env={**os.environ, "PYTHONIOENCODING": "utf-8"},
            )
            self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertFalse((root / "report.json").exists())
            config["floors"][0]["layers"] = ["WALL"]
            (root / "floors.json").write_text(json.dumps(config), encoding="utf-8")
            result = subprocess.run(result.args, capture_output=True, text=True, encoding="utf-8",
                                    env={**os.environ, "PYTHONIOENCODING": "utf-8"})
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            report = json.loads((root / "report.json").read_text(encoding="utf-8"))
            self.assertEqual(report["floors"][0]["offset"], [100.0, 2.0])


if __name__ == "__main__":
    unittest.main()
