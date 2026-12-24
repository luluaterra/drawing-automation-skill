import sys
import io
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import ezdxf

import clean_plan as cp
import render_compare as rc
import text_rules as tr


class PureRuleAdditionTests(unittest.TestCase):
    def test_measured_building_layers_are_kept(self):
        # 2026-12-23 某医院某楼实测：这些层是建筑，原白名单漏掉
        for layer in ("砼墙", "DOOR_FIRE", "建筑-墙体", "双面无机预涂板", "A-金属百叶"):
            with self.subTest(layer=layer):
                self.assertTrue(cp.first_rule(cp.base_layer(layer), cp.PURE_KEEP_RULES))

    def test_door_fire_text_is_not_kept_by_door_fire_rule(self):
        self.assertEqual(cp.first_rule("DOOR_FIRE_TEXT", cp.PURE_KEEP_RULES), "")

    def test_curtain_layers_are_dropped(self):
        for layer in ("窗帘", "P-004窗帘"):
            with self.subTest(layer=layer):
                self.assertTrue(cp.first_rule(cp.base_layer(layer), cp.PURE_DROP_RULES))
                self.assertFalse(cp.is_arch_block_layer(layer))


class BlockRescueScoreTests(unittest.TestCase):
    def test_small_symbol_block_kept_with_two_arch_entities(self):
        # dd1111111 飘窗块：A-WALL 1 + WINDOW 1 + P-008造型 4
        self.assertTrue(cp.block_rescue_ok(2, 6))

    def test_small_symbol_block_needs_two_arch_entities(self):
        self.assertFalse(cp.block_rescue_ok(1, 6))

    def test_big_block_needs_45_percent_arch(self):
        self.assertTrue(cp.block_rescue_ok(45, 100))
        self.assertTrue(cp.block_rescue_ok(1221, 2473))   # gdgdgdfgdgd 人防平面 49.4%
        self.assertFalse(cp.block_rescue_ok(44, 100))
        self.assertFalse(cp.block_rescue_ok(32, 103))     # k 节点详图 31% 不救

    def test_arch_layer_classification(self):
        for layer in ("A-WALL", "WALL", "WINDOW", "DOOR_FIRE", "COLUM", "COLU", "砼墙",
                      "双面无机预涂板", "建筑-墙体", "A-金属百叶", "Mullion_window",
                      "排水沟", "PUB_HATCH"):
            with self.subTest(layer=layer):
                self.assertTrue(cp.is_arch_block_layer(layer))
        for layer in ("P-008造型", "P-002家具", "P-003洁具", "0", "PUB_TEXT", "P-007门窗号",
                      "P-004窗帘", "DOOR_FIRE_TEXT", "A-STRS", "T-轨道"):
            with self.subTest(layer=layer):
                self.assertFalse(cp.is_arch_block_layer(layer))

    def test_arch_block_score_counts_direct_entities(self):
        doc = ezdxf.new()
        blk = doc.blocks.new(name="TESTBLK")
        blk.add_line((0, 0), (10, 0), dxfattribs={"layer": "WALL"})
        blk.add_line((0, 0), (0, 10), dxfattribs={"layer": "WINDOW"})
        blk.add_line((0, 0), (5, 5), dxfattribs={"layer": "P-002家具"})
        blk.add_text("X", dxfattribs={"layer": "PUB_TEXT"})
        arch, total, arch_layers = cp.arch_block_score(blk)
        self.assertEqual((arch, total), (2, 4))
        self.assertEqual(arch_layers, {"WALL", "WINDOW"})


class RenderCompareTests(unittest.TestCase):
    def test_line_and_lwpolyline_segments(self):
        doc = ezdxf.new()
        msp = doc.modelspace()
        msp.add_line((0, 0), (3, 4))
        msp.add_lwpolyline([(0, 0), (1, 0), (1, 1)], close=True)
        segs = rc._collect_layout(msp)
        self.assertEqual(len(segs), 2)
        self.assertEqual(segs[0], [(0.0, 0.0), (3.0, 4.0)])
        self.assertEqual(len(segs[1]), 4)  # closed adds first point back


class FloorTitleRescueTests(unittest.TestCase):
    def test_floor_plan_titles_with_scale_are_kept(self):
        for value in (
            "七层给排水平面图 1:100",
            "十三、十四层给排水平面图 1:100",
            "机房层给排水、消防平面图 1:100",
            "屋面太阳能布置平面图 1:100",
        ):
            with self.subTest(value=value):
                action, why = tr.classify_text(value)
                self.assertEqual(action, "KEEP")
                self.assertTrue(why.startswith("楼层"))
        self.assertEqual(tr.classify_text("1:100")[0], "DROP")

    def test_dropped_layer_floor_titles_are_moved_to_label_layer(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            src = Path(temp_dir) / "src.dxf"
            out = Path(temp_dir) / "out.dxf"
            doc = ezdxf.new()
            doc.layers.add("RJ")
            msp = doc.modelspace()
            msp.add_text("负二层", dxfattribs={"layer": "0", "height": 9000})
            msp.add_text("七层给排水平面图 1:100",
                         dxfattribs={"layer": "RJ", "height": 700})
            msp.add_text("900mm", dxfattribs={"layer": "RJ"})
            doc.saveas(src)
            argv = [
                "clean_plan.py", str(src), str(out), "--profile", "pure",
                "--drop", "0", "--no-oda-check",
            ]
            with patch.object(sys, "argv", argv), redirect_stdout(io.StringIO()):
                code = cp.main()
            self.assertEqual(code, 0)
            result = ezdxf.readfile(out)
            texts = {
                (e.dxf.text, e.dxf.layer)
                for e in result.modelspace() if e.dxftype() == "TEXT"
            }
            self.assertIn(("负二层", "000_楼层标签"), texts)
            self.assertIn(("七层给排水平面图 1:100", "000_楼层标签"), texts)
            self.assertNotIn("900mm", {t for t, _ in texts})


if __name__ == "__main__":
    unittest.main()
