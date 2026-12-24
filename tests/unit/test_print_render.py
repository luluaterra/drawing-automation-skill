import unittest

import ezdxf

from skillcore.print_render import (
    Extent,
    choose_renderer,
    compute_output_size,
    content_extents,
    entity_census,
    fast_unsupported,
    parse_extent,
)


class PrintRenderTests(unittest.TestCase):
    def test_output_size_preserves_aspect_ratio(self):
        extent = Extent(0, 0, 576.9887017225847, 429.77906382642686)
        self.assertEqual(compute_output_size(extent, 8640), (8640, 6436))

    def test_parse_extent_normalizes_reversed_points(self):
        extent = parse_extent("10,20,0,0")
        self.assertEqual((extent.minx, extent.miny, extent.maxx, extent.maxy),
                         (0, 0, 10, 20))

    def test_content_extents_and_nested_census(self):
        doc = ezdxf.new("R2010", setup=True)
        doc.layers.add("BASE")
        block = doc.blocks.new("DIMBLOCK")
        block.add_point((1, 1))
        block.add_line((0, 0), (10, 10))
        msp = doc.modelspace()
        msp.add_blockref("DIMBLOCK", (0, 0))
        msp.add_linear_dim(base=(0, 20), p1=(0, 0), p2=(10, 0)).render()
        census = entity_census(doc)
        self.assertGreaterEqual(census["POINT"], 1)
        self.assertGreaterEqual(census["DIMENSION"], 1)
        self.assertIn("DIMENSION", fast_unsupported(census))
        self.assertEqual(choose_renderer("auto", census).name, "full")
        self.assertGreater(content_extents(doc).width, 0)

    def test_auto_keeps_fast_for_supported_drawing(self):
        doc = ezdxf.new("R2010")
        doc.modelspace().add_line((0, 0), (1, 1))
        self.assertEqual(choose_renderer("auto", entity_census(doc)).name, "fast")


if __name__ == "__main__":
    unittest.main()
