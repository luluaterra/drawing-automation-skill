# -*- coding: utf-8 -*-
"""源图 vs 产物 同窗格并排渲染（纯建筑等「视觉复核」专用）。

2026-12-23 某医院某楼实测教训：只跑 audit/计数，3~5F 柱网、5F 北侧外立面、6F 八角百叶、
B3 人防平面整块缺失都看不出来。交付前必须用本脚本把源图（红）和产物（黑）放在同一坐标系
并排渲染，人/模型真的去看 PNG：缺墙、缺柱、缺窗、缺幕墙百叶、缺整块平面都能一眼看出。

用法（argv 驱动，不写死项目路径）：
  python scripts/render_compare.py 源.dwg 产物.dxf 对比.png \
      [--window x0,y0,x1,y1] [--width 22] [--dpi 110] [--max-depth 8]

说明：
- 源图/产物都可直接给 DWG / DXF（走 skillcore.input.prepare_dxf_path）；
- INSERT 递归展开（virtual_entities，默认 8 层）→ 块内容也画出来，不会「块没炸就以为缺」；
- 支持 LINE / LWPOLYLINE / POLYLINE / ARC / CIRCLE / ELLIPSE / SPLINE / HATCH(边界线)；
- 不给 --window 时用产物模型空间实际范围（ezdxf bbox）；源图与产物共用同一窗格；
- 输出只写 PNG，不改任何输入图。
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np


def _entity_segments(e):
    """把一个 ezdxf 实体拆成折线点列列表 [(x,y),...]（世界坐标）。"""
    t = e.dxftype()
    try:
        if t == "LINE":
            s, en = e.dxf.start, e.dxf.end
            return [[(s.x, s.y), (en.x, en.y)]]
        if t == "LWPOLYLINE":
            pts = [(p[0], p[1]) for p in e.get_points("xy")]
            if e.closed and pts:
                pts.append(pts[0])
            return [pts] if len(pts) > 1 else []
        if t == "POLYLINE":
            pts = [(v.dxf.location.x, v.dxf.location.y) for v in e.vertices]
            if e.is_closed and pts:
                pts.append(pts[0])
            return [pts] if len(pts) > 1 else []
        if t == "ARC":
            c = e.dxf.center
            a0, a1 = e.dxf.start_angle, e.dxf.end_angle
            if a1 <= a0:
                a1 += 360
            ang = np.deg2rad(np.linspace(a0, a1, 10))
            r = e.dxf.radius
            return [list(zip(c.x + r * np.cos(ang), c.y + r * np.sin(ang)))]
        if t == "CIRCLE":
            c = e.dxf.center
            ang = np.deg2rad(np.linspace(0, 360, 20))
            r = e.dxf.radius
            return [list(zip(c.x + r * np.cos(ang), c.y + r * np.sin(ang)))]
        if t in ("ELLIPSE", "SPLINE"):
            try:
                pts = [(p.x, p.y) for p in e.flattening(0.01)]
            except Exception:
                return []
            return [pts] if len(pts) > 1 else []
        if t == "HATCH":
            res = []
            for path in getattr(e, "paths", []):
                if hasattr(path, "vertices"):
                    pts = [(v[0], v[1]) for v in path.vertices]
                    if pts:
                        res.append(pts)
                else:
                    for edge in getattr(path, "edges", []):
                        try:
                            if edge.EDGE_TYPE == "LineEdge":
                                res.append([(edge.start[0], edge.start[1]),
                                            (edge.end[0], edge.end[1])])
                        except Exception:
                            pass
            return res
    except Exception:
        return []
    return []


def _collect_layout(msp, max_depth=8):
    segs = []

    def visit(e, depth):
        if e.dxftype() == "INSERT":
            if depth > max_depth:
                return
            try:
                children = e.virtual_entities()
            except Exception:
                return
            for ch in children:
                visit(ch, depth + 1)
            return
        segs.extend(_entity_segments(e))

    for ent in msp:
        visit(ent, 0)
    return segs


def _window_from_result(doc):
    try:
        from ezdxf import bbox as ezbbox
        b = ezbbox.extents(doc.modelspace())
        if b.has_data:
            x0, y0, x1, y1 = b.extmin.x, b.extmin.y, b.extmax.x, b.extmax.y
            if all(np.isfinite(v) for v in (x0, y0, x1, y1)) and x1 > x0 and y1 > y0:
                pad = max(x1 - x0, y1 - y0) * 0.02
                return (x0 - pad, y0 - pad, x1 + pad, y1 + pad)
    except Exception:
        pass
    return None


def main(argv=None):
    ap = argparse.ArgumentParser(description="源图 vs 产物 同窗格并排渲染（视觉复核）")
    ap.add_argument("source", help="源图（DWG / DXF）")
    ap.add_argument("result", help="产物（DWG / DXF）")
    ap.add_argument("out_png", help="输出 PNG 路径")
    ap.add_argument("--window", default="", help="x0,y0,x1,y1（模型空间坐标；不给=产物实际范围）")
    ap.add_argument("--width", type=float, default=22.0, help="图宽（英寸），默认 22")
    ap.add_argument("--dpi", type=int, default=110)
    ap.add_argument("--max-depth", type=int, default=8, help="INSERT 递归展开层数，默认 8")
    a = ap.parse_args(argv)

    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        from matplotlib.collections import LineCollection
        import ezdxf
    except ImportError as exc:
        print("缺少依赖: %s（见 requirements.txt：matplotlib / ezdxf）" % exc)
        return 1

    scripts_dir = Path(__file__).resolve().parent
    if str(scripts_dir) not in sys.path:
        sys.path.insert(0, str(scripts_dir))
    from skillcore.input import prepare_dxf_path

    try:
        src_prep = prepare_dxf_path(a.source, allow_dwg=True)
        res_prep = prepare_dxf_path(a.result, allow_dwg=True)
    except Exception as exc:
        print("[X] 输入准备失败: %s" % exc)
        return 1
    doc_s = ezdxf.readfile(str(src_prep.path))
    doc_o = ezdxf.readfile(str(res_prep.path))
    print("source:", a.source, ("(%s)" % src_prep.note) if src_prep.note else "")
    print("result:", a.result, ("(%s)" % res_prep.note) if res_prep.note else "")

    segs_s = _collect_layout(doc_s.modelspace(), a.max_depth)
    segs_o = _collect_layout(doc_o.modelspace(), a.max_depth)
    print("expanded segments: source=%d  result=%d" % (len(segs_s), len(segs_o)))

    if a.window:
        try:
            x0, y0, x1, y1 = [float(v) for v in a.window.split(",")]
        except Exception:
            print("[X] --window 需要 x0,y0,x1,y1 四个数字")
            return 1
    else:
        win = _window_from_result(doc_o)
        if not win:
            print("[X] 产物没有可用坐标范围，请显式给 --window")
            return 1
        x0, y0, x1, y1 = win
    if x1 <= x0 or y1 <= y0:
        print("[X] 窗口非法: %s" % (a.window,))
        return 1
    print("window: %.0f,%.0f,%.0f,%.0f" % (x0, y0, x1, y1))

    def clip(segs):
        out = []
        for s in segs:
            xs = [p[0] for p in s]
            ys = [p[1] for p in s]
            if max(xs) < x0 or min(xs) > x1 or max(ys) < y0 or min(ys) > y1:
                continue
            out.append(s)
        return out

    s_win = clip(segs_s)
    o_win = clip(segs_o)
    print("in-window segments: source=%d  result=%d" % (len(s_win), len(o_win)))

    W, H = x1 - x0, y1 - y0
    fig_w = a.width
    fig_h = fig_w * (H / W) / 2.0 + 0.45
    fig, axes = plt.subplots(1, 2, figsize=(fig_w, fig_h), dpi=a.dpi)
    for ax, segs, color, title in (
        (axes[0], s_win, "#b02020", "SOURCE all layers (%d segs)" % len(s_win)),
        (axes[1], o_win, "#101010", "RESULT (%d segs)" % len(o_win)),
    ):
        if segs:
            ax.add_collection(LineCollection(segs, colors=color, linewidths=0.12))
        ax.set_xlim(x0, x1)
        ax.set_ylim(y0, y1)
        ax.set_aspect("equal", adjustable="box")
        ax.set_title(title, fontsize=9)
        ax.tick_params(labelsize=5)
    fig.tight_layout(pad=0.4)
    out_path = Path(a.out_png)
    if out_path.parent and str(out_path.parent) not in ("", "."):
        out_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(str(out_path), dpi=a.dpi)
    print("saved:", out_path)
    print("提醒：必须打开这张 PNG 用眼睛看——源图有、产物没有的红色/缺失部位要逐项核对。")
    return 0


def _configure_stdout():
    """CLI 输出统一 UTF-8，避免 Windows 管道下中文路径/提示乱码。"""
    try:
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    except Exception:
        pass


if __name__ == "__main__":
    _configure_stdout()
    sys.exit(main())
