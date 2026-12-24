import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import ezdxf

from skillcore.validation import _new_fix_messages, report_ok, validate_dxf
from tests.fixtures.dxf_factory import (
    make_block_text_drawing,
    make_duplicate_handle_dxf,
    make_line_drawing,
    make_source_line,
    make_text_with_fixed_style,
    set_raw_handseed,
)


class OutputValidationTests(unittest.TestCase):
    def test_baseline_fixes_ignore_handle_renumbering(self):
        class Fix:
            def __init__(self, message):
                self.message = message

        fixes = [Fix("Deleted X(#20) with owner #1F.")]
        baseline = ["Deleted X(#AA) with owner #A9."]
        self.assertEqual(_new_fix_messages(fixes, baseline), ())

    def test_validation_reports_duplicate_handles(self):
        with tempfile.TemporaryDirectory() as td:
            path = make_duplicate_handle_dxf(Path(td) / "duplicate.dxf")
            report = validate_dxf(path, oda_check=False)
            self.assertFalse(report_ok(report))
            self.assertIn("20", report.duplicate_handles)

    def test_finalize_does_not_replace_target_when_validation_fails(self):
        from skillcore.output import finalize_dxf

        with tempfile.TemporaryDirectory() as td:
            temp = Path(td) / "bad.tmp.dxf"
            final = Path(td) / "final.dxf"
            temp.write_text("not a dxf", encoding="ascii")
            final.write_text("old", encoding="ascii")
            report = finalize_dxf(temp, final, oda_check=False)
            self.assertFalse(report_ok(report))
            self.assertEqual(final.read_text(encoding="ascii"), "old")


class InjectSafetyTests(unittest.TestCase):
    @property
    def project(self):
        return Path(__file__).resolve().parents[2]

    def _run_inject(self, dst, out, src, *extra):
        script = self.project / "scripts" / "inject3in1.py"
        group = (
            f"src={src}|layer=SRC|type=LINE|"
            "dstlayer=000_TEST|dstcolor=7|dx=0|dy=0"
        )
        return subprocess.run(
            [
                sys.executable,
                str(script),
                "--dst",
                str(dst),
                "--out",
                str(out),
                "--group",
                group,
                "--no-oda-check",
                *extra,
            ],
            cwd=self.project,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
        )

    def test_inject_low_handseed_creates_no_duplicate_handles(self):
        with tempfile.TemporaryDirectory() as td:
            dst = make_line_drawing(Path(td) / "target.dxf")
            set_raw_handseed(dst, "2F")
            src = make_source_line(Path(td) / "source.dxf")
            out = Path(td) / "out.dxf"
            result = self._run_inject(dst, out, src)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            report = validate_dxf(out, oda_check=False)
            self.assertEqual(report.duplicate_handles, ())
            self.assertEqual(report.new_fixes, ())
            self.assertTrue(report.handseed_ok)

    def test_inject_refuses_same_input_and_output(self):
        with tempfile.TemporaryDirectory() as td:
            dst = make_line_drawing(Path(td) / "target.dxf")
            src = make_source_line(Path(td) / "source.dxf")
            before = dst.read_bytes()
            result = self._run_inject(dst, dst, src)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(dst.read_bytes(), before)

    def test_inject_refuses_overwriting_source_group(self):
        with tempfile.TemporaryDirectory() as td:
            dst = make_line_drawing(Path(td) / "target.dxf")
            src = make_source_line(Path(td) / "source.dxf")
            before = src.read_bytes()
            result = self._run_inject(dst, src, src)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(src.read_bytes(), before)

    def test_inject_dry_run_writes_no_output(self):
        with tempfile.TemporaryDirectory() as td:
            dst = make_line_drawing(Path(td) / "target.dxf")
            src = make_source_line(Path(td) / "source.dxf")
            out = Path(td) / "out.dxf"
            result = self._run_inject(dst, out, src, "--dry-run")
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertFalse(out.exists())

    def test_inject_fails_when_fixed_styles_have_no_fallback(self):
        with tempfile.TemporaryDirectory() as td:
            dst = make_text_with_fixed_style(Path(td) / "target.dxf")
            src = make_text_with_fixed_style(Path(td) / "source.dxf")
            out = Path(td) / "out.dxf"
            group = (
                f"src={src}|layer=SRC|type=TEXT|"
                "dstlayer=000_TEST|dstcolor=7|dx=0|dy=0"
            )
            script = self.project / "scripts" / "inject3in1.py"
            result = subprocess.run(
                [
                    sys.executable,
                    str(script),
                    "--dst",
                    str(dst),
                    "--out",
                    str(out),
                    "--group",
                    group,
                    "--no-oda-check",
                ],
                cwd=self.project,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=120,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse(out.exists())


class WriterSafetyTests(unittest.TestCase):
    @property
    def project(self):
        return Path(__file__).resolve().parents[2]

    def test_drop_layer_refuses_same_input_and_output(self):
        with tempfile.TemporaryDirectory() as td:
            path = make_line_drawing(Path(td) / "drawing.dxf")
            before = path.read_bytes()
            result = subprocess.run(
                [
                    sys.executable,
                    str(self.project / "scripts" / "drop_layer.py"),
                    str(path),
                    str(path),
                    "BASE",
                ],
                cwd=self.project,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=120,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(path.read_bytes(), before)

    def test_explode_layer_text_refuses_same_input_and_output(self):
        with tempfile.TemporaryDirectory() as td:
            path = make_block_text_drawing(Path(td) / "drawing.dxf")
            before = path.read_bytes()
            result = subprocess.run(
                [
                    sys.executable,
                    str(self.project / "scripts" / "explode_layer_text.py"),
                    str(path),
                    str(path),
                    "EVTR",
                ],
                cwd=self.project,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=120,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(path.read_bytes(), before)

    def test_drop_layer_writes_valid_output(self):
        with tempfile.TemporaryDirectory() as td:
            path = make_line_drawing(Path(td) / "drawing.dxf")
            output = Path(td) / "output.dxf"
            result = subprocess.run(
                [
                    sys.executable,
                    str(self.project / "scripts" / "drop_layer.py"),
                    str(path),
                    str(output),
                    "BASE",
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
            doc = ezdxf.readfile(output)
            self.assertFalse(any(e.dxf.layer == "BASE" for e in doc.modelspace()))

    def test_explode_layer_text_writes_valid_output(self):
        with tempfile.TemporaryDirectory() as td:
            path = make_block_text_drawing(Path(td) / "drawing.dxf")
            output = Path(td) / "output.dxf"
            result = subprocess.run(
                [
                    sys.executable,
                    str(self.project / "scripts" / "explode_layer_text.py"),
                    str(path),
                    str(output),
                    "EVTR",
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
            doc = ezdxf.readfile(output)
            self.assertTrue(
                any(e.dxf.layer == "000_块内文字" for e in doc.modelspace())
            )


if __name__ == "__main__":
    unittest.main()
