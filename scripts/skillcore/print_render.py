from __future__ import annotations

import fnmatch
import math
from collections import Counter
from dataclasses import dataclass
from typing import Iterable

import ezdxf
from ezdxf import bbox


QUALITY_WIDTHS = {
    "preview": 2400,
    "review": 4800,
    "print": 8640,
    "archive": 12000,
}

# These are the entity types the fast snap_frames parser can draw.
FAST_DRAWABLE = {
    "LINE",
    "LWPOLYLINE",
    "POLYLINE",
    "CIRCLE",
    "ARC",
    "ELLIPSE",
    "MLINE",
    "SOLID",
    "SPLINE",
    "HATCH",
    "TEXT",
    "MTEXT",
    "ATTRIB",
    "INSERT",
}

# Non-graphical containers which must not force the full renderer.
FAST_IGNORED = {
    "BLOCK",
    "ENDBLK",
    "SEQEND",
    "VERTEX",
    "VIEWPORT",
}


class RenderError(RuntimeError):
    """Raised when a drawing cannot produce a valid print image."""


@dataclass(frozen=True)
class Extent:
    minx: float
    miny: float
    maxx: float
    maxy: float

    @property
    def width(self) -> float:
        return self.maxx - self.minx

    @property
    def height(self) -> float:
        return self.maxy - self.miny

    def expanded(self, margin: float) -> "Extent":
        value = float(margin)
        return Extent(
            self.minx - value,
            self.miny - value,
            self.maxx + value,
            self.maxy + value,
        )

    def as_dict(self) -> dict:
        return {
            "minx": self.minx,
            "miny": self.miny,
            "maxx": self.maxx,
            "maxy": self.maxy,
            "width": self.width,
            "height": self.height,
        }


@dataclass(frozen=True)
class RendererChoice:
    name: str
    requested: str
    unsupported: dict[str, int]


def parse_extent(text: str) -> Extent:
    parts = [item.strip() for item in text.replace("，", ",").split(",")]
    if len(parts) != 4:
        raise ValueError("范围格式应为 x0,y0,x1,y1")
    try:
        x0, y0, x1, y1 = (float(item) for item in parts)
    except ValueError as exc:
        raise ValueError("范围必须是四个数字: x0,y0,x1,y1") from exc
    extent = Extent(min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))
    validate_extent(extent)
    return extent


def validate_extent(extent: Extent) -> None:
    if not all(math.isfinite(value) for value in (
        extent.minx, extent.miny, extent.maxx, extent.maxy
    )):
        raise RenderError("图形范围包含无效数字")
    if extent.width <= 0 or extent.height <= 0:
        raise RenderError(
            "图形范围宽或高为 0，无法出图；请用 --extent 指定有效范围"
        )


def content_extents(doc, *, fast: bool = False) -> Extent:
    layout = doc.modelspace()
    box = bbox.extents(layout, fast=fast)
    if not box.has_data:
        raise RenderError("模型空间没有可渲染实体")
    extent = Extent(
        float(box.extmin.x),
        float(box.extmin.y),
        float(box.extmax.x),
        float(box.extmax.y),
    )
    validate_extent(extent)
    return extent


def resolve_width_px(quality: str | None, width_px: int | None) -> int:
    if width_px is not None:
        value = int(width_px)
    elif quality in QUALITY_WIDTHS:
        value = QUALITY_WIDTHS[quality]
    else:
        raise RenderError("必须指定 --width-px 或有效的 --quality")
    if value <= 0:
        raise RenderError("输出宽度必须大于 0")
    return value


def compute_output_size(extent: Extent, width_px: int) -> tuple[int, int]:
    validate_extent(extent)
    width = int(width_px)
    if width <= 0:
        raise RenderError("输出宽度必须大于 0")
    height = int(round(width * extent.height / extent.width))
    if height < 1:
        raise RenderError("按当前范围计算出的输出高度小于 1 像素")
    return width, height


def _walk_inserts(doc, entities: Iterable, depth: int, stack: tuple[str, ...]):
    for entity in entities:
        yield entity
        if entity.dxftype() != "INSERT" or depth >= 16:
            continue
        name = str(entity.dxf.get("name", ""))
        if not name or name in stack:
            continue
        try:
            block = doc.blocks.get(name)
        except Exception:
            block = None
        if block is None:
            continue
        yield from _walk_inserts(doc, block, depth + 1, stack + (name,))


