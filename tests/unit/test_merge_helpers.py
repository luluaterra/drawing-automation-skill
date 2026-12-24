import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import ezdxf

from merge_device_into_target import (
    is_bound_xref_layer,
    layer_count_errors,
)
from tests.fixtures.dxf_factory import (
    make_dimension_source,
    make_line_drawing,
)


class MergeHelperTests(unittest.TestCase):
    @property
    def project(self):
        return Path(__file__).resolve().parents[2]

    def test_bound_xref_layer_is_detected(self):
        self.assertTrue(is_bound_xref_layer("2021年底图$0$WALL"))
        self.assertFalse(is_bound_xref_layer("WALL"))

    def test_default_merge_excludes_bound_xref(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src = root / "source.dxf"
            source = ezdxf.new("R2010")
            source.layers.add("2021年底图$0$WALL", color=2)
            source.modelspace().add_line(
                (0, 0),
                (5, 0),
                dxfattribs={"layer": "2021年底图$0$WALL"},
            )
            source.saveas(src)
            dst = make_line_drawing(root / "target.dxf")
            out = root / "out.dxf"
            result = subprocess.run(
                [
                    sys.executable,
                    str(self.project / "scripts" / "merge_device_into_target.py"),
                    str(src),
                    str(dst),
                    str(out),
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
            doc = ezdxf.readfile(out)
            self.assertFalse(
                any("$0$" in entity.dxf.layer for entity in doc.modelspace())
            )

    def test_keep_xref_includes_bound_xref(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src = root / "source.dxf"
            source = ezdxf.new("R2010")
            source.layers.add("2021年底图$0$WALL", color=2)
            source.modelspace().add_line(
                (0, 0),
                (5, 0),
                dxfattribs={"layer": "2021年底图$0$WALL"},
            )
            source.saveas(src)
            dst = make_line_drawing(root / "target.dxf")
            out = root / "out.dxf"
            result = subprocess.run(
                [
                    sys.executable,
                    str(self.project / "scripts" / "merge_device_into_target.py"),
                    str(src),
                    str(dst),
                    str(out),
                    "--keep-xref",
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
            doc = ezdxf.readfile(out)
            self.assertTrue(
                any("$0$" in entity.dxf.layer for entity in doc.modelspace())
            )

    def test_offset_moves_dimension_geometry_block(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src = make_dimension_source(root / "source.dxf")
            dst = make_line_drawing(root / "target.dxf")
            out = root / "out.dxf"
            result = subprocess.run(
                [
                    sys.executable,
                    str(self.project / "scripts" / "merge_device_into_target.py"),
                    str(src),
                    str(dst),
                    str(out),
                    "--only",
                    "DEV",
                    "--offset",
                    "100,100",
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
            doc = ezdxf.readfile(out)
            dimension = next(e for e in doc.modelspace() if e.dxftype() == "DIMENSION")
            self.assertEqual(tuple(dimension.dxf.defpoint), (100.0, 110.0, 0.0))
            block = doc.blocks.get(dimension.dxf.geometry)
            ys = []
            for entity in block:
                if entity.dxftype() == "LINE":
                    ys.extend([entity.dxf.start.y, entity.dxf.end.y])
            self.assertTrue(ys)
            self.assertGreaterEqual(min(ys), 100)

    def test_layer_count_errors_reports_mismatch(self):
        errors = layer_count_errors(
            {"WALL": 1},
            {"DEV": 2},
            {"WALL": 1, "DEV": 1},
        )
        self.assertEqual(len(errors), 1)
        self.assertIn("DEV", errors[0])


if __name__ == "__main__":
    unittest.main()
