# -*- coding: utf-8 -*-
"""add_print_frame.py 的单元测试：四向极值、文字不参与、拉飞剔除、幂等、外扩。"""
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import ezdxf


def make_drawing(path: Path) -> Path:
    """墙体 1000×600 + 四角柱 + 一条远离主体的拉飞线 + 框内文字。"""
    doc = ezdxf.new("R2010")
    doc.layers.add("A-WALL-BRI")
    doc.layers.add("A-PUB-TEXT")
    msp = doc.modelspace()
    msp.add_lwpolyline(
        [(0, 0), (1000, 0), (1000, 600), (0, 600)],
        close=True,
        dxfattribs={"layer": "A-WALL-BRI"},
    )
    for x, y in ((0, 0), (990, 0), (0, 590), (990, 590)):
        msp.add_lwpolyline(
            [(x, y), (x + 10, y), (x + 10, y + 10), (x, y + 10)],
            close=True,
            dxfattribs={"layer": "A-WALL-BRI"},
        )
    # 制图拉飞：中心距主体约 7 万，应被 --fly-ratio 剔除
    msp.add_line((50000, 50000), (50010, 50010), dxfattribs={"layer": "A-WALL-BRI"})
    msp.add_text(
        "测试房间",
        dxfattribs={"layer": "A-PUB-TEXT", "insert": (500, 300), "height": 20},
    )
    doc.saveas(path)
    return path


def frames_of(path: Path, layer: str = "000_Kuang"):
    doc = ezdxf.readfile(path)
    return [e for e in doc.modelspace()
            if e.dxftype() == "LWPOLYLINE" and e.dxf.layer == layer]


class AddPrintFrameTests(unittest.TestCase):
    @property
    def project(self) -> Path:
        return Path(__file__).resolve().parents[2]

    def run_tool(self, *args):
        return subprocess.run(
            [sys.executable, str(self.project / "scripts" / "add_print_frame.py"), *args],
            cwd=self.project,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=180,
        )

    def test_frame_follows_extremes_and_skips_text(self):
        with tempfile.TemporaryDirectory() as td:
            src = make_drawing(Path(td) / "in.dxf")
            out = Path(td) / "out.dxf"
            result = self.run_tool(str(src), str(out), "--no-oda-check")
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("拉飞剔除: 1 个", result.stdout)

            frames = frames_of(out)
            self.assertEqual(len(frames), 1, "应只新增一条外框")
            pts = [(round(x, 3), round(y, 3)) for x, y in frames[0].get_points("xy")]
            self.assertEqual(pts, [(0.0, 0.0), (1000.0, 0.0), (1000.0, 600.0), (0.0, 600.0)])
            self.assertTrue(frames[0].closed)
            self.assertEqual(frames[0].dxf.color, 1)
            self.assertEqual(frames[0].dxf.lineweight, 50)

    def test_margin_expands_frame(self):
        with tempfile.TemporaryDirectory() as td:
            src = make_drawing(Path(td) / "in.dxf")
            out = Path(td) / "out.dxf"
            result = self.run_tool(str(src), str(out), "--no-oda-check", "--margin", "50")
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            pts = [(round(x, 3), round(y, 3)) for x, y in frames_of(out)[0].get_points("xy")]
            self.assertEqual(pts, [(-50.0, -50.0), (1050.0, -50.0),
                                   (1050.0, 650.0), (-50.0, 650.0)])

    def test_rerun_replaces_instead_of_duplicating(self):
        with tempfile.TemporaryDirectory() as td:
            src = make_drawing(Path(td) / "in.dxf")
            once = Path(td) / "once.dxf"
            twice = Path(td) / "twice.dxf"
            first = self.run_tool(str(src), str(once), "--no-oda-check")
            self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
            second = self.run_tool(str(once), str(twice), "--no-oda-check")
            self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
            self.assertIn("替换 1", second.stdout)
            self.assertEqual(len(frames_of(twice)), 1, "重跑不应产生重复框")


if __name__ == "__main__":
    unittest.main()
