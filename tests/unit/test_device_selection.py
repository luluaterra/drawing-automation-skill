import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import ezdxf


SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from clean_plan import select_device_entities


class DeviceSelectionTests(unittest.TestCase):
    @staticmethod
    def _add_device_pair(doc, layer, target="摄像机", other="门禁", x=0):
        msp = doc.modelspace()
        target_line = msp.add_line(
            (x, 0), (x + 10, 0), dxfattribs={"layer": layer}
        )
        target_text = msp.add_text(
            target,
            dxfattribs={"layer": layer, "insert": (x + 5, 2), "height": 1},
        )
        other_line = msp.add_line(
            (x + 100, 0), (x + 110, 0), dxfattribs={"layer": layer}
        )
        other_text = msp.add_text(
            other,
            dxfattribs={
                "layer": layer,
                "insert": (x + 105, 2),
                "height": 1,
            },
        )
        return target_line, target_text, other_line, other_text

    @staticmethod
    def _make_cli_input(path, layer="EQUIP"):
        doc = ezdxf.new("R2010")
        for name in {layer, "KEEP_ME", "RESCUE"}:
            doc.layers.add(name)
        msp = doc.modelspace()
        selected = DeviceSelectionTests._add_device_pair(doc, layer)
        kept_line = msp.add_line(
            (200, 0), (210, 0), dxfattribs={"layer": "KEEP_ME"}
        )
        kept_text = msp.add_text(
            "门禁",
            dxfattribs={
                "layer": "KEEP_ME",
                "insert": (205, 2),
                "height": 1,
            },
        )
        block = doc.blocks.new("CAMERA_BLOCK")
        block.add_line((0, 0), (2, 0))
        rescue = msp.add_blockref(
            "CAMERA_BLOCK", (300, 0), dxfattribs={"layer": "RESCUE"}
        )
        doc.saveas(path)
        return selected, kept_line, kept_text, rescue

    def _run_clean(self, source, output, *extra):
        return subprocess.run(
            [
                sys.executable,
                str(SCRIPTS / "clean_plan.py"),
                str(source),
                str(output),
                "--profile",
                "device",
                "--device-text-pattern",
                "摄像机",
                "--no-oda-check",
                *extra,
            ],
            cwd=SCRIPTS.parent,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
        )

    def test_cli_filters_implicit_device_layer_and_preserves_keep_and_block_rescue(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            source = root / "source.dxf"
            output = root / "output.dxf"
            selected, kept_line, kept_text, rescue = self._make_cli_input(source)

            result = self._run_clean(
                source,
                output,
                "--keep",
                "KEEP_ME",
                "--block-pattern",
                "CAMERA_BLOCK",
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            doc = ezdxf.readfile(output)
            entities = list(doc.modelspace())
            handles = {entity.dxf.handle for entity in entities}

            self.assertIn(selected[0].dxf.handle, handles)
            self.assertIn(selected[1].dxf.handle, handles)
            self.assertNotIn(selected[2].dxf.handle, handles)
            self.assertNotIn(selected[3].dxf.handle, handles)
            self.assertIn(kept_line.dxf.handle, handles)
            self.assertIn(kept_text.dxf.handle, handles)
            self.assertIn(rescue.dxf.handle, handles)

    def test_cli_filters_fallback_xref_alias(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            source = root / "source.dxf"
            output = root / "output.dxf"
            selected, _, _, _ = self._make_cli_input(
                source, layer="底图$0$EQUIP"
            )

            result = self._run_clean(source, output)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            doc = ezdxf.readfile(output)
            handles = {entity.dxf.handle for entity in doc.modelspace()}
            self.assertIn(selected[0].dxf.handle, handles)
            self.assertIn(selected[1].dxf.handle, handles)
            self.assertNotIn(selected[2].dxf.handle, handles)
            self.assertNotIn(selected[3].dxf.handle, handles)

    def test_helper_returns_original_entities_without_mutating_and_ors_block_match(self):
        doc = ezdxf.new("R2010")
        for name in ("EQUIP", "OTHER"):
            doc.layers.add(name)
        target_line, target_text, other_line, other_text = self._add_device_pair(
            doc, "EQUIP"
        )
        block = doc.blocks.new("CAMERA_SYMBOL")
        block.add_line((0, 0), (2, 0))
        chosen_insert = doc.modelspace().add_blockref(
            "CAMERA_SYMBOL", (500, 0), dxfattribs={"layer": "EQUIP"}
        )
        other_insert = doc.modelspace().add_blockref(
            "CAMERA_SYMBOL", (600, 0), dxfattribs={"layer": "OTHER"}
        )
        before = [(entity.dxf.handle, entity.dxf.layer) for entity in doc.modelspace()]

        selected = select_device_entities(
            doc,
            {"EQUIP"},
            text_pattern="摄像机",
            block_pattern="CAMERA_SYMBOL",
        )
        selected_handles = {entity.dxf.handle for entity in selected}
        self.assertIn(target_line.dxf.handle, selected_handles)
        self.assertIn(target_text.dxf.handle, selected_handles)
        self.assertIn(chosen_insert.dxf.handle, selected_handles)
        self.assertNotIn(other_line.dxf.handle, selected_handles)
        self.assertNotIn(other_text.dxf.handle, selected_handles)
        self.assertNotIn(other_insert.dxf.handle, selected_handles)
        self.assertIs(next(entity for entity in selected
                           if entity.dxf.handle == target_line.dxf.handle), target_line)
        self.assertEqual(before, [
            (entity.dxf.handle, entity.dxf.layer) for entity in doc.modelspace()
        ])

        all_entities = select_device_entities(doc, {"EQUIP"})
        all_handles = {entity.dxf.handle for entity in all_entities}
        self.assertEqual(
            all_handles,
            {
                entity.dxf.handle
                for entity in doc.modelspace()
                if entity.dxf.layer == "EQUIP"
            },
        )


if __name__ == "__main__":
    unittest.main()
