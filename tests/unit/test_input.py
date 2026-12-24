import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from skillcore.input import (
    InputError,
    UnsupportedDxfError,
    detect_file_kind,
    prepare_dxf_path,
    prepared_dxf,
)
from tests.fixtures.dxf_factory import make_line_drawing


SIMPLE_DXF = b"  0\r\nSECTION\r\n  2\r\nENTITIES\r\n  0\r\nENDSEC\r\n  0\r\nEOF\r\n"


class InputDetectionTests(unittest.TestCase):
    def test_detects_ascii_dxf(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "sample.dxf"
            path.write_bytes(SIMPLE_DXF)
            self.assertEqual(detect_file_kind(path), "text-dxf")

    def test_detects_binary_dxf(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "binary.dxf"
            path.write_bytes(b"AutoCAD Binary DXF\r\nopaque")
            self.assertEqual(detect_file_kind(path), "binary-dxf")

    def test_missing_file_raises_clear_input_error(self):
        with self.assertRaises(InputError):
            detect_file_kind(r"C:\definitely-missing\drawing.dxf")

    def test_binary_dxf_is_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "binary.dxf"
            path.write_bytes(b"AutoCAD Binary DXF\r\nopaque")
            with self.assertRaises(UnsupportedDxfError):
                with prepared_dxf(path):
                    pass

    def test_prepare_dxf_path_returns_readable_path(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "sample.dxf"
            path.write_bytes(SIMPLE_DXF)
            prepared = prepare_dxf_path(path)
            self.assertEqual(prepared.path.read_bytes(), SIMPLE_DXF)

    @mock.patch("setup_oda.find_oda", return_value=None)
    def test_dwg_does_not_auto_install_when_disabled(self, find_oda):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "drawing.dwg"
            path.write_bytes(b"not checked by this test")
            with self.assertRaises(InputError):
                with prepared_dxf(
                    path,
                    allow_dwg=True,
                    auto_install_oda=False,
                ):
                    pass
            find_oda.assert_called_once()

    def test_verify_frame_cover_with_no_frames_fails_cleanly(self):
        project = Path(__file__).resolve().parents[2]
        with tempfile.TemporaryDirectory() as td:
            path = make_line_drawing(Path(td) / "drawing.dxf")
            result = subprocess.run(
                [
                    sys.executable,
                    str(project / "scripts" / "verify_frame_cover.py"),
                    str(path),
                    "MISSING_FRAME_LAYER",
                ],
                cwd=project,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=120,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertNotIn("Traceback", result.stderr)


if __name__ == "__main__":
    unittest.main()
