from __future__ import annotations

import re
from pathlib import Path

import ezdxf


def make_line_drawing(path: str | Path) -> Path:
    target = Path(path)
    doc = ezdxf.new("R2010")
    doc.layers.add("BASE", color=7)
    doc.modelspace().add_line((0, 0), (1, 1), dxfattribs={"layer": "BASE"})
    doc.saveas(target)
    return target


def make_source_line(path: str | Path) -> Path:
    target = Path(path)
    doc = ezdxf.new("R2010")
    doc.layers.add("SRC", color=3)
    doc.modelspace().add_line((10, 10), (20, 10), dxfattribs={"layer": "SRC"})
    doc.saveas(target)
    return target


def make_text_with_fixed_style(path: str | Path, style_name: str = "FIXED") -> Path:
    target = Path(path)
    doc = ezdxf.new("R2010")
    style = doc.styles.get("Standard")
    style.dxf.name = style_name
    style.dxf.height = 3.0
    doc.layers.add("SRC", color=3)
    doc.modelspace().add_text(
        "TEST",
        dxfattribs={"layer": "SRC", "style": style_name, "height": 3.0},
    )
    doc.saveas(target)
    return target


def make_block_text_drawing(path: str | Path) -> Path:
    target = Path(path)
    doc = ezdxf.new("R2010")
    doc.layers.add("EVTR", color=7)
    block = doc.blocks.new("ELEVATOR")
    block.add_text("DT01", dxfattribs={"height": 2.5})
    doc.modelspace().add_blockref("ELEVATOR", (0, 0), dxfattribs={"layer": "EVTR"})
    doc.saveas(target)
    return target


def make_dimension_source(path: str | Path) -> Path:
    target = Path(path)
    doc = ezdxf.new("R2010", setup=True)
    doc.layers.add("DEV", color=3)
    dim = doc.modelspace().add_linear_dim(
        base=(0, 10),
        p1=(0, 0),
        p2=(10, 0),
        dxfattribs={"layer": "DEV"},
    )
    dim.render()
    doc.saveas(target)
    return target


def make_frame_drawing(path: str | Path) -> Path:
    target = Path(path)
    doc = ezdxf.new("R2010")
    doc.layers.add("000_WK", color=7)
    doc.layers.add("DRAW", color=7)
    modelspace = doc.modelspace()
    modelspace.add_lwpolyline(
        [(0, 0), (200, 0), (200, 200), (0, 200)],
        close=True,
        dxfattribs={"layer": "000_WK"},
    )
    modelspace.add_line((20, 100), (180, 100), dxfattribs={"layer": "DRAW"})
    doc.saveas(target)
    return target


def set_raw_handseed(path: str | Path, value: str) -> None:
    target = Path(path)
    raw = target.read_bytes()
    patched = re.sub(
        rb"(\$HANDSEED\r?\n\s*5\r?\n)([0-9A-Fa-f]+)",
        lambda match: match.group(1) + value.encode("ascii"),
        raw,
        count=1,
    )
    target.write_bytes(patched)


def make_duplicate_handle_dxf(path: str | Path) -> Path:
    target = Path(path)
    target.write_text(
        """  0
SECTION
  2
HEADER
  9
$HANDSEED
  5
30
  0
ENDSEC
  0
SECTION
  2
ENTITIES
  0
LINE
  5
20
  8
0
 10
0
 20
0
 11
1
 21
0
  0
LINE
  5
20
  8
0
 10
0
 20
1
 11
1
 21
1
  0
ENDSEC
  0
EOF
""",
        encoding="ascii",
        newline="",
    )
    return target
