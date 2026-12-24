from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


_INSUNITS = {
    0: ("图形单位", None),
    1: ("英寸 (in)", 0.0254),
    2: ("英尺 (ft)", 0.3048),
    3: ("英里 (mi)", 1609.344),
    4: ("毫米 (mm)", 0.001),
    5: ("厘米 (cm)", 0.01),
    6: ("米 (m)", 1.0),
    7: ("千米 (km)", 1000.0),
    8: ("微英寸 (uin)", 2.54e-8),
    9: ("密耳 (mil)", 2.54e-5),
    10: ("码 (yd)", 0.9144),
    11: ("埃 (angstrom)", 1e-10),
    12: ("纳米 (nm)", 1e-9),
    13: ("微米 (um)", 1e-6),
    14: ("分米 (dm)", 0.1),
    15: ("十米 (dam)", 10.0),
    16: ("百米 (hm)", 100.0),
    17: ("十亿米 (gm)", 1e9),
    18: ("天文单位 (AU)", 149597870700.0),
    19: ("光年 (ly)", 9.4607304725808e15),
    20: ("秒差距 (pc)", 3.0856775814913673e16),
    21: ("美制测量英尺", 1200.0 / 3937.0),
    22: ("美制测量英寸", 100.0 / 3937.0),
    23: ("美制测量码", 3600.0 / 3937.0),
    24: ("美制测量英里", 6336000.0 / 3937.0),
}


@dataclass(frozen=True)
class UnitInfo:
    code: int | None
    name: str
    meters_per_unit: float | None

    @property
    def known(self) -> bool:
        return self.meters_per_unit is not None

    def to_meters(self, value: float) -> float | None:
        if self.meters_per_unit is None:
            return None
        return float(value) * self.meters_per_unit

    def size_label(self, width: float, height: float) -> str:
        if self.meters_per_unit is None:
            return f"{width:.3f} × {height:.3f} 图形单位"
        return (
            f"{width * self.meters_per_unit:.3f} × "
            f"{height * self.meters_per_unit:.3f} m"
        )

    def effective_dpi(self, width_units: float, width_px: int) -> float | None:
        if self.meters_per_unit is None or width_units <= 0 or width_px <= 0:
            return None
        width_m = width_units * self.meters_per_unit
        return width_px / (width_m / 0.0254)

    def as_dict(self) -> dict:
        return {
            "code": self.code,
            "name": self.name,
            "known": self.known,
            "meters_per_unit": self.meters_per_unit,
        }


def unit_info(code: int | None) -> UnitInfo:
    try:
        value = int(code) if code is not None else 0
    except (TypeError, ValueError):
        value = 0
    name, scale = _INSUNITS.get(value, (f"未知单位代码 {value}", None))
    return UnitInfo(code=value, name=name, meters_per_unit=scale)


def unit_info_from_header(doc) -> UnitInfo:
    try:
        code = doc.header.get("$INSUNITS", 0)
    except Exception:
        code = 0
    return unit_info(code)


def read_insunits(path: str | Path) -> UnitInfo:
    """Read $INSUNITS from an ASCII DXF without loading the whole document.

    The caller must pass a readable ASCII DXF. DWG inputs should be prepared
    through skillcore.input first.
    """
    source = Path(path)
    try:
        with open(source, "rb") as stream:
            lines = (
                raw.decode("utf-8", "replace").strip()
                for raw in stream
            )
            state = 0
            for text in lines:
                if state == 0:
                    if text == "9":
                        state = 1
                elif state == 1:
                    state = 2 if text == "$INSUNITS" else 0
                elif state == 2:
                    state = 3 if text == "70" else 0
                else:
                    if text.isdigit():
                        return unit_info(int(text))
                    state = 0
    except OSError:
        pass
    return unit_info(0)
