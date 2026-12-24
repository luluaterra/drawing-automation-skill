import unittest

from skillcore.text import mtext_plain
from text_rules import classify_text


class TextRuleTests(unittest.TestCase):
    def test_common_ascii_medical_room_codes_are_kept(self):
        for value in ("ICU", "NICU", "CCU", "RICU", "PICU", "MRI", "CT", "DR", "OR"):
            with self.subTest(value=value):
                self.assertEqual(classify_text(value)[0], "KEEP")

    def test_fire_rescue_window_label_is_dropped(self):
        self.assertEqual(classify_text("消防救援窗")[0], "DROP")

    def test_non_space_zone_labels_are_dropped_by_default(self):
        for value in ("强电", "弱电", "物流", "绿化"):
            with self.subTest(value=value):
                self.assertEqual(classify_text(value)[0], "DROP")

    def test_phrases_containing_space_characters_are_not_auto_kept(self):
        for value in ("时间：2024-05-10", "中间", "间距1000"):
            with self.subTest(value=value):
                self.assertEqual(classify_text(value)[0], "DROP")

    def test_keep_extra_can_restore_zone_label(self):
        self.assertEqual(classify_text("强电", keep_extra=("强电",))[0], "KEEP")

    def test_floor_names_and_lt_dt_codes_still_keep(self):
        for value in ("十层平面图", "地下一层平面图", "LT-01", "DT24"):
            with self.subTest(value=value):
                self.assertEqual(classify_text(value)[0], "KEEP")

    def test_dimension_and_equipment_codes_still_drop(self):
        for value in ("M0922", "900mm", "-5.700", "1:20"):
            with self.subTest(value=value):
                self.assertEqual(classify_text(value)[0], "DROP")

    def test_room_name_suffixes_are_kept(self):
        for value in (
            "护士站",
            "排烟机房",
            "消防水池",
            "内天井",
            "门诊住院落客区",
            "(晾晒间)",
            "(库房)",
            "厨房污物暂存",
            "会议室^M^J^M^J^J",
        ):
            with self.subTest(value=value):
                self.assertEqual(classify_text(value)[0], "KEEP")

    def test_mtext_paragraph_break_becomes_newline(self):
        self.assertEqual(
            mtext_plain(r"医\P\P\P疗\P\P\P街"),
            "医\n\n\n疗\n\n\n街",
        )

    def test_mtext_formatting_codes_are_removed(self):
        self.assertEqual(mtext_plain(r"{\fSimSun|b0;测试}"), "测试")


if __name__ == "__main__":
    unittest.main()
