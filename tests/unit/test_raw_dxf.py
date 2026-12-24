import hashlib
import tempfile
import unittest
from pathlib import Path

import ezdxf
from ezdxf.sections.acdsdata import DEFAULT_SETUP

from skillcore.raw_dxf import RawDxfError, preserve_target_records, verify_target_records


def _add_unknown_tag(path: Path) -> None:
    raw = path.read_bytes()
    marker = b"  0\r\nLINE\r\n" if b"  0\r\nLINE\r\n" in raw else b"  0\nLINE\n"
    pos = raw.find(marker)
    if pos < 0:
        raise AssertionError("fixture LINE not found")
    # Group 999 is an application comment.  It is deliberately unknown to
    # ezdxf and must survive the round trip byte-for-byte.
    raw = raw[: pos + len(marker)] + b"999\nBASELINE-UNKNOWN\n" + raw[pos + len(marker) :]
    path.write_bytes(raw)


def _entity_raw(path: Path) -> dict[str, bytes]:
    raw = path.read_bytes()
    pairs = []
    lines = raw.splitlines(keepends=True)
    for index in range(0, len(lines), 2):
        if index + 1 >= len(lines):
            break
        try:
            code = int(lines[index].strip())
        except ValueError:
            continue
        pairs.append((code, lines[index + 1].rstrip(b"\r\n"), index))
    output = {}
    section = ""
    current = None
    begin = None
    for index, (code, value, _) in enumerate(pairs):
        if code == 0 and value == b"SECTION":
            section = pairs[index + 1][1].decode("ascii")
        if section == "ENTITIES" and code == 0:
            if current is not None and begin is not None:
                output[current] = b"".join(
                    lines[pairs[begin][2] : pairs[index][2]]
                )
            if value in {b"ENDSEC", b"EOF"}:
                break
            current = None
            begin = index
            for code2, value2, _ in pairs[index : index + 8]:
                if code2 == 5:
                    current = value2.decode("ascii").upper()
                    break
    return output


class RawDxfTests(unittest.TestCase):
    def test_acdsdata_section_metadata_is_byte_preserved(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            source = root / "source.dxf"
            doc = ezdxf.new("R2018")
            doc.modelspace().add_line((0, 0), (1, 1))
            doc.saveas(source)
            raw = source.read_bytes()
            eof = b"  0\r\nEOF\r\n" if raw.endswith(b"  0\r\nEOF\r\n") else b"  0\nEOF\n"
            self.assertTrue(raw.endswith(eof))
            section = (DEFAULT_SETUP.strip() + "\n0\nENDSEC\n").encode("ascii")
            source.write_bytes(raw[:-len(eof)] + section + eof)
            serialized = root / "serialized.dxf"
            serialized.write_bytes(source.read_bytes())

            preserve_target_records(source, serialized)

            self.assertIn(section, serialized.read_bytes())
            verify_target_records(source, serialized)

    def test_noop_and_unknown_entity_tag_are_byte_preserved(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            source = root / "source.dxf"
            doc = ezdxf.new("R2010")
            doc.layers.add("BASE", color=3)
            doc.modelspace().add_line((0, 0), (1, 1), dxfattribs={"layer": "BASE"})
            doc.saveas(source)
            _add_unknown_tag(source)
            serialized = root / "serialized.dxf"
            serialized.write_bytes(source.read_bytes())
            report = preserve_target_records(source, serialized)
            self.assertTrue(report["entities_match"])
            verified = verify_target_records(source, serialized)
            self.assertTrue(verified["entities_match"])
            self.assertEqual(report["original_entities_sha256"], report["preserved_entities_sha256"])

    def test_insert_attrib_and_new_block_layer_are_merged(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            source = root / "source.dxf"
            doc = ezdxf.new("R2010")
            doc.layers.add("BASE", color=3)
            block = doc.blocks.new("TAGBLOCK")
            block.add_attdef("ID", (0, 0), dxfattribs={"height": 1.0, "tag": "ID"})
            insert = doc.modelspace().add_blockref("TAGBLOCK", (10, 10), dxfattribs={"layer": "BASE"})
            insert.add_auto_attribs({"ID": "ORIGINAL"})
            doc.saveas(source)
            baseline = _entity_raw(source)

            merged = ezdxf.readfile(source)
            merged.layers.add("NEW_LAYER", color=5)
            merged.modelspace().add_line((2, 2), (3, 3), dxfattribs={"layer": "NEW_LAYER"})
            new_block = merged.blocks.new("NEW_BLOCK")
            new_block.add_circle((0, 0), 2)
            merged.modelspace().add_blockref("NEW_BLOCK", (20, 20))
            serialized = root / "serialized.dxf"
            merged.saveas(serialized)

            report = preserve_target_records(source, serialized)
            self.assertEqual(report["original_entities"], 3)  # INSERT + ATTRIB + SEQEND
            self.assertEqual(report["preserved_entities"], 3)
            self.assertGreaterEqual(report["new_entities"], 2)
            verify_target_records(source, serialized)
            after = _entity_raw(serialized)
            for handle, raw in baseline.items():
                self.assertEqual(raw, after[handle])
            result = ezdxf.readfile(serialized)
            self.assertTrue(result.layers.get("NEW_LAYER"))
            self.assertIn("NEW_BLOCK", result.blocks)

    def test_changed_original_entity_is_restored_and_reported(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            source = root / "source.dxf"
            doc = ezdxf.new("R2010")
            doc.modelspace().add_line((0, 0), (1, 1))
            doc.saveas(source)
            serialized = root / "serialized.dxf"
            changed = ezdxf.readfile(source)
            entity = next(iter(changed.modelspace()))
            entity.dxf.end = (99, 99)
            changed.saveas(serialized)
            report = preserve_target_records(source, serialized)
            self.assertTrue(report["modified_entities"])
            verify_target_records(source, serialized)

    def test_reused_entity_handle_with_different_kind_fails(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            source = root / "source.dxf"
            doc = ezdxf.new("R2010")
            doc.modelspace().add_line((0, 0), (1, 1))
            doc.saveas(source)
            serialized = root / "serialized.dxf"
            raw = source.read_bytes().replace(b"LINE\r\n", b"CIRCLE\r\n", 1)
            serialized.write_bytes(raw)
            with self.assertRaises(RawDxfError):
                preserve_target_records(source, serialized)

    def test_missing_original_entity_fails(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            source = root / "source.dxf"
            doc = ezdxf.new("R2010")
            doc.modelspace().add_line((0, 0), (1, 1))
            doc.saveas(source)
            serialized = root / "serialized.dxf"
            changed = ezdxf.new("R2010")
            changed.saveas(serialized)
            with self.assertRaises(RawDxfError):
                preserve_target_records(source, serialized)


if __name__ == "__main__":
    unittest.main()
