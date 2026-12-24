from __future__ import annotations

import re


MTEXT_RE = re.compile(r"\\[A-Za-z][^;\\]*;|[{}]")
MTEXT_PARA = re.compile(r"\\[Pp]")
MTEXT_ESC = re.compile(r"\\\\")
MTEXT_CTRL = re.compile(r"\\[Nn~]")
_PLACEHOLDER = "\x00"


def mtext_plain(value: str, sep: str = "\n") -> str:
    """Convert MTEXT formatting to display text without collapsing paragraphs."""
    text = value or ""
    text = MTEXT_RE.sub("", text)
    text = MTEXT_ESC.sub(_PLACEHOLDER, text)
    text = MTEXT_PARA.sub(sep, text)
    text = MTEXT_CTRL.sub("", text)
    return text.replace(_PLACEHOLDER, "\\")
