import unittest

from skillcore.units import unit_info


class UnitTests(unittest.TestCase):
    def test_known_millimeter_units(self):
        info = unit_info(4)
        self.assertTrue(info.known)
        self.assertAlmostEqual(info.meters_per_unit, 0.001)
        self.assertIn("mm", info.name)

    def test_unknown_units_use_graphic_units(self):
        info = unit_info(0)
        self.assertFalse(info.known)
        self.assertIsNone(info.meters_per_unit)
        self.assertIn("图形单位", info.name)
        self.assertIn("图形单位", info.size_label(10, 20))

    def test_effective_dpi_requires_known_units(self):
        self.assertIsNone(unit_info(0).effective_dpi(100, 1000))
        self.assertGreater(unit_info(6).effective_dpi(1, 1000), 0)


if __name__ == "__main__":
    unittest.main()
