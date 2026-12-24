# -*- coding: utf-8 -*-
"""在图纸最外围加一个打印外框（红色闭合多段线）。

口径（用户 2026-11-02 定）：
  ① 框 = 上 / 下 / 左 / 右四个方向最外点围成的矩形，**严格贴合**（默认 `--margin 0`）；
  ② 颜色 ACI 1（红），图层默认 `000_Kuang`（与楼层框同层，打印流程直接可用）；
  ③ 文字默认**不参与**极值计算（房间名在墙内不影响；墙外图名/说明不会把框撑大），
     `--include-text` 可打开；
  ④ 只新增一条闭合 LWPOLYLINE，其余实体零改动；
  ⑤ `000_Kuang` 常同时放楼层框，因此**默认不删同层其它框**，只替换与本框重合的那一条
     （容差 1 mm）；要清空同层必须显式 `--replace-layer`。

为什么单独一个脚本：
  纯建筑产物（clean_plan --profile pure）只保证「内容正确」，不保证「有打印框」；
  打印流程 snap_frames.py 靠 `--frame-layer` 拾取闭合多段线，所以框要单独画。
  ⚠️ 若先跑 `clean_plan --mono` 再加框，顺序反了会把红框刷成 7 号色 —— 加框必须在 mono 之后。

用法:
  # 按建筑最外点加红框（默认 000_Kuang / ACI 1 / 0.50 mm）
  python scripts/add_print_frame.py 纯建筑.dxf 纯建筑_外框.dxf --preview 核对.png

  # 四周留 50 个图形单位，并输出极值来源登记表
  python scripts/add_print_frame.py 图.dxf 出.dxf --margin 50 --report-csv 外框登记.csv

  # 只按墙和门窗算（不让柱/台阶把框放大）
  python scripts/add_print_frame.py 图.dxf 出.dxf --include-layers "A-WALL-BRI,WINDOW"

  # 已有打印框要重画（清空同层）
  python scripts/add_print_frame.py 图.dxf 出.dxf --replace-layer
"""
import argparse
import collections
import csv
import io
import os
import re
import sys

from skillcore.input import prepare_dxf_path
from skillcore.paths import UnsafeOutputError, assert_distinct_paths, atomic_target
from skillcore.validation import audit_fixes, report_ok, validate_dxf

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')

TEXTLIKE = ('TEXT', 'MTEXT', 'ATTRIB')
# 这些类型不参与极值：WIPEOUT 是遮罩、VIEWPORT 是布局视口、SEQEND/ATTDEF 是块附属
SKIP_TYPES = ('WIPEOUT', 'VIEWPORT', 'SEQEND', 'ATTDEF')

# 默认排除「框 / 图签」类层：旧框若参与计算，新框会正好套在旧框上（越跑越大或跑偏）
DEFAULT_EXCLUDE_LAYERS = '000_Kuang,000_WK,000_打印框,000_外框,000_楼层标签'
DEFAULT_EXCLUDE_PATTERNS = (r'图框', r'图签', r'^TK-', r'格原-标准图框', r'划线')

# LWPOLYLINE 允许的线宽档位（单位 1/100 mm），取最近档
LW_STEPS = (0, 5, 9, 13, 15, 18, 20, 25, 30, 35, 40, 50, 53, 60, 70, 80, 90,
            100, 106, 120, 140, 158, 200, 211)


def nearest_lineweight(mm: float) -> int:
    """把 mm 线宽换算成 DXF 允许的 1/100 mm 档位。"""
    target = max(0, int(round(mm * 100)))
    return min(LW_STEPS, key=lambda v: (abs(v - target), v))


def bbox_of(entity):
    """单实体包围盒（fast=True：INSERT 用块缓存，不逐点展开）。失败返回 None。"""
    from ezdxf.bbox import extents

    try:
        box = extents([entity], fast=True)
    except Exception:
        return None
    if box is None or not box.has_data:
        return None
    lo, hi = box.extmin, box.extmax
    return (lo.x, lo.y, hi.x, hi.y)


