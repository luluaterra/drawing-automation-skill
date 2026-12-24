import tempfile
import unittest
from pathlib import Path

from skillcore.handles import allocate_handles, max_dxf_handle


SAMPLE = """  0
SECTION
  2
HEADER
  9
$HANDSEED
  5
10
  0
ENDSEC
  0
SECTION
  2
TABLES
  0
LAYER
  5
2F
  0
ENDSEC
  0
SECTION
  2
ENTITIES
  0
LINE
  5
30
  0
ENDSEC
  0
EOF
"""


class HandleTests(unittest.TestCase):
    def _write_sample(self, td):
        path = Path(td) / "handles.dxf"
        path.write_text(SAMPLE, encoding="ascii", newline="")
        return path

    def test_max_handle_ignores_handseed_value(self):
        with tempfile.TemporaryDirectory() as td:
            self.assertEqual(max_dxf_handle(self._write_sample(td)), 0x30)

    def test_max_handle_reads_entities_and_tables(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "table-high.dxf"
            path.write_text(
                SAMPLE.replace("  5\n2F\n", "  5\n40\n", 1),
                encoding="ascii",
                newline="",
            )
            self.assertEqual(max_dxf_handle(path), 0x40)

    def test_allocate_handles_starts_after_exclusive_value(self):
        self.assertEqual(allocate_handles(0x30, 3), ["31", "32", "33"])


if __name__ == "__main__":
    unittest.main()
