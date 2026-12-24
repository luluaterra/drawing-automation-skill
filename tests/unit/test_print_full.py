import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import ezdxf
from PIL import Image


def make_dimension_point_drawing(path: Path, insunits: int = 4) -> Path:
    doc = ezdxf.new("R2010", setup=True)
    doc.header["$INSUNITS"] = insunits
    doc.layers.add("BASE", color=1)
    doc.layers.add("PT", color=3)
    doc.layers.add("TXT", color=4)
    msp = doc.modelspace()
    msp.add_line((0, 0), (100, 0), dxfattribs={"layer": "BASE"})
    msp.add_point((50, 50), dxfattribs={"layer": "PT"})
    msp.add_text(
        "HELLO",
        dxfattribs={"height": 10, "layer": "TXT"},
    ).set_placement((10, 20))
    msp.add_linear_dim(
        base=(0, 30),
        p1=(0, 0),
        p2=(100, 0),
        dxfattribs={"layer": "BASE"},
    ).render()
    doc.saveas(path)
    return path


class PrintFullTests(unittest.TestCase):
    @property
    def project(self):
        return Path(__file__).resolve().parents[2]

    def run_tool(self, *args):
        return subprocess.run(
            [sys.executable, str(self.project / "scripts" / "print_full.py"), *args],
            cwd=self.project,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=180,
        )

    def test_full_print_has_dimension_point_black_background_and_manifest(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            source = make_dimension_point_drawing(root / "case.dxf")
            output = root / "out.png"
            result = self.run_tool(
                str(source), str(output),
                "--width-px", "320", "--render-dpi", "100",
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            image = Image.open(output).convert("RGB")
            self.assertEqual(image.size, (320, 160))
            self.assertEqual(image.getpixel((0, 0)), (0, 0, 0))
            self.assertTrue(any(
                pixel != (0, 0, 0) for pixel in image.getdata()
            ))

            manifest = json.loads(output.with_suffix(".json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["workflow"], "5-full-print")
            self.assertEqual(manifest["output"]["width"], 320)
            self.assertEqual(manifest["output"]["height"], 160)
            self.assertEqual(manifest["output"]["renderer"], "full")
            self.assertIn("DIMENSION", manifest["entities"]["by_type"])
            self.assertIn("POINT", manifest["entities"]["by_type"])
            self.assertEqual(manifest["units"]["code"], 4)
            self.assertTrue(manifest["output"]["sha256"])
            self.assertEqual(manifest["qa"]["status"], "pass")

    def test_full_print_refuses_overwrite(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            source = make_dimension_point_drawing(root / "case.dxf")
            output = root / "out.png"
            first = self.run_tool(
                str(source), str(output),
                "--width-px", "320", "--render-dpi", "100",
            )
            self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
            before = output.read_bytes()
            second = self.run_tool(
                str(source), str(output),
                "--width-px", "320", "--render-dpi", "100",
            )
            self.assertNotEqual(second.returncode, 0)
            self.assertEqual(output.read_bytes(), before)
            third = self.run_tool(
                str(source), str(output),
                "--width-px", "320", "--render-dpi", "100", "--overwrite",
            )
            self.assertEqual(third.returncode, 0, third.stdout + third.stderr)

    def test_full_print_dry_run_writes_nothing(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            source = make_dimension_point_drawing(root / "case.dxf")
            output = root / "out.png"
            result = self.run_tool(
                str(source), str(output),
                "--width-px", "320", "--dry-run",
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertFalse(output.exists())
            self.assertFalse(output.with_suffix(".json").exists())

    def test_unknown_units_do_not_claim_meters(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            source = make_dimension_point_drawing(root / "case.dxf", insunits=0)
            output = root / "out.png"
            result = self.run_tool(
                str(source), str(output),
                "--width-px", "320", "--render-dpi", "100",
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            manifest = json.loads(output.with_suffix(".json").read_text(encoding="utf-8"))
            self.assertFalse(manifest["units"]["known"])
            self.assertIsNone(manifest["extent"]["width_m"])
            self.assertIsNone(manifest["output"]["effective_dpi"])

    def test_empty_drawing_fails_clearly(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            source = root / "empty.dxf"
            doc = ezdxf.new("R2010")
            doc.saveas(source)
            output = root / "out.png"
            result = self.run_tool(
                str(source), str(output),
                "--width-px", "320",
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("没有可渲染实体", result.stdout + result.stderr)
            self.assertFalse(output.exists())


if __name__ == "__main__":
    unittest.main()
