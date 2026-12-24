import tempfile
import subprocess
import sys
import unittest
from pathlib import Path

from PIL import Image

from skillcore.render_quality import dense_tiles
from tests.fixtures.dxf_factory import make_frame_drawing


class RenderQualityTests(unittest.TestCase):
    def _image(self, td, background, foreground=None):
        image = Image.new("L", (128, 128), background)
        if foreground is not None:
            image.paste(foreground, (0, 0, 64, 64))
        path = Path(td) / "image.png"
        image.save(path)
        return path

    def test_white_background_uses_dark_pixels(self):
        with tempfile.TemporaryDirectory() as td:
            path = self._image(td, 255, 0)
            result = dense_tiles(path, background="white")
            self.assertEqual(result[0], 1)

    def test_black_background_uses_light_pixels(self):
        with tempfile.TemporaryDirectory() as td:
            path = self._image(td, 0, 255)
            result = dense_tiles(path, background="black")
            self.assertEqual(result[0], 1)

    def test_black_background_empty_image_has_no_dense_tiles(self):
        with tempfile.TemporaryDirectory() as td:
            path = self._image(td, 0)
            result = dense_tiles(path, background="black")
            self.assertEqual(result[0], 0)

    def test_dense_white_patch_on_black_is_detected(self):
        with tempfile.TemporaryDirectory() as td:
            path = self._image(td, 0, 255)
            result = dense_tiles(path, background="black", threshold=0.9)
            self.assertEqual(result[0], 1)

    def test_snap_refuses_existing_png_without_overwrite(self):
        project = Path(__file__).resolve().parents[2]
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            source = make_frame_drawing(root / "frame.dxf")
            output = root / "out"
            output.mkdir()
            existing = output / "框00.png"
            existing.write_bytes(b"old")
            command = [
                sys.executable,
                str(project / "scripts" / "snap_frames.py"),
                str(source),
                str(output),
                "--frame-layer",
                "000_WK",
                "--scale",
                "20",
            ]
            refused = subprocess.run(
                command,
                cwd=project,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=120,
            )
            self.assertEqual(refused.returncode, 0, refused.stdout + refused.stderr)
            self.assertEqual(existing.read_bytes(), b"old")

            replaced = subprocess.run(
                command + ["--overwrite"],
                cwd=project,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=120,
            )
            self.assertEqual(replaced.returncode, 0, replaced.stdout + replaced.stderr)
            self.assertTrue(existing.read_bytes().startswith(b"\x89PNG"))


if __name__ == "__main__":
    unittest.main()
