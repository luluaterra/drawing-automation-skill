from __future__ import annotations

import os
from pathlib import Path
from typing import Sequence

from skillcore.validation import ValidationReport, report_ok, validate_dxf


def finalize_dxf(
    temp_path: str | Path,
    final_path: str | Path,
    *,
    baseline_fixes: Sequence[str] = (),
    oda_check: bool = True,
    auto_install_oda: bool = True,
) -> ValidationReport:
    temp = Path(temp_path)
    final = Path(final_path)
    report = validate_dxf(
        temp,
        baseline_fixes=baseline_fixes,
        oda_check=oda_check,
        auto_install_oda=auto_install_oda,
    )
    if report_ok(report):
        final.parent.mkdir(parents=True, exist_ok=True)
        os.replace(temp, final)
    elif temp.exists():
        temp.unlink()
    return report
