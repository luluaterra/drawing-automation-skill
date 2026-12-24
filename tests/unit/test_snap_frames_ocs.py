# -*- coding: utf-8 -*-
"""snap_frames.py 的 OCS 回归测试：挤出方向 (0,0,-1) 的镜像弧不能丢、不能画错位置。

背景（2026-11-02 某高校项目变配电室实测）：天正/镜像后的 ARC 把圆心存成 OCS 坐标
（210/220/230 = 0,0,-1 时 x 取负）。旧解析器不换算就当 WCS 用，弧跑到 x 取负处，
被判「框外」整条丢弃 —— 7 条门弧静默消失，退出码仍是 0。
"""
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import ezdxf
from PIL import Image


def make_mirrored_arc_drawing(path: Path) -> Path:
    """1000×1000 外框 + 一条普通弧 + 一条 OCS 镜像弧（WCS 位置都是框内）。"""
    doc = ezdxf.new("R2010")
    doc.layers.add("000_Kuang")
    doc.layers.add("WINDOW")
    msp = doc.modelspace()
    msp.add_lwpolyline(
        [(0, 0), (1000, 0), (1000, 1000), (0, 1000)],
        close=True,
        dxfattribs={"layer": "000_Kuang"},
    )
    # 普通弧：WCS 圆心 (300, 300)，半径 100，0°~90°
    msp.add_arc((300, 300), 100, 0, 90, dxfattribs={"layer": "WINDOW"})
    # 镜像弧：OCS 圆心 (-700, 300)，挤出 (0,0,-1) => WCS 圆心 (700, 300)
    msp.add_arc(
        (-700, 300),
        100,
        0,
        90,
        dxfattribs={"layer": "WINDOW", "extrusion": (0, 0, -1)},
    )
    doc.saveas(path)
    return path


class SnapFramesOcsTests(unittest.TestCase):
    @property
    def project(self):
        return Path(__file__).resolve().parents[2]

    def _run(self, dxf: Path, outdir: Path, *extra):
        return subprocess.run(
            [
                sys.executable,
                str(self.project / "scripts" / "snap_frames.py"),
                str(dxf),
                str(outdir),
                "--frame-layer", "000_Kuang",
                "--scale", "1",
                "--name-by", "index",
                *extra,
            ],
            cwd=self.project,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )

    def test_mirrored_arc_is_not_dropped_and_lands_at_wcs_position(self):
        with tempfile.TemporaryDirectory() as td:
            dxf = make_mirrored_arc_drawing(Path(td) / "mirror.dxf")
            outdir = Path(td) / "out"

            dry = self._run(dxf, outdir, "--dry-run")
            self.assertEqual(dry.returncode, 0, dry.stdout + dry.stderr)
            self.assertIn("框外丢弃: 0", dry.stdout)
            self.assertIn("框内实体: 3", dry.stdout)   # 外框 1 + 弧 2

            run = self._run(dxf, outdir)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            png = outdir / "框00.png"
            self.assertTrue(png.exists(), run.stdout)
            img = Image.open(png).convert("L")
            # 镜像弧在 WCS 上是 90°~180°，取 135° 处的点 (700-70.7, 371.3)
            # 窗口 (0,0)-(1000,1000)、1px=1 单位 => 像素 (629, 1000-371=629)
            self.assertLess(img.crop((622, 622, 637, 637)).getextrema()[0], 128,
                            "镜像弧未画在 WCS 位置（可能仍按 OCS 落点）")
            # 旧口径下会画到 x 取负的位置，图像左半部该区域不应有墨
            self.assertGreater(img.crop((66, 622, 81, 637)).getextrema()[0], 200,
                               "疑似仍按 OCS 坐标绘制（x 为负）")


if __name__ == "__main__":
    unittest.main()
