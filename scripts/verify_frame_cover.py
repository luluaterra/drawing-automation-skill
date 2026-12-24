# -*- coding: utf-8 -*-
"""出图前核对：框有没有切掉建筑内容 —— 只报数字，**不设通过/失败阈值**。

为什么不能设阈值：本次实测（某医院东院区 B1–B4）框本身完全正确，但内容包围盒
四边都超出框（B4 溢 19.6/23.5/66.4/70.8 m）—— 超出的少数是轴网延长线和
框下方的楼梯详图。任何「超出即失败」的硬判据都会把正确的图判成错。

输出：
  ① 每框 框内实体数 / 内容包围盒 / 四边溢出（正值=内容超出框）/ 跨框实体数
  ② 每框 x、y 方向实体密度分箱（回答「框里这块空白是框画大了，还是本来就空」）
  ③ 框外实体：总数、紧邻（--margin 内）数、图层构成 Top5（定性框外是什么）
  ④ 框内大号文字数（--label-layer 给了才统计）

口径（写死，避免同一张图两套数）：
  内容包围盒 = 「包围盒中心落在框内」的实体的包围盒**并集**
  跨框实体   = 包围盒与 >= 2 个框相交的实体
  框外实体   = 包围盒不与任何框相交的实体
两种口径都输出（中心 / 相交），比对时先看口径再看数。

用法:
  verify_frame_cover.py <dxf> <框图层> [选项]
  verify_frame_cover.py <dxf> - --from-csv frames.csv      # 直接读 snap_frames 的清单

  --from-csv frames.csv   用 snap_frames 产出的清单（框选取完全一致，推荐）
  --frame-color any|1-255 框颜色
  --min-w 20000 --min-h 20000 --max-w 0 --max-h 0
  --nest-mode outermost|all   --nest-level -1
  --margin 5000           框外多少 mm 内算「紧邻」
  --bins 10               密度分箱数，0 = 不输出
  --label-layer L --label-minh 500
  --csv out.csv           每框指标写 CSV
"""
import argparse
import collections
import csv as csvmod
import io
import math
import os
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import dxf_scan as S


def load_csv(path):
    out = []
    with open(path, encoding='utf-8-sig', newline='') as fh:
        for r in csvmod.DictReader(fh):
            try:
                out.append((float(r['minx']), float(r['miny']),
                            float(r['maxx']), float(r['maxy'])))
            except (KeyError, TypeError, ValueError):
                continue
    return out


def dedupe(boxes, tol=1.0):
    out = []
    for b in sorted(boxes, key=lambda x: -S.area(x)):
        if any(all(abs(b[i] - u[i]) <= tol for i in range(4)) for u in out):
            continue
        out.append(b)
    return out


def contains(o, i):
    return (o[0] <= i[0] + 1 and o[1] <= i[1] + 1 and o[2] >= i[2] - 1 and o[3] >= i[3] - 1)


def pick_nest(uniq, mode, level):
    if not uniq:
        return []
    if mode == 'all':
        return uniq
    depth = [sum(1 for u in uniq if u is not f and contains(u, f)) for f in uniq]
    buckets = collections.defaultdict(list)
    for d, f in zip(depth, uniq):
        buckets[d].append(f)
    if level >= 0:
        return buckets.get(level, [])
    if len(buckets.get(0, [])) >= 2:
        return buckets[0]
    return buckets[max(sorted(buckets), key=lambda d: (len(buckets[d]), -d))]


def gap(a, b):
    """两个包围盒的间隙（mm）；相交为 0。"""
    dx = max(a[0] - b[2], b[0] - a[2], 0.0)
    dy = max(a[1] - b[3], b[1] - a[3], 0.0)
    return math.hypot(dx, dy)


