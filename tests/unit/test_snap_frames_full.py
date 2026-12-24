import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import ezdxf
from PIL import Image

from tests.fixtures.dxf_factory import make_frame_drawing, make_line_drawing


def make_frame_with_dimension(path: Path) -> Path:
    doc = ezdxf.new("R2010", setup=True)
    doc.header["$INSUNITS"] = 4
    doc.layers.add("000_WK", color=7)
    doc.layers.add("DRAW", color=1)
    doc.layers.add("PT", color=3)
    msp = doc.modelspace()
    msp.add_lwpolyline(
        [(0, 0), (200, 0), (200, 200), (0, 200)],
        close=True,
        dxfattribs={"layer": "000_WK"},
    )
    msp.add_line((20, 100), (180, 100), dxfattribs={"layer": "DRAW"})
    msp.add_point((100, 150), dxfattribs={"layer": "PT"})
    msp.add_linear_dim(
        base=(20, 20),
        p1=(20, 100),
        p2=(180, 100),
        dxfattribs={"layer": "DRAW"},
    ).render()
    doc.saveas(path)
    return path


class SnapFramesFullTests(unittest.TestCase):
    @property
    def project(self):
        return Path(__file__).resolve().parents[2]

    def run_tool(self, *args):
        return subprocess.run(
            [sys.executable, str(self.project / "scripts" / "snap_frames.py"), *args],
            cwd=self.project,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=180,
        )

    def test_auto_selects_full_for_dimension_and_point(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            source = make_frame_with_dimension(root / "frame.dxf")
            outdir = root / "out"
            result = self.run_tool(
                str(source), str(outdir),
                "--frame-layer", "000_WK",
                "--width-px", "320",
                "--render-dpi", "100",
                "--color",
                "--bg", "black",
                "--name-by", "index",
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("auto -> full", result.stdout)
            image = Image.open(outdir / "框00.png").convert("RGB")
            self.assertEqual(image.size, (320, 320))
            manifest = json.loads(
                (outdir / "manifest.json").read_text(encoding="utf-8")
            )
            self.assertEqual(manifest["renderer"]["used"], "full")
            self.assertIn("DIMENSION", manifest["renderer"]["full_census"])
            self.assertIn("qa", manifest["frames"][0])

    def test_auto_keeps_fast_for_simple_frame(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            source = make_frame_drawing(root / "frame.dxf")
            outdir = root / "out"
            result = self.run_tool(
                str(source), str(outdir),
                "--frame-layer", "000_WK",
                "--width-px", "320",
                "--name-by", "index",
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("auto -> fast", result.stdout)
            manifest = json.loads(
                (outdir / "manifest.json").read_text(encoding="utf-8")
            )
            self.assertEqual(manifest["renderer"]["used"], "fast")

    def test_width_px_conflicts_with_scale(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            source = make_frame_drawing(root / "frame.dxf")
            result = self.run_tool(
                str(source), str(root / "out"),
                "--frame-layer", "000_WK",
                "--scale", "20",
                "--width-px", "320",
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("互斥", result.stdout + result.stderr)

    def test_no_frame_points_to_full_print(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            source = make_line_drawing(root / "line.dxf")
            result = self.run_tool(
                str(source), str(root / "out"),
                "--frame-layer", "000_WK",
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("print_full.py", result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
