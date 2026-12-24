import sys
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import ezdxf

from skillcore.hatch_sanity import (
    filter_self_intersecting_loops,
    loop_self_intersections,
    sanitize_doc_hatches,
)


class HatchSanityTests(unittest.TestCase):
    def test_square_is_not_self_intersecting_but_bowtie_is(self):
        square = [(0, 0), (10, 0), (10, 10), (0, 10), (0, 0)]
        bowtie = [(0, 0), (10, 10), (10, 0), (0, 10), (0, 0)]
        self.assertEqual(loop_self_intersections(square, limit=4), 0)
        self.assertGreaterEqual(loop_self_intersections(bowtie, limit=4), 1)

    def test_only_large_outlier_self_intersecting_loop_is_dropped(self):
        loops = [[(0, 0), (800, 0), (800, 800), (0, 800), (0, 0)] for _ in range(5)]
        # 60 点、外接矩形远大于柱截面、反复交叉的异常边界
        big = [
            (0, 0), (100000, 100000), (100000, 0), (0, 100000)
        ] * 15
        loops.append(big)
        kept, dropped = filter_self_intersecting_loops(loops)
        self.assertEqual(len(kept), 5)
        self.assertEqual(len(dropped), 1)
        self.assertGreaterEqual(dropped[0]["self_intersections"], 4)
        self.assertGreater(dropped[0]["bbox"][2] - dropped[0]["bbox"][0], 1000)

    def test_normal_large_outer_loop_with_small_islands_is_kept(self):
        loops = [[(0, 0), (800, 0), (800, 800), (0, 800), (0, 0)] for _ in range(5)]
        outer = [(0, 0), (100000, 0), (100000, 100000), (0, 100000), (0, 0)]
        loops.append(outer)
        kept, dropped = filter_self_intersecting_loops(loops)
        self.assertEqual(len(kept), 6)
        self.assertEqual(dropped, [])

    def test_sanitize_doc_hatches_removes_only_bad_path(self):
        doc = ezdxf.new()
        block = doc.blocks.new(name="TEST_HATCH_BLOCK")
        hatch = block.add_hatch(dxfattribs={"layer": "COLU"})
        hatch.dxf.solid_fill = 1
        hatch.dxf.pattern_name = "SOLID"
        for index in range(3):
            base = index * 2000
            hatch.paths.add_polyline_path(
                [(base, 0), (base + 800, 0), (base + 800, 800), (base, 800)],
                is_closed=True,
            )
        big = [
            (0, -100000), (100000, 0), (0, 0), (100000, -100000)
        ] * 15
        hatch.paths.add_polyline_path(big, is_closed=True)
        records = sanitize_doc_hatches(doc)
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["block"], "TEST_HATCH_BLOCK")
        self.assertEqual(records[0]["layer"], "COLU")
        self.assertEqual(len(hatch.paths), 3)


if __name__ == "__main__":
    unittest.main()