def center_of(box):
    return ((box[0] + box[2]) / 2.0, (box[1] + box[3]) / 2.0)


def collect_entities(msp, args, layer_patterns):
    """按参数挑选参与极值计算的实体，返回 (候选列表, 统计)。"""
    include = {s.strip() for s in args.include_layers.split(',') if s.strip()}
    exclude = {s.strip() for s in args.exclude_layers.split(',') if s.strip()}
    stats = collections.Counter()
    picked = []

    for e in msp:
        t = e.dxftype()
        layer = e.dxf.layer
        if t in SKIP_TYPES:
            stats['跳过:类型'] += 1
            continue
        if t in TEXTLIKE and not args.include_text:
            stats['跳过:文字'] += 1
            continue
        if include:
            if layer not in include:
                stats['跳过:不在include'] += 1
                continue
        else:
            if layer in exclude:
                stats['跳过:排除层'] += 1
                continue
            if any(re.search(p, layer, re.IGNORECASE) for p in layer_patterns):
                stats['跳过:框图签'] += 1
                continue
        picked.append(e)
    return picked, stats


def drop_flying(items, fly_ratio):
    """剔除制图拉飞的孤立实体：以「实体中心」的中位数为中心，距离超过
    fly_ratio × 距离中位数 的算离群。返回 (保留项, 剔除项)。

    用中位数而不是均值：少数几个拉飞实体会把均值直接带偏，中位数不会。
    """
    if fly_ratio <= 0 or len(items) < 5:
        return items, []
    centers = [center_of(b) for _, b in items]
    mx = sorted(c[0] for c in centers)[len(centers) // 2]
    my = sorted(c[1] for c in centers)[len(centers) // 2]
    dists = sorted(((c[0] - mx) ** 2 + (c[1] - my) ** 2) ** 0.5 for c in centers)
    dmed = dists[len(dists) // 2]
    if dmed <= 0:
        return items, []
    limit = fly_ratio * dmed
    keep, dropped = [], []
    for item in items:
        cx, cy = center_of(item[1])
        if ((cx - mx) ** 2 + (cy - my) ** 2) ** 0.5 > limit:
            dropped.append(item)
        else:
            keep.append(item)
    return keep, dropped


def extreme_report(items):
    """四向极值 + 每个方向命中的实体，返回 (x0, y0, x1, y1, detail)。"""
    dirs = {
        '左': (lambda b: b[0], min),
        '下': (lambda b: b[1], min),
        '右': (lambda b: b[2], max),
        '上': (lambda b: b[3], max),
    }
    detail = {}
    for name, (getter, pick) in dirs.items():
        best = pick(items, key=lambda it: getter(it[1]))
        detail[name] = (getter(best[1]), best[0], best[1])
    x0 = detail['左'][0]
    y0 = detail['下'][0]
    x1 = detail['右'][0]
    y1 = detail['上'][0]
    return x0, y0, x1, y1, detail


def find_layer_frames(msp, layer):
    """同层已有的框（LWPOLYLINE / POLYLINE），返回 [(entity, bbox)]。"""
    found = []
    for e in msp:
        if e.dxftype() not in ('LWPOLYLINE', 'POLYLINE'):
            continue
        if e.dxf.layer != layer:
            continue
        box = bbox_of(e)
        if box:
            found.append((e, box))
    return found


def same_box(a, b, tol=1.0):
    return all(abs(a[i] - b[i]) <= tol for i in range(4))


def render_preview(doc, frame, out_png, title):
    """画一张核对图：几何按图层着色，外框用红色粗线。"""
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    from ezdxf import path as ezpath

    plt.rcParams['font.sans-serif'] = ['Microsoft YaHei', 'SimHei', 'DejaVu Sans']
    plt.rcParams['axes.unicode_minus'] = False
    fig, ax = plt.subplots(figsize=(10, 10), dpi=120)
    fig.patch.set_facecolor('white')
    palette = ['#111111', '#1f6fd0', '#0a8a3a', '#8a4fbf', '#c07a00', '#5a5a5a']
    colors, drawn = {}, 0
    for e in doc.modelspace():
        t = e.dxftype()
        if t in TEXTLIKE:
            text = e.dxf.text if t == 'TEXT' else (e.text if t == 'MTEXT' else e.dxf.text)
            try:
                ax.text(e.dxf.insert.x, e.dxf.insert.y, str(text), fontsize=8,
                        color='#0a8a3a', ha='center', va='center')
            except Exception:
                pass
            continue
        layer = e.dxf.layer
        if layer not in colors:
            colors[layer] = palette[len(colors) % len(palette)]
        if t in ('LINE', 'LWPOLYLINE', 'POLYLINE', 'ARC', 'CIRCLE', 'ELLIPSE', 'SPLINE'):
            try:
                pts = [(v.x, v.y) for v in ezpath.make_path(e).flattening(0.2)]
            except Exception:
                continue
            if len(pts) >= 2:
                ax.plot([p[0] for p in pts], [p[1] for p in pts], color=colors[layer], lw=0.85)
                drawn += 1
    x0, y0, x1, y1 = frame
    ax.plot([x0, x1, x1, x0, x0], [y0, y0, y1, y1, y0], color='#e00000', lw=2.2)
    ax.set_aspect('equal')
    ax.autoscale_view()
    ax.set_title(title, fontsize=10)
    ax.tick_params(labelsize=7)
    plt.tight_layout()
    plt.savefig(out_png, facecolor='white')
    plt.close(fig)
    return drawn


def main(argv=None):
    ap = argparse.ArgumentParser(
        description='在图纸最外围加一个打印外框（红色闭合多段线）',
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    ap.add_argument('dxf', help='输入 DXF/DWG')
    ap.add_argument('out', help='输出 DXF（不能与输入同路径）')
    ap.add_argument('--layer', default='000_Kuang', help='外框图层（默认 000_Kuang）')
    ap.add_argument('--color', type=int, default=1, help='ACI 索引色（默认 1=红）')
    ap.add_argument('--lineweight', type=float, default=0.5, help='线宽 mm（默认 0.5）')
    ap.add_argument('--margin', type=float, default=0.0,
                    help='外扩距离（默认 0=严格贴合最外点；负值内缩）')
    ap.add_argument('--include-layers', default='',
                    help='只按这些层算极值（逗号分隔，优先于排除规则）')
    ap.add_argument('--exclude-layers', default=DEFAULT_EXCLUDE_LAYERS,
                    help='排除这些层（默认 %s）' % DEFAULT_EXCLUDE_LAYERS)
    ap.add_argument('--exclude-patterns', default=','.join(DEFAULT_EXCLUDE_PATTERNS),
                    help='排除层名正则（默认 图框/图签/TK-/格原-标准图框/划线）')
    ap.add_argument('--include-text', action='store_true',
                    help='文字也参与极值计算（默认不参与）')
    ap.add_argument('--fly-ratio', type=float, default=20.0,
                    help='拉飞判定：中心距 > 该倍数 × 距离中位数则剔除（0=关，默认 20）')
    ap.add_argument('--replace-layer', action='store_true',
                    help='清空同层所有旧框再画（默认只替换与本框重合的那条）')
    ap.add_argument('--preview', default='', help='输出核对 PNG')
    ap.add_argument('--report-csv', default='', help='四向极值来源登记 CSV')
    ap.add_argument('--dry-run', action='store_true', help='只报告，不写文件')
    ap.add_argument('--no-oda-check', action='store_true', help='跳过 ODA 回读校验')
    ap.add_argument('--no-auto-install-oda', action='store_true', help='不自动准备 ODA')
    args = ap.parse_args(argv)

    try:
        assert_distinct_paths([args.dxf], args.out)
    except UnsafeOutputError as exc:
        print('[X] %s' % exc)
        return 2

    try:
        prepared = prepare_dxf_path(
            args.dxf,
            allow_dwg=True,
            auto_install_oda=not args.no_auto_install_oda,
        )
    except Exception as exc:
        print('[X] 输入无法读取: %s' % exc)
        return 2
    src = str(prepared.path)
    print(src)
    if prepared.note:
        print('输入预处理: %s' % prepared.note)

    import ezdxf

    doc = ezdxf.readfile(src)
    msp = doc.modelspace()
    layer_patterns = [p.strip() for p in args.exclude_patterns.split(',') if p.strip()]

    picked, stats = collect_entities(msp, args, layer_patterns)
    total = len(list(msp))
    print('模型空间 %d 个实体 → 候选 %d 个%s'
          % (total, len(picked),
             ('（' + '，'.join('%s %d' % kv for kv in stats.most_common()) + '）')
             if stats else ''))

    boxes = []
    unmeasured = 0
    for e in picked:
        box = bbox_of(e)
        if box is None:
            unmeasured += 1
            continue
        boxes.append((e, box))
    if unmeasured:
        print('  无法测量包围盒: %d 个（已跳过）' % unmeasured)
    if not boxes:
        print('[X] 没有可参与计算的有效实体，未写文件。')
        return 1

    kept, dropped = drop_flying(boxes, args.fly_ratio)
    if dropped:
        print('拉飞剔除: %d 个（--fly-ratio %.0f，如需保留请调大或设 0）'
              % (len(dropped), args.fly_ratio))
        for e, box in dropped[:10]:
            print('    %s @ %s  bbox=(%.1f, %.1f)-(%.1f, %.1f)'
                  % (e.dxftype(), e.dxf.layer, box[0], box[1], box[2], box[3]))
        if len(dropped) > 10:
            print('    …… 其余 %d 个见 CSV' % (len(dropped) - 10))
    else:
        print('拉飞剔除: 0 个')

    x0, y0, x1, y1, detail = extreme_report(kept)
    m = args.margin
    frame = (x0 - m, y0 - m, x1 + m, y1 + m)
    print('极值:')
    for name in ('左', '右', '下', '上'):
        value, ent, box = detail[name]
        print('  %s %14.3f  ← %s @ %s' % (name, value, ent.dxftype(), ent.dxf.layer))
    print('外框: (%.3f, %.3f) - (%.3f, %.3f)  尺寸 %.1f × %.1f'
          % (frame[0], frame[1], frame[2], frame[3],
             frame[2] - frame[0], frame[3] - frame[1]))
    if frame[2] - frame[0] <= 0 or frame[3] - frame[1] <= 0:
        print('[X] 框尺寸非正（--margin 过大？），未写文件。')
        return 1

    # ---- 同层旧框处理 ----
    existing = find_layer_frames(msp, args.layer)
    replaced = cleared = 0
    others = []
    for ent, box in existing:
        if args.replace_layer:
            msp.delete_entity(ent)
            cleared += 1
        elif same_box(box, frame, tol=1.0):
            msp.delete_entity(ent)
            replaced += 1
        else:
            others.append(box)
    if existing:
        print('图层 %s 已有框 %d 个：替换 %d，清空 %d，保留其它 %d'
              % (args.layer, len(existing), replaced, cleared, len(others)))
        for box in others[:5]:
            print('    保留: (%.1f, %.1f)-(%.1f, %.1f)' % box)
    else:
        print('图层 %s 已有框 0 个' % args.layer)

    # ---- 建层 + 画框 ----
    if args.layer not in doc.layers:
        doc.layers.add(args.layer, color=args.color)
    else:
        doc.layers.get(args.layer).dxf.color = args.color
    lw = nearest_lineweight(args.lineweight)
    msp.add_lwpolyline(
        [(frame[0], frame[1]), (frame[2], frame[1]),
         (frame[2], frame[3]), (frame[0], frame[3])],
        close=True,
        dxfattribs={'layer': args.layer, 'color': args.color, 'lineweight': lw},
    )
    print('%s外框: 1 条闭合 LWPOLYLINE（层 %s / ACI %d / %.2f mm）'
          % ('将新增' if args.dry_run else '新增', args.layer, args.color, lw / 100.0))

    # ---- 框外检查：几何必须 0，文字允许在外 ----
    outside_geom, outside_text = [], []
    for e in msp:
        if e.dxftype() in ('LWPOLYLINE',) and e.dxf.layer == args.layer:
            continue
        box = bbox_of(e)
        if box is None:
            continue
        out = (box[2] < frame[0] - 1 or box[0] > frame[2] + 1
               or box[3] < frame[1] - 1 or box[1] > frame[3] + 1)
        if not out:
            continue
        (outside_text if e.dxftype() in TEXTLIKE else outside_geom).append((e, box))
    print('框外实体: 几何 %d 个，文字 %d 个' % (len(outside_geom), len(outside_text)))
    for e, box in outside_geom[:10]:
        print('    %s @ %s  (%.1f, %.1f)-(%.1f, %.1f)'
              % (e.dxftype(), e.dxf.layer, box[0], box[1], box[2], box[3]))

    # ---- CSV ----
    if args.report_csv:
        with io.open(args.report_csv, 'w', encoding='utf-8-sig', newline='') as fh:
            writer = csv.writer(fh)
            writer.writerow(['方向', '坐标', '实体类型', '图层', 'bbox', '说明'])
            for name in ('左', '右', '下', '上'):
                value, ent, box = detail[name]
                writer.writerow([name, '%.6f' % value, ent.dxftype(), ent.dxf.layer,
                                 '%.3f,%.3f,%.3f,%.3f' % box, '极值来源'])
            for e, box in dropped:
                writer.writerow(['', '', e.dxftype(), e.dxf.layer,
                                 '%.3f,%.3f,%.3f,%.3f' % box, '拉飞剔除'])
            for e, box in outside_geom:
                writer.writerow(['', '', e.dxftype(), e.dxf.layer,
                                 '%.3f,%.3f,%.3f,%.3f' % box, '框外几何'])
            for e, box in outside_text:
                writer.writerow(['', '', e.dxftype(), e.dxf.layer,
                                 '%.3f,%.3f,%.3f,%.3f' % box, '框外文字'])
        print('登记表: %s' % args.report_csv)

    if args.dry_run:
        print('\n--dry-run：未写文件。')
        return 0

    # ---- 保存 + 校验 ----
    baseline = tuple(audit_fixes(src)) if not args.no_oda_check else ()
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    post = doc.audit()
    if post.errors:
        print('[X] 保存前 audit 发现 %d 个错误：' % len(post.errors))
        for item in post.errors[:10]:
            print('    ' + str(getattr(item, 'message', item)))
        return 1
    try:
        with atomic_target(args.out) as temp_output:
            doc.saveas(temp_output)
            report = validate_dxf(
                temp_output,
                baseline_fixes=baseline,
                oda_check=not args.no_oda_check,
                auto_install_oda=not args.no_auto_install_oda,
            )
            if not report_ok(report):
                print('\n[X] 产物校验失败：')
                for item in report.errors:
                    print('    ' + item)
                raise RuntimeError('add_print_frame output validation failed')
    except RuntimeError as exc:
        print('[X] 未写最终文件: %s' % exc)
        return 1
    print('ODA 回读: %s' % ('跳过' if args.no_oda_check else '通过'))
    print('\n输出: %s  (%.1f KB)'
          % (args.out, os.path.getsize(args.out) / 1024.0))

    if args.preview:
        drawn = render_preview(doc, frame,
                               args.preview,
                               '外框 %s（%.1f × %.1f）' % (args.layer,
                                                          frame[2] - frame[0],
                                                          frame[3] - frame[1]))
        print('核对图: %s（绘制 %d 条几何）' % (args.preview, drawn))
    return 0


if __name__ == '__main__':
    sys.exit(main())
