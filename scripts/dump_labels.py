# -*- coding: utf-8 -*-
"""列出 DXF 里的文字，按字高排序 —— 用来找「楼层标签」这类大号文字。

为什么单独一支：楼层标签常常和框画在同一图层（本次实测 `000_Kuang` 层同时有
4 条字高 11075 的 `B1`–`B4` 和 1 条字高 0.2 的残留 MTEXT `B1`），
`text_by_layer_band.py` 只按图层统计会把它当成噪声。

用法:
  dump_labels.py <dxf> [--min-h 500] [--max-h 0] [--layer 000_Kuang] \
                 [--contains 正则] [--top 200] [--no-floor-hint]

  --min-h   只列字高 >= 该值的文字（默认 500mm；想看全部传 0）
  --layer   只看这些图层（逗号分隔）
  楼层候选   能按 floor_naming 规则解出楼层的文字会单独列出
"""
import argparse
import collections
import io
import os
import re
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import dxf_scan as S
import floor_naming as FN


def main():
    ap = argparse.ArgumentParser(description='按字高列出文字（找楼层标签 / 大号文字）')
    ap.add_argument('dxf')
    ap.add_argument('--min-h', type=float, default=500.0, help='最小字高 mm，0 = 全部（默认 500）')
    ap.add_argument('--max-h', type=float, default=0.0, help='最大字高 mm，0 = 不限')
    ap.add_argument('--layer', default='', help='只看这些图层（逗号分隔）')
    ap.add_argument('--contains', default='', help='文字正则过滤')
    ap.add_argument('--top', type=int, default=200, help='明细最多列多少条（默认 200）')
    ap.add_argument('--no-floor-hint', action='store_true', help='不输出「楼层候选」段')
    a = ap.parse_args()

    only = set(s.strip() for s in a.layer.split(',') if s.strip()) or None
    cre = re.compile(a.contains) if a.contains else None

    rows = []          # (h, type, layer, text, x, y)
    types = collections.Counter()

    def on(e):
        if e.t not in S.TEXTLIKE:
            return
        types[e.t] += 1
        if only and e.layer not in only:
            return
        t = (e.text or '').strip()
        if not t:
            return
        if cre and not cre.search(t):
            return
        h = e.h or 0.0
        if h < a.min_h or (a.max_h and h > a.max_h):
            return
        p = S.text_anchor(e) or e.ins
        if p is None:
            return
        rows.append((h, e.t, e.layer, t, p[0], p[1]))

    S.scan_entities(a.dxf, on)

    print('%s' % a.dxf)
    print('文字实体: %s ｜ 命中条件: %d 条（min-h=%g）'
          % (' '.join('%s=%d' % kv for kv in types.most_common()) or '无',
             len(rows), a.min_h))

    if not rows:
        print('没有符合条件的文字。放大范围：--min-h 0；指定图层：--layer <层名>')
        return 0

    # 按字高分档汇总：一眼看出「哪些是同一种字号」
    buckets = collections.defaultdict(list)
    for r in rows:
        buckets[(r[2], int(round(r[0] / 100.0) * 100))].append(r)
    print('\n字高分档（图层 × 字高，同档通常是同一类标注）:')
    for (lay, h), rs in sorted(buckets.items(), key=lambda kv: -kv[1][0][0])[:20]:
        ex = rs[0][3]
        print('  %-22s 字高 %-8g %4d 条  例: %s'
              % (lay, h, len(rs), (ex[:28] + '…') if len(ex) > 28 else ex))

    print('\n明细（按字高降序）:')
    print('  %-9s %-7s %-22s %-10s %-12s %s' % ('字高', '类型', '图层', 'x', 'y', '文字'))
    for h, t, lay, txt, x, y in sorted(rows, key=lambda r: -r[0])[:a.top]:
        s = (txt[:40] + '…') if len(txt) > 40 else txt
        print('  %-9g %-7s %-22s %-10.0f %-12.0f %s' % (h, t, lay, x, y, s))
    if len(rows) > a.top:
        print('  … 还有 %d 条（--top 调大）' % (len(rows) - a.top))

    if a.no_floor_hint:
        return 0

    # 楼层候选：整条文字按图名规则能解出楼层，或本身就是 B1/1F 这种短标签
    cand = []
    for h, t, lay, txt, x, y in sorted(rows, key=lambda r: -r[0]):
        fl = FN.title_to_floor(txt)
        if not fl and re.match(r'^(?:[BbMm]\d+|\d{1,2}[Ff])$', txt.strip()):
            fl = FN.floor_label(txt.strip())
        if fl and fl != FN.MACHINE:
            cand.append((h, lay, txt, fl, x, y))
    print('\n楼层候选（按 floor_naming 规则可解出楼层）:')
    if not cand:
        print('  无。这批文字不是楼层名 —— 改用编号前缀判楼层（num_prefix_stat.py）。')
    else:
        for h, lay, txt, fl, x, y in cand[:30]:
            print('  字高 %-8g %-20s → %-8s 「%s」 @ (%.0f, %.0f)'
                  % (h, lay, fl, txt[:30], x, y))
        print('  提示：字高明显高于同层其他文字的，才是真正的楼层标签；'
              '同一图层里字高很小的同名文字是残留噪声。')
    return 0


if __name__ == '__main__':
    sys.exit(main())