def main():
    ap = argparse.ArgumentParser(description='核对框是否切掉内容（只报数，不判定）')
    ap.add_argument('dxf')
    ap.add_argument('flayer', help='框图层；用 --from-csv 时传 -')
    ap.add_argument('--from-csv', default='', help='用 snap_frames 的 frames.csv')
    ap.add_argument('--frame-color', default='any')
    ap.add_argument('--min-w', type=float, default=20000.0)
    ap.add_argument('--min-h', type=float, default=20000.0)
    ap.add_argument('--max-w', type=float, default=0.0, help='0 = 不限')
    ap.add_argument('--max-h', type=float, default=0.0, help='0 = 不限')
    ap.add_argument('--nest-mode', default='outermost', choices=['outermost', 'all'])
    ap.add_argument('--nest-level', type=int, default=-1)
    ap.add_argument('--margin', type=float, default=5000.0, help='框外紧邻半径 mm（默认 5000）')
    ap.add_argument('--bins', type=int, default=10, help='密度分箱数，0 = 不输出')
    ap.add_argument('--label-layer', default='', help='楼层标签所在图层')
    ap.add_argument('--label-minh', type=float, default=500.0)
    ap.add_argument('--csv', default='', help='每框指标写 CSV')
    a = ap.parse_args()

    if a.from_csv:
        frames = sorted(dedupe(load_csv(a.from_csv)), key=lambda f: f[0])
        src = '清单 %s' % a.from_csv
    else:
        if a.flayer in ('', '-'):
            print('[X] 没给框图层。用 verify_frame_cover.py <dxf> <框图层>，'
                  '或 --from-csv frames.csv')
            return 1
        cand = []

        def on_frame(e):
            if e.t not in ('LWPOLYLINE', 'POLYLINE') or e.layer != a.flayer:
                return
            if a.frame_color != 'any' and str(e.color or '') != a.frame_color:
                return
            b = S.entity_bbox(e)
            if b is None:
                return
            w, h = b[2] - b[0], b[3] - b[1]
            if w < a.min_w or h < a.min_h:
                return
            if a.max_w and w > a.max_w:
                return
            if a.max_h and h > a.max_h:
                return
            cand.append(b)
        S.scan_entities(a.dxf, on_frame)
        frames = sorted(pick_nest(dedupe(cand), a.nest_mode, a.nest_level), key=lambda f: f[0])
        src = '图层 %s（色 %s）' % (a.flayer, a.frame_color)

    if not frames:
        print('[X] 0 个框。先跑 detect_frame_layer.py 确认框在哪层，'
              '或降 --min-w/--min-h。')
        return 1

    # 一遍扫实体，保存包围盒
    ents = []          # (bbox, layer, type, cx, cy)
    labels = []

    def on(e):
        b = S.entity_bbox(e)
        if b is None:
            return
        c = S.entity_center(e, b)
        ents.append((b, e.layer, e.t, c[0], c[1]))
        if a.label_layer and e.t in S.TEXTLIKE and e.layer == a.label_layer:
            if (e.h or 0) >= a.label_minh:
                labels.append((c[0], c[1]))
    S.scan_entities(a.dxf, on)

    print('%s' % a.dxf)
    print('框: %s → %d 个 ｜ 实体 %d 个' % (src, len(frames), len(ents)))
    print('口径: 内容包围盒=中心落框内实体的包围盒并集；跨框=与>=2框相交；'
          '框外=不与任何框相交')
    print('提示: 本脚本只报数字，不判定通过/失败（超框可能是轴网延长线或框外详图）')

    # 全局：每个实体与哪些框相交
    ins_center = [[] for _ in frames]
    ins_inter = [[] for _ in frames]
    out_cnt = 0
    out_near = 0
    out_layers = collections.Counter()
    cross = []
    for b, lay, t, cx, cy in ents:
        hit = [i for i, f in enumerate(frames) if S.boxes_hit(b, f)]
        for i in hit:
            ins_inter[i].append(b)
        if len(hit) >= 2:
            cross.append((lay, t, hit))
        if hit:
            for i in hit:
                if S.point_in(frames[i], cx, cy):
                    ins_center[i].append(b)
                    break
        else:
            out_cnt += 1
            out_layers[lay] += 1
            if any(gap(b, f) <= a.margin for f in frames):
                out_near += 1

    rows = []
    print()
    for i, f in enumerate(frames):
        w, h = f[2] - f[0], f[3] - f[1]
        cbs = ins_center[i]
        if cbs:
            cb = (min(b[0] for b in cbs), min(b[1] for b in cbs),
                  max(b[2] for b in cbs), max(b[3] for b in cbs))
            ov = (f[0] - cb[0], cb[2] - f[2], f[1] - cb[1], cb[3] - f[3])
        else:
            cb, ov = None, None
        nb = a.bins
        bx = collections.Counter()
        by = collections.Counter()
        if nb and cbs:
            for b in cbs:
                cx, cy = (b[0] + b[2]) / 2.0, (b[1] + b[3]) / 2.0
                bx[min(nb - 1, max(0, int((cx - f[0]) / (w / nb))))] += 1
                by[min(nb - 1, max(0, int((cy - f[1]) / (h / nb))))] += 1
        nlab = sum(1 for (x, y) in labels if S.point_in(f, x, y))
        print('[框 %d] %.1f × %.1f m  框内(中心)=%d 框内(相交)=%d 跨框=%d %s'
              % (i, w / 1000.0, h / 1000.0, len(cbs), len(ins_inter[i]),
                 sum(1 for c in cross if i in c[2]),
                 ('标签=%d' % nlab) if a.label_layer else ''))
        if cb:
            print('      内容包围盒 %.1f,%.1f → %.1f,%.1f m'
                  % (cb[0] / 1000.0, cb[1] / 1000.0, cb[2] / 1000.0, cb[3] / 1000.0))
            print('      四边溢出  左 %+.1f  右 %+.1f  下 %+.1f  上 %+.1f m   '
                  '(正=内容超出框)'
                  % (ov[0] / 1000.0, ov[1] / 1000.0, ov[2] / 1000.0, ov[3] / 1000.0))
        else:
            print('      框内没有实体（中心口径）—— 可能是空框，或框选错了层/尺寸')
        if nb and cbs:
            print('      x 密度: %s' % ' '.join('%d' % bx[k] for k in range(nb)))
            print('      y 密度: %s' % ' '.join('%d' % by[k] for k in range(nb)))
        rows.append([i, round(w, 1), round(h, 1), len(cbs), len(ins_inter[i]),
                     sum(1 for c in cross if i in c[2]),
                     *([round(v, 1) for v in cb] if cb else [''] * 4),
                     *([round(v, 1) for v in ov] if ov else [''] * 4),
                     nlab,
                     ' '.join('%d' % bx[k] for k in range(nb)) if nb and cbs else '',
                     ' '.join('%d' % by[k] for k in range(nb)) if nb and cbs else ''])

    print('\n框外实体: %d 个（其中距框 <= %.0fmm 的 %d 个）'
          % (out_cnt, a.margin, out_near))
    if out_layers:
        print('  图层构成 Top5: %s'
              % '、'.join('%s×%d' % kv for kv in out_layers.most_common(5)))
    if cross:
        print('跨框实体: %d 个 —— 图层 Top5: %s'
              % (len(cross), '、'.join('%s×%d' % kv
                                      for kv in collections.Counter(c[0] for c in cross)
                                      .most_common(5))))

    if a.csv and rows:
        with open(a.csv, 'w', encoding='utf-8-sig', newline='') as fh:
            fh.write('序号,宽mm,高mm,框内中心,框内相交,跨框,'
                     '内容minx,内容miny,内容maxx,内容maxy,'
                     '溢出左,溢出右,溢出下,溢出上,标签数,x密度,y密度\n')
            for r in rows:
                fh.write(','.join('"%s"' % str(v).replace('"', '""') for v in r) + '\n')
        print('\n指标清单: %s' % a.csv)
    return 0


if __name__ == '__main__':
    sys.exit(main())
