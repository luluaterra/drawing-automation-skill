# -*- coding: utf-8 -*-
"""整图打印：按模型空间内容范围输出一张完整 PNG。

这是流程 ⑤，不是按楼层框批量截图（那是 snap_frames.py / 流程 ③）。

默认口径：
  - 自动计算模型空间全部实体范围
  - margin = 0，内容铺满画幅
  - 黑底、彩色、无外框
  - quality = print（8640 px 宽），高度按图纸比例自动计算
  - 完整渲染（DIMENSION / LEADER / POINT / ATTDEF 等不漏）
  - 输出 PNG + 同名 JSON 清单
  - 默认不覆盖已有文件，显式 --overwrite

示例:
  python print_full.py 打印.dxf 打印_黑底彩色/打印.png \
      --quality print --bg black

  python print_full.py 打印.dxf 输出.png --width-px 6000 --dry-run
"""
from __future__ import annotations

import argparse
import io
import os
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from skillcore import print_manifest, print_render, units
from skillcore.input import InputError, prepare_dxf_path
from skillcore.paths import UnsafeOutputError, assert_distinct_paths, atomic_target
from skillcore.render_quality import inspect_png

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")


def _csv_values(text: str) -> list[str]:
    return [item.strip() for item in (text or "").split(",") if item.strip()]


def _print_plan(
    *,
    source: Path,
    kind: str,
    extent,
    unit_info: units.UnitInfo,
    width: int,
    height: int,
    output: Path,
    manifest: Path,
    quality: str,
    render_dpi: float,
    census,
    min_text_px: float | None,
) -> None:
    print(f"源图: {source}")
    print(f"输入: {kind}")
    print(f"范围: {extent.as_dict()}")
    print(f"单位: {unit_info.name}（{unit_info.size_label(extent.width, extent.height)}）")
    print(
        f"输出: {output}  {width}×{height} px  "
        f"quality={quality}  render-dpi={render_dpi:g}"
    )
    print(f"渲染器: full；实体: {sum(census.values())}")
    if min_text_px is not None:
        print(f"最小文字高度估算: {min_text_px:.2f} px")
    print(f"清单: {manifest}")


