# -*- coding: utf-8 -*-
"""验证「大矩形是不是楼层框」：统计每框内落了多少个编号 / 大号楼层标签。

两种判据，至少给一个：
  编号（原有）：`<编号图层>` 里的文字落在框内的条数 —— 无编号图纸用不了；
  标签（新增）：`--label-layer` 里字高 >= `--label-minh` 的文字条数 ——
               本次某医院东院区 B1–B4 就是「框内只有一条大字 B1」，没有编号。

另附「框尺寸一致性」：各框尺寸相同 → 更像图框；逐层不同 → 更像楼层轮廓。

用法:
  check_frames.py <dxf> <框图层> <框色|any> <编号图层|-> [最小宽mm] \
                  [--label-layer 层名] [--label-minh 500]

  <编号图层> 传 `-` 表示这张图没有编号，只按标签判。
"""
import argparse
import collections
import io
import os
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import dxf_scan as S


def main():
    ap = argparse.ArgumentParser(description='验「一框对一层」：编号数 / 大号标签数')
    ap.add_argument('dxf')
    ap.add_argument('flayer')
    ap.add_argument('fcolor', help='框颜色索引，any = 不限')
    ap.add_argument('numlayer', help='编号图层；- = 无编号')
    ap.add_argument('minw', nargs='?', type=float, default=20000.0, help='最小宽/高 mm')
    ap.add_argument('--label-layer', default='', help='楼层标签所在图层')
    ap.add_argument('--label-minh', type=float, default=500.0, help='算标签的最小字高 mm')
    a = ap.parse_args()

    if a.numlayer == '-' and not a.label_layer:
        print('[X] 既没给编号图层，也没给 --label-layer —— 没有判据可用。')
        return 1

    boxes = []
    nums = []
    labels = []

    def on(e):
        if e.t == 'LWPOLYLINE' and e.layer == a.flayer:
            if a.fcolor != 'any' and str(e.color or '') != a.fcolor:
                return
            b = S.entity_bbox(e)
            if b is None:
                return
            w, h = b[2] - b[0], b[3] - b[1]
            if w >= a.minw and h >= a.minw:
                boxes.append((b[0], b[1], b[2], b[3], w, h))
            return
        if e.t not in S.TEXTLIKE:
            return
        p = S.text_anchor(e)
        if p is None:
            return
        if a.numlayer != '-' and e.layer == a.numlayer:
            nums.append((e.text or '', p[0], p[1]))
        if a.label_layer and e.layer == a.label_layer and (e.h or 0) >= a.label_minh:
            labels.append(((e.text or '').strip(), p[0], p[1]))

    S.scan_entities(a.dxf, on)

    boxes.sort(key=lambda b: b[0])
    print('框 %d 个（层=%s 色=%s）  编号 %d 个（层=%s）  标签 %d 个（层=%s, 字高>=%g）'
          % (len(boxes), a.flayer, a.fcolor, len(nums), a.numlayer,
             len(labels), a.label_layer or '-', a.label_minh))
    if not boxes:
        print('没有任何框。降 --minw，或用 dump_rects.py / detect_frame_layer.py 先确认框在哪层。')
        return 1

    def count_inside(items):
        c = collections.Counter()
        outside = 0
        for _, x, y in items:
            for i, (x0, y0, x1, y1, w, h) in enumerate(boxes):
                if x0 <= x <= x1 and y0 <= y <= y1:
                    c[i] += 1
                    break
            else:
                outside += 1
        return c, outside

    num_in, num_out = count_inside(nums)
    lab_in, lab_out = count_inside(labels)

    head = '%-4s %-14s %-24s' % ('#', '宽x高', 'minx,miny → maxx,maxy')
    if a.numlayer != '-':
        head += ' %6s' % '编号'
    if a.label_layer:
        head += ' %6s' % '标签'
    print(head)
    for i, (x0, y0, x1, y1, w, h) in enumerate(boxes):
        line = '%-4d %-14s %-24s' % (i, '%dx%d' % (round(w), round(h)),
                                     '%.0f,%.0f → %.0f,%.0f' % (x0, y0, x1, y1))
        if a.numlayer != '-':
            line += ' %6d' % num_in[i]
        if a.label_layer:
            line += ' %6d' % lab_in[i]
        print(line)

    if a.numlayer != '-':
        print('落在任何框外的编号: %d' % num_out)
    if a.label_layer:
        print('落在任何框外的标签: %d' % lab_out)

    sizes = collections.Counter((round(w), round(h)) for (_, _, _, _, w, h) in boxes)
    if len(sizes) == 1:
        print('框尺寸: %d 个框完全一致（%d×%d）→ 更像「图框」而不是逐层楼层轮廓'
              % (len(boxes), *next(iter(sizes))))
    else:
        print('框尺寸: %d 种（%s）'
              % (len(sizes), '、'.join('%d×%d' % k for k in sizes)))

    # 一框对一层的疑点登记（只登记，不判失败）
    if a.numlayer != '-' and len(nums):
        empty = [i for i in range(len(boxes)) if num_in[i] == 0]
        if empty:
            print('提示: 框 %s 内没有编号 —— 可能是空框，或编号没落进该层'
                  % ', '.join(str(i) for i in empty))
    if a.label_layer:
        bad = [i for i in range(len(boxes)) if lab_in[i] == 0]
        if bad:
            print('提示: 框 %s 内没有大号标签 —— 可能是空框，或标签层/字高阈值不对'
                  % ', '.join(str(i) for i in bad))
        multi = [i for i in range(len(boxes)) if lab_in[i] > 1]
        if multi:
            print('提示: 框 %s 内有多个标签 —— 一框对一层不成立，需人工确认'
                  % ', '.join(str(i) for i in multi))
    return 0


if __name__ == '__main__':
    sys.exit(main())
