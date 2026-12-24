from __future__ import annotations

from pathlib import Path
from typing import Literal


def dense_tiles(
    path: str | Path,
    *,
    background: Literal["white", "black"],
    tile: int = 64,
    threshold: float = 0.85,
    max_hits: int = 5,
) -> tuple[int, list[tuple[int, int, float]]] | None:
    try:
        import numpy as np
        from PIL import Image
    except Exception:
        return None
    try:
        array = np.asarray(Image.open(path).convert("L"))
    except Exception:
        return None
    ink = (array < 128) if background == "white" else (array >= 128)
    ink = ink.astype(np.float32)
    rows = ink.shape[0] // tile
    cols = ink.shape[1] // tile
    if rows <= 0 or cols <= 0:
        return None
    blocks = ink[: rows * tile, : cols * tile].reshape(
        rows, tile, cols, tile
    ).mean(axis=(1, 3))
    hits = np.argwhere(blocks >= threshold)
    if not len(hits):
        return (0, [])
    order = np.argsort(-blocks[hits[:, 0], hits[:, 1]])
    spots = [
        (
            int(hits[index][1]),
            int(hits[index][0]),
            float(blocks[hits[index][0], hits[index][1]]),
        )
        for index in order[:max_hits]
    ]
    return len(hits), spots


def inspect_png(
    path: str | Path,
    *,
    background: Literal["white", "black"],
    expected_size: tuple[int, int] | None = None,
    dense_threshold: float = 0.85,
    min_ink_ratio: float = 0.0002,
    max_sample: int = 2048,
) -> dict:
    """Return lightweight QA facts for a rendered PNG.

    The ink/color statistics are calculated on a downsampled copy to keep a
    12000 px archive image from consuming several hundred MB just for QA.
    Dense-tile detection still runs on the full image through dense_tiles().
    """
    try:
        import numpy as np
        from PIL import Image
    except Exception as exc:
        return {
            "status": "warn",
            "errors": [],
            "warnings": [f"无法加载图片检查库: {exc}"],
            "background": background,
        }

    source = Path(path)
    errors: list[str] = []
    warnings: list[str] = []
    try:
        with Image.open(source) as image:
            width, height = image.size
            rgb = image.convert("RGB")
            sample = rgb.copy()
            sample.thumbnail((max_sample, max_sample))
            array = np.asarray(sample)
    except Exception as exc:
        return {
            "status": "fail",
            "errors": [f"无法读取 PNG: {exc}"],
            "warnings": [],
            "background": background,
        }

    if expected_size is not None and (width, height) != tuple(expected_size):
        errors.append(
            f"输出像素不符: 实际 {width}×{height}，预期 "
            f"{expected_size[0]}×{expected_size[1]}"
        )

    high = array.max(axis=2)
    low = array.min(axis=2)
    if background == "black":
        non_background = high > 8
    else:
        non_background = low < 247
    total = int(array.shape[0] * array.shape[1])
    ink_pixels = int(non_background.sum())
    ink_ratio = (ink_pixels / total) if total else 0.0
    colored_pixels = int(((high - low) > 8).sum())
    try:
        unique_colors = int(
            len(np.unique(array.reshape(-1, 3), axis=0))
        )
    except Exception:
        unique_colors = None

    if not ink_pixels:
        errors.append("图像完全空白，没有任何可见内容")
    elif ink_ratio < min_ink_ratio:
        warnings.append(
            f"可见内容占比很低: {ink_ratio * 100:.4f}%"
        )

    dense_hits = 0
    dense_spots: list[tuple[int, int, float]] = []
    if dense_threshold > 0:
        dense = dense_tiles(
            source,
            background=background,
            threshold=dense_threshold,
        )
        if dense is not None:
            dense_hits, dense_spots = dense
            if dense_hits:
                warnings.append(
                    f"{dense_hits} 个 64px 区块墨量≥"
                    f"{dense_threshold * 100:.0f}%"
                )

    status = "fail" if errors else ("warn" if warnings else "pass")
    return {
        "status": status,
        "errors": errors,
        "warnings": warnings,
        "background": background,
        "width": width,
        "height": height,
        "sample_width": int(array.shape[1]),
        "sample_height": int(array.shape[0]),
        "ink_pixels": ink_pixels,
        "ink_ratio": ink_ratio,
        "colored_pixels": colored_pixels,
        "unique_colors": unique_colors,
        "dense_hits": dense_hits,
        "dense_spots": dense_spots,
    }