def main() -> int:
    parser = argparse.ArgumentParser(
        description="整图打印：按模型空间内容范围输出一张完整 PNG（流程 ⑤）"
    )
    parser.add_argument("dxf")
    parser.add_argument("output")
    parser.add_argument(
        "--quality",
        choices=sorted(print_render.QUALITY_WIDTHS),
        default="print",
        help="preview=2400 / review=4800 / print=8640 / archive=12000，默认 print",
    )
    parser.add_argument("--width-px", type=int, default=None, help="直接指定宽度，覆盖 quality")
    parser.add_argument("--bg", choices=["white", "black"], default="black")
    parser.add_argument("--mono", action="store_true", help="单色出图；默认保留原色")
    parser.add_argument("--extent", default="", help="手工范围 x0,y0,x1,y1")
    parser.add_argument("--margin", type=float, default=0.0, help="按图形单位外扩，默认 0")
    parser.add_argument("--render-dpi", type=float, default=600.0, help="完整渲染 DPI，默认 600")
    parser.add_argument("--layers", default="", help="只画这些图层，逗号分隔")
    parser.add_argument("--exclude-layers", default="", help="排除这些图层，逗号分隔")
    parser.add_argument("--exclude-blocks", default="", help="排除块名，支持 * 通配")
    parser.add_argument("--text", choices=["on", "off"], default="on")
    parser.add_argument("--blocks", choices=["expand", "skip"], default="expand")
    parser.add_argument("--manifest", default="", help="JSON 清单路径；默认与 PNG 同名")
    parser.add_argument("--qa", choices=["off", "warn", "strict"], default="warn")
    parser.add_argument("--max-pixels", type=float, default=3.0e8, help="输出总像素上限")
    parser.add_argument("--overwrite", action="store_true", help="允许覆盖已有 PNG/清单")
    parser.add_argument("--dry-run", action="store_true", help="只计算范围、尺寸和清单，不写文件")
    args = parser.parse_args()

    source_input = Path(args.dxf).expanduser()
    output = Path(args.output).expanduser().resolve(strict=False)
    if output.suffix.lower() != ".png":
        print("[X] 输出文件必须使用 .png 后缀")
        return 2
    manifest_path = (
        Path(args.manifest).expanduser().resolve(strict=False)
        if args.manifest
        else output.with_suffix(".json")
    )
    try:
        assert_distinct_paths([source_input], output)
        assert_distinct_paths([source_input, output], manifest_path)
    except UnsafeOutputError as exc:
        print(f"[X] {exc}")
        return 2

    if not args.dry_run:
        if output.exists() and not args.overwrite:
            print(f"[X] 输出已存在，未覆盖: {output}；需要覆盖时加 --overwrite")
            return 2
        if manifest_path.exists() and not args.overwrite:
            print(f"[X] 清单已存在，未覆盖: {manifest_path}；需要覆盖时加 --overwrite")
            return 2

    try:
        prepared = prepare_dxf_path(source_input)
    except (InputError, OSError) as exc:
        print(f"[X] 输入准备失败: {exc}")
        return 2

    try:
        import ezdxf

        doc = ezdxf.readfile(prepared.path)
    except Exception as exc:
        print(f"[X] DXF 读取失败: {exc}")
        return 2

    try:
        if args.extent:
            extent = print_render.parse_extent(args.extent)
        else:
            extent = print_render.content_extents(doc)
        if args.margin:
            extent = extent.expanded(args.margin)
        print_render.validate_extent(extent)
        width = print_render.resolve_width_px(args.quality, args.width_px)
        width, height = print_render.compute_output_size(extent, width)
    except (ValueError, print_render.RenderError) as exc:
        print(f"[X] {exc}")
        return 2

    if width * height > args.max_pixels:
        print(
            f"[X] 输出 {width}×{height} px 超过 --max-pixels "
            f"{args.max_pixels:g}；请降低宽度或放宽上限"
        )
        return 2

    unit_info = units.unit_info_from_header(doc)
    census = print_render.entity_census(doc)
    min_text_px = print_render.estimate_min_text_px(doc, extent, width)
    quality = "custom" if args.width_px is not None else args.quality

    _print_plan(
        source=source_input.resolve(strict=False),
        kind=prepared.kind,
        extent=extent,
        unit_info=unit_info,
        width=width,
        height=height,
        output=output,
        manifest=manifest_path,
        quality=quality,
        render_dpi=args.render_dpi,
        census=census,
        min_text_px=min_text_px,
    )
    if args.dry_run:
        print("[dry-run] 未写文件")
        return 0

    qa = None
    try:
        with atomic_target(output) as temp_png:
            print_render.render_png(
                doc,
                extent,
                temp_png,
                width_px=width,
                height_px=height,
                dpi=args.render_dpi,
                background=args.bg,
                mono=args.mono,
                only_layers=_csv_values(args.layers),
                exclude_layers=_csv_values(args.exclude_layers),
                exclude_blocks=_csv_values(args.exclude_blocks),
                text=args.text == "on",
                blocks=args.blocks,
            )
            if args.qa != "off":
                qa = inspect_png(
                    temp_png,
                    background=args.bg,
                    expected_size=(width, height),
                    dense_threshold=0,
                )
                if min_text_px is not None and min_text_px < 8.0:
                    qa.setdefault("warnings", []).append(
                        f"最小文字高度估算 {min_text_px:.2f} px，低于 8 px"
                    )
                    if qa.get("status") == "pass":
                        qa["status"] = "warn"
                if qa.get("errors"):
                    print("[X] 出图 QA 失败:")
                    for item in qa["errors"]:
                        print(f"  - {item}")
                    return 1
                if args.qa == "strict" and qa.get("warnings"):
                    print("[X] 出图 QA 严格模式未通过:")
                    for item in qa["warnings"]:
                        print(f"  - {item}")
                    return 1
    except Exception as exc:
        print(f"[X] 渲染失败: {exc}")
        return 1

    output_info = print_manifest.file_info(output)
    original_info = print_manifest.file_info(source_input)
    prepared_info = print_manifest.file_info(prepared.path)
    manifest = {
        "tool": "print_full.py",
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "workflow": "5-full-print",
        "source": {
            **original_info,
            "kind": prepared.kind,
            "note": prepared.note,
            "prepared_sha256": prepared_info.get("sha256"),
        },
        "extent": extent.as_dict(),
        "units": unit_info.as_dict(),
        "output": {
            **output_info,
            "width": width,
            "height": height,
            "quality": quality,
            "background": args.bg,
            "mono": bool(args.mono),
            "render_dpi": args.render_dpi,
            "renderer": "full",
            "png_dpi": args.render_dpi,
        },
        "entities": {
            "total": sum(census.values()),
            "by_type": dict(sorted(census.items())),
            "unsupported_by_fast": print_render.fast_unsupported(census),
        },
        "text": {"min_text_px_estimate": min_text_px},
        "qa": qa,
    }
    if unit_info.known:
        manifest["extent"]["width_m"] = extent.width * unit_info.meters_per_unit
        manifest["extent"]["height_m"] = extent.height * unit_info.meters_per_unit
        manifest["output"]["effective_dpi"] = unit_info.effective_dpi(
            extent.width, width
        )
    else:
        manifest["extent"]["width_m"] = None
        manifest["extent"]["height_m"] = None
        manifest["output"]["effective_dpi"] = None

    print_manifest.write_json(manifest_path, manifest)
    if qa:
        print(f"QA: {qa.get('status')}；警告 {len(qa.get('warnings', []))} 条")
    print(f"完成: {output}  {width}×{height} px")
    print(f"清单: {manifest_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
