# -*- coding: utf-8 -*-
"""自动探测「楼层框在哪一层」——不写死 `000_WK` / `000_Kuang` / `面积线`。

判据（按可信度排序）：
  ① 该层有一批尺寸相近的闭合矩形（楼层框通常逐层同尺寸）；
  ② 这些矩形里装着大号文字（楼层标签，如 `B1` / `五~十一层`）；
  ③ 大号文字本身就在该层（更省事：框和图名同层）。
三个都没有的层（墙、轴网、填充）自然排到后面。

用法:
  detect_frame_layer.py <dxf> [--min-w 20000] [--min-h 20000] \
                        [--min-label-h 500] [--top 8] [--include-open]

  --include-open  未闭合的多段线也算候选框（有些图纸没勾「闭合」）
"""
import argparse
import collections
import io
import os
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import dxf_scan as S


def dedupe(boxes, tol=1.0):
    out = []
    for b in sorted(boxes, key=lambda x: -S.area(x)):
        if any(all(abs(b[i] - u[i]) <= tol for i in range(4)) for u in out):
            continue
        out.append(b)
    return out


def main():
    ap = argparse.ArgumentParser(description='自动探测楼层框图层')
    ap.add_argument('dxf')
    ap.add_argument('--min-w', type=float, default=20000.0, help='候选框最小宽 mm（默认 20000）')
    ap.add_argument('--min-h', type=float, default=20000.0, help='候选框最小高 mm（默认 20000）')
    ap.add_argument('--min-label-h', type=float, default=500.0,
                    help='算「大号文字」的字高下限 mm（默认 500）')
    ap.add_argument('--top', type=int, default=8, help='列前几名（默认 8）')
    ap.add_argument('--include-open', action='store_true', help='未闭合多段线也算候选框')
    a = ap.parse_args()

    rects = collections.defaultdict(list)     # 图层 → [bbox]
    labels = []                               # (图层, 字高, 文字, x, y)
    n_layer_rects = collections.Counter()     # 图层 → 总矩形数（含被尺寸过滤掉的）

    def on(e):
        if e.t in ('LWPOLYLINE', 'POLYLINE'):
            b = S.entity_bbox(e)
            if b is None:
                return
            n_layer_rects[e.layer] += 1
            if not a.include_open and not (e.flags & 1):
                return
            w, h = b[2] - b[0], b[3] - b[1]
            if w < a.min_w or h < a.min_h:
                return
            rects[e.layer].append(b)
            return
        if e.t in S.TEXTLIKE:
            p = S.text_anchor(e)
            if p is None:
                return
            h = e.h or 0.0
            if h >= a.min_label_h:
                labels.append((e.layer, h, (e.text or '').strip(), p[0], p[1]))

    S.scan_entities(a.dxf, on)

    rows = []
    for lay, bs in rects.items():
        bs = dedupe(bs)
        n_lab_inside = 0            # 该层框内的大号文字（任意图层）条数
        n_rect_with_lab = 0         # 装着大号文字的框个数
        maxh = 0.0                  # 框内最大字高（楼层标签通常远高于普通标注）
        for b in bs:
            hit = [lab for lab in labels if S.point_in(b, lab[3], lab[4])]
            n_lab_inside += len(hit)
            if hit:
                n_rect_with_lab += 1
                maxh = max(maxh, max(lab[1] for lab in hit))
        n_lab_on = sum(1 for lab in labels if lab[0] == lay)
        sizes = collections.Counter((round((b[2] - b[0]) / 100.0), round((b[3] - b[1]) / 100.0))
                                    for b in bs)
        score = 3 * n_rect_with_lab + len(bs) + n_lab_on
        rows.append({
            'layer': lay, 'n': len(bs), 'n_raw': n_layer_rects[lay],
            'lab_in': n_lab_inside, 'rect_lab': n_rect_with_lab, 'lab_on': n_lab_on,
            'sizes': sizes, 'score': score, 'boxes': bs, 'maxh': maxh,
        })

    rows.sort(key=lambda r: (-r['score'], -r['rect_lab'], -r['n']))
    print('%s' % a.dxf)
    print('候选框尺寸阈值: %.0f × %.0f mm ｜ 大号文字下限: %g mm ｜ '
          '闭合才算: %s' % (a.min_w, a.min_h, a.min_label_h,
                          '否' if a.include_open else '是'))
    if not rows:
        print('\n没有任何图层含 >= 阈值的框。降阈值：--min-w 5000 --min-h 5000 --include-open')
        return 1

    print('\n%-22s %5s %5s %8s %8s %7s %7s %10s %s'
          % ('图层', '框数', '去重', '框内大字', '含字框', '同层大字', '得分',
             '框内最大字高', '尺寸种类'))
    for r in rows[:a.top]:
        print('%-22s %5d %5d %8d %8d %7d %7d %10g %s'
              % (r['layer'], r['n_raw'], r['n'], r['lab_in'], r['rect_lab'],
                 r['lab_on'], r['score'], r['maxh'], len(r['sizes'])))

    best = rows[0]
    print('\n建议: --frame-layer %s' % best['layer'])
    if best['lab_on']:
        print('      大号文字也在该层 → --title-layers %s（同层除外还要加其它图名层）'
              % best['layer'])
    else:
        lab_layers = collections.Counter(lab[0] for lab in labels
                                         if any(S.point_in(b, lab[3], lab[4]) for b in best['boxes']))
        if lab_layers:
            print('      框内大号文字在: %s → --title-layers %s'
                  % (', '.join(lab_layers), ','.join(lab_layers)))

    if len(best['sizes']) > 1:
        print('      注意：该层框尺寸有 %d 种（%s）—— 逐层不同可能是楼层轮廓而非图框，'
              '先用 check_frames.py 验一框对一层'
              % (len(best['sizes']), '、'.join('%d×%d' % k for k in best['sizes'])))
    else:
        print('      该层 %d 个框尺寸完全一致（%s）→ 更像「图框」而不是楼层轮廓'
              % (best['n'], '、'.join('%d×%d' % k for k in best['sizes'])))

    second = [r for r in rows[1:] if r['score'] > 0][:3]
    if second:
        print('      备选: %s' % '、'.join('%s(分%d)' % (r['layer'], r['score']) for r in second))
    return 0


if __name__ == '__main__':
    sys.exit(main())
