import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import ezdxf


def make_floor_check_drawing(path: Path) -> Path:
    doc = ezdxf.new("R2010")
    for layer in ("面积线", "LABELS", "PUB_TEXT"):
        doc.layers.add(layer)
    modelspace = doc.modelspace()
    modelspace.add_lwpolyline(
        [(0, 0), (1000, 0), (1000, 1000), (0, 1000)],
        close=True,
        dxfattribs={"layer": "面积线"},
    )
    modelspace.add_mtext(
        r"{\Fsimplex|b0;1-JK1}",
        dxfattribs={"layer": "LABELS", "insert": (500, 500), "char_height": 30},
    )
    modelspace.add_mtext(
        "一层平面图",
        dxfattribs={"layer": "PUB_TEXT", "insert": (500, 900), "char_height": 50},
    )
    doc.saveas(path)
    return path


class FrameToolTests(unittest.TestCase):
    @property
    def project(self):
        return Path(__file__).resolve().parents[2]

    def test_verify_panel_floor_reads_formatted_mtext_labels(self):
        with tempfile.TemporaryDirectory() as td:
            path = make_floor_check_drawing(Path(td) / "floor.dxf")
            result = subprocess.run(
                [
                    sys.executable,
                    str(self.project / "scripts" / "verify_panel_floor.py"),
                    str(path),
                    "--frame-layer",
                    "面积线",
                    "--frame-minw",
                    "100",
                    "--frame-minh",
                    "100",
                    "--label-re",
                    r"^(\d+)-JK",
                    "--label-floor-map",
                    "1=1F",
                    "--title-layers",
                    "PUB_TEXT",
                    "--num-layers",
                    "",
                ],
                cwd=self.project,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=120,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_shared_floor_title_accepts_each_member(self):
        from floor_naming import floor_members
        self.assertEqual(floor_members('8F9F'), {'8', '9'})
        self.assertEqual(floor_members('11-13F'), {'11', '12', '13'})
        self.assertEqual(floor_members('F9'), {'9'})
        self.assertEqual(floor_members('B1-B4'), {'B1', 'B2', 'B3', 'B4'})

    def test_shared_floor_checker_accepts_label_inside_range(self):
        with tempfile.TemporaryDirectory() as td:
            path = make_floor_check_drawing(Path(td) / 'floor.dxf')
            doc = ezdxf.readfile(path)
            for entity in doc.modelspace().query('MTEXT'):
                entity.text = '11-13层平面图' if entity.dxf.layer == 'PUB_TEXT' else '12-JK1'
            doc.saveas(path)
            result = subprocess.run(
                [sys.executable, str(self.project / 'scripts' / 'verify_panel_floor.py'),
                 str(path), '--frame-layer', '面积线', '--frame-minw', '100',
                 '--frame-minh', '100', '--label-re', r'^(\d+)-JK',
                 '--label-floor-map', '12=12F', '--title-layers', 'PUB_TEXT'],
                capture_output=True, text=True, encoding='utf-8', errors='replace')
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_invalid_floor_range_cannot_pass_shared_floor_check(self):
        with tempfile.TemporaryDirectory() as td:
            path = make_floor_check_drawing(Path(td) / 'floor.dxf')
            result = subprocess.run(
                [sys.executable, str(self.project / 'scripts' / 'verify_panel_floor.py'),
                 str(path), '--frame-layer', '面积线', '--frame-minw', '100',
                 '--frame-minh', '100', '--label-re', r'^(\d+)-JK',
                 '--label-floor-map', '1=3-1F', '--title-layers', 'PUB_TEXT'],
                capture_output=True, text=True, encoding='utf-8', errors='replace')
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