def entity_census(doc) -> Counter:
    counts = Counter()
    for entity in _walk_inserts(doc, doc.modelspace(), 0, ()):
        counts[entity.dxftype()] += 1
        if entity.dxftype() == "INSERT":
            for attrib in getattr(entity, "attribs", ()):
                counts[attrib.dxftype()] += 1
    return counts


def fast_unsupported(census: Counter) -> dict[str, int]:
    return {
        name: count
        for name, count in sorted(census.items())
        if name not in FAST_DRAWABLE and name not in FAST_IGNORED and count
    }


def choose_renderer(requested: str, census: Counter) -> RendererChoice:
    unsupported = fast_unsupported(census)
    if requested == "fast":
        name = "fast"
    elif requested == "full":
        name = "full"
    elif requested == "auto":
        name = "full" if unsupported else "fast"
    else:
        raise RenderError("渲染器只能是 auto / fast / full")
    return RendererChoice(name=name, requested=requested, unsupported=unsupported)


def make_filter_func(
    *,
    only_layers: Iterable[str] = (),
    exclude_layers: Iterable[str] = (),
    exclude_blocks: Iterable[str] = (),
    text: bool = True,
    blocks: str = "expand",
):
    only = {str(value).strip() for value in only_layers if str(value).strip()}
    excluded = {
        str(value).strip() for value in exclude_layers if str(value).strip()
    }
    block_patterns = [
        str(value).strip().lower()
        for value in exclude_blocks
        if str(value).strip()
    ]
    if not only and not excluded and not block_patterns and text and blocks != "skip":
        return None

    text_types = {"TEXT", "MTEXT", "ATTRIB", "ATTDEF"}

    def keep(entity) -> bool:
        kind = entity.dxftype()
        layer = str(entity.dxf.get("layer", ""))
        if only and layer not in only:
            return False
        if layer in excluded:
            return False
        if kind in text_types and not text:
            return False
        if kind == "INSERT":
            if blocks == "skip":
                return False
            name = str(entity.dxf.get("name", "")).lower()
            if block_patterns and any(
                fnmatch.fnmatch(name, pattern) for pattern in block_patterns
            ):
                return False
        return True

    return keep


