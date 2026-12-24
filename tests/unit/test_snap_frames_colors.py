import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import ezdxf
from PIL import Image


class SnapFramesColorTests(unittest.TestCase):
    @property
    def project(self):
        return Path(__file__).resolve().parents[2]

    def test_full_aci_palette_is_used_for_colored_render(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            dxf = root / "colors.dxf"
            outdir = root / "out"

            doc = ezdxf.new("R2010")
            doc.layers.add("C12", color=12)
            doc.modelspace().add_line(
                (0, 500),
                (1000, 500),
                dxfattribs={"layer": "C12"},
            )
            doc.saveas(dxf)

            result = subprocess.run(
                [
                    sys.executable,
                    str(self.project / "scripts" / "snap_frames.py"),
                    str(dxf),
                    str(outdir),
                    "--frame",
                    "0,0,1000,1000",
                    "--scale",
                    "1",
                    "--color",
                    "--bg",
                    "black",
                    "--name-by",
                    "index",
                ],
                cwd=self.project,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=120,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

            image = Image.open(outdir / "框00.png").convert("RGB")
            red, green, blue = image.getpixel((500, 500))
            self.assertGreater(red, 100)
            self.assertLess(green, 40)
            self.assertLess(blue, 40)


if __name__ == "__main__":
    unittest.main()
