from __future__ import annotations

from pathlib import Path


HANDLE_SECTIONS = {"TABLES", "BLOCKS", "ENTITIES", "OBJECTS"}


def max_dxf_handle(path: str | Path) -> int:
    """Return the largest record handle outside the HEADER section."""
    section = ""
    pending_section = False
    maximum = 0
    with open(path, "rb") as source:
        while True:
            code_line = source.readline()
            if not code_line:
                break
            value_line = source.readline()
            if not value_line:
                break
            try:
                code = int(code_line.strip())
            except ValueError:
                continue
            value = value_line.strip()
            if code == 0:
                pending_section = value.upper() == b"SECTION"
                if value.upper() == b"ENDSEC":
                    section = ""
                continue
            if pending_section:
                if code == 2:
                    section = value.decode("latin-1", "replace").upper()
                    pending_section = False
                continue
            if code == 5 and section in HANDLE_SECTIONS:
                try:
                    maximum = max(maximum, int(value, 16))
                except ValueError:
                    continue
    return maximum


def allocate_handles(start_exclusive: int, count: int) -> list[str]:
    if start_exclusive < 0:
        raise ValueError("start_exclusive must be non-negative")
    if count < 0:
        raise ValueError("count must be non-negative")
    return [format(start_exclusive + index, "X") for index in range(1, count + 1)]