def render_png(
    doc,
    extent: Extent,
    output,
    *,
    width_px: int,
    height_px: int | None = None,
    dpi: float = 600.0,
    background: str = "black",
    mono: bool = False,
    only_layers: Iterable[str] = (),
    exclude_layers: Iterable[str] = (),
    exclude_blocks: Iterable[str] = (),
    text: bool = True,
    blocks: str = "expand",
    frame_rect: tuple[float, float, float, float] | None = None,
):
    """Render a DXF layout region through the full ezdxf drawing frontend."""
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.patches import Rectangle
    from ezdxf.addons.drawing import Frontend, RenderContext
    from ezdxf.addons.drawing.config import ColorPolicy, Configuration
    from ezdxf.addons.drawing.matplotlib import MatplotlibBackend
    from ezdxf.addons.drawing.properties import LayoutProperties
    from skillcore.hatch_sanity import sanitize_doc_hatches

    validate_extent(extent)
    if background not in ("white", "black"):
        raise RenderError("背景只能是 white 或 black")
    if dpi <= 0:
        raise RenderError("渲染 DPI 必须大于 0")
    width = int(width_px)
    height = int(height_px) if height_px is not None else compute_output_size(
        extent, width
    )[1]
    if width <= 0 or height <= 0:
        raise RenderError("输出尺寸必须大于 0")

    bg = "#FFFFFF" if background == "white" else "#000000"
    fg = "#000000" if background == "white" else "#FFFFFF"
    color_policy = (
        ColorPolicy.MONOCHROME_LIGHT_BG
        if mono and background == "white"
        else ColorPolicy.MONOCHROME_DARK_BG
        if mono
        else ColorPolicy.COLOR
    )
    filter_func = make_filter_func(
        only_layers=only_layers,
        exclude_layers=exclude_layers,
        exclude_blocks=exclude_blocks,
        text=text,
        blocks=blocks,
    )

    output_path = str(output)
    figure = None
    try:
        if not getattr(doc, "_hatch_sanity_checked", False):
            records = sanitize_doc_hatches(doc)
            doc._hatch_sanity_checked = True
            for rec in records:
                bbox = rec.get("bbox") or (0, 0, 0, 0)
                print(
                    "  ⚠️ HATCH 自交边界已忽略: 块 %s / 图层 %s / 图案 %s / %d 点 / 自交 %d 处 / "
                    "bbox (%.1f,%.1f)-(%.1f,%.1f)"
                    % (
                        rec.get("block", ""), rec.get("layer", ""),
                        rec.get("pattern", "") or "-", rec.get("point_count", 0),
                        rec.get("self_intersections", 0),
                        bbox[0], bbox[1], bbox[2], bbox[3],
                    )
                )
        with matplotlib.rc_context(
            {
                "path.simplify": False,
                "savefig.bbox": "standard",
                "font.sans-serif": [
                    "Microsoft YaHei",
                    "SimHei",
                    "DejaVu Sans",
                ],
                "axes.unicode_minus": False,
            }
        ):
            figure = plt.figure(figsize=(width / dpi, height / dpi), dpi=dpi)
            axes = figure.add_axes([0, 0, 1, 1])
            figure.patch.set_facecolor(bg)
            axes.set_facecolor(bg)

            layout = doc.modelspace()
            properties = LayoutProperties.from_layout(layout)
            properties.set_colors(bg, fg)
            context = RenderContext(doc)
            backend = MatplotlibBackend(axes, adjust_figure=False)
            frontend = Frontend(
                context,
                backend,
                config=Configuration(color_policy=color_policy),
            )
            frontend.draw_layout(
                layout,
                finalize=True,
                filter_func=filter_func,
                layout_properties=properties,
            )

            axes.set_xlim(extent.minx, extent.maxx)
            axes.set_ylim(extent.miny, extent.maxy)
            axes.set_aspect("auto")
            axes.axis("off")
            if frame_rect is not None:
                x0, y0, x1, y1 = frame_rect
                axes.add_patch(
                    Rectangle(
                        (x0, y0),
                        x1 - x0,
                        y1 - y0,
                        fill=False,
                        edgecolor="#D00000",
                        linewidth=1.0,
                        zorder=10,
                    )
                )
            figure.set_size_inches(width / dpi, height / dpi)
            figure.set_dpi(dpi)
            figure.savefig(
                output_path,
                format="png",
                dpi=dpi,
                facecolor=bg,
                edgecolor=bg,
                bbox_inches=None,
                pad_inches=0,
            )
    finally:
        if figure is not None:
            plt.close(figure)


def estimate_min_text_px(
    doc,
    extent: Extent,
    width_px: int,
) -> float | None:
    """Estimate the smallest visible text height in output pixels.

    This is a DXF-height based estimate, not OCR. It follows nested INSERT
    y-scales and is intentionally reported as an estimate only.
    """
    if extent.width <= 0 or width_px <= 0:
        return None
    px_per_unit = float(width_px) / extent.width
    heights: list[float] = []

    def visit(entities, yscale: float, stack: tuple[str, ...]):
        for entity in entities:
            kind = entity.dxftype()
            if kind in ("TEXT", "ATTRIB", "ATTDEF"):
                value = entity.dxf.get("height", 0.0)
            elif kind == "MTEXT":
                value = entity.dxf.get("char_height", 0.0)
            else:
                value = 0.0
            try:
                value = float(value)
            except (TypeError, ValueError):
                value = 0.0
            if value > 0:
                heights.append(value * yscale * px_per_unit)
            if kind != "INSERT":
                continue
            name = str(entity.dxf.get("name", ""))
            if not name or name in stack:
                continue
            try:
                block = doc.blocks.get(name)
            except Exception:
                block = None
            if block is None:
                continue
            try:
                scale = float(entity.dxf.get("yscale", 1.0) or 1.0)
            except (TypeError, ValueError):
                scale = 1.0
            visit(block, yscale * abs(scale), stack + (name,))

    visit(doc.modelspace(), 1.0, ())
    return min(heights) if heights else None
