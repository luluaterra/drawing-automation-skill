import os
import tempfile
import unittest
from pathlib import Path

from skillcore.paths import UnsafeOutputError, assert_distinct_paths, atomic_target


class PathSafetyTests(unittest.TestCase):
    def test_same_relative_path_is_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            source = Path(td) / "drawing.dxf"
            source.write_text("0\nEOF\n", encoding="ascii")

            with self.assertRaises(UnsafeOutputError):
                assert_distinct_paths([source], source)

    def test_existing_hardlink_target_is_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            source = Path(td) / "source.dxf"
            alias = Path(td) / "alias.dxf"
            source.write_text("0\nEOF\n", encoding="ascii")
            os.link(source, alias)

            with self.assertRaises(UnsafeOutputError):
                assert_distinct_paths([source], alias)

    def test_atomic_target_keeps_existing_file_on_exception(self):
        with tempfile.TemporaryDirectory() as td:
            final = Path(td) / "output.dxf"
            final.write_text("old", encoding="ascii")
            temp_path = None

            with self.assertRaises(RuntimeError):
                with atomic_target(final) as candidate:
                    temp_path = candidate
                    candidate.write_text("new", encoding="ascii")
                    raise RuntimeError("validation failed")

            self.assertEqual(final.read_text(encoding="ascii"), "old")
            self.assertFalse(temp_path.exists())


if __name__ == "__main__":
    unittest.main()
