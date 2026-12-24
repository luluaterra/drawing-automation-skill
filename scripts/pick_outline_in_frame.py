# -*- coding: utf-8 -*-
"""在每个「图纸图框」内，挑出「完全落在框内、面积最大」的 LWPOLYLINE —— 即该层的楼层轮廓。

为什么需要它：`面积线` 这类图层常把「图纸图框」和「楼层轮廓」混装在一起，
按尺寸下限全局筛很容易**只留下图框、把轮廓全排除**（某项目连廊就踩过）。
本脚本改用「框内最大内嵌」这个拓扑判据，不依赖尺寸阈值。

用法: pick_outline_in_frame.py <dxf> <轮廓图层> <框图层> <框色|any> [最小框宽mm] [输出csv]
  <轮廓图层> 与 <框图层> 可以是同一层（脚本会自动把框本身排除）。
  ⚠️ 判框用「宽、高**都** ≥ 最小框宽」—— 用 or 的话，轮廓自己（长边很长）也会被当成框。
输出 CSV（可直接喂给 inject3in1.py 的 wlpoly= 参数）: x0,y0,x1,y1
"""
import sys, io, csv
from skillcore.input import prepare_dxf_path
from skillcore.paths import UnsafeOutputError, assert_distinct_paths

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')

path = str(prepare_dxf_path(sys.argv[1]).path)
LAY_POLY = sys.argv[2]
LAY_FRAME = sys.argv[3]
FCOLOR = sys.argv[4] if len(sys.argv) > 4 else 'any'
MINW = float(sys.argv[5]) if len(sys.argv) > 5 else 100000.0
OUTCSV = sys.argv[6] if len(sys.argv) > 6 else None
if OUTCSV:
    try:
        assert_distinct_paths([sys.argv[1]], OUTCSV)
    except UnsafeOutputError as exc:
        raise SystemExit(f'[X] {exc}')


def dec(b):
    for enc in ('utf-8', 'gbk', 'latin-1'):
        try:
            return b.decode(enc)
        except UnicodeDecodeError:
            continue
    return b.decode('latin-1', 'replace')


sec = None
cur = None
polys = []   # (x0,y0,x1,y1) 轮廓图层
frames = []  # (x0,y0,x1,y1) 框图层
with open(path, 'rb') as fh:
    while True:
        cl = fh.readline()
        if not cl:
            break
        vl = fh.readline()
        if not vl:
            break
        try:
            code = int(cl.strip())
        except ValueError:
            continue
        val = vl.rstrip(b'\r\n')
        if code == 0:
            if cur and cur['t'] == b'LWPOLYLINE' and cur['xs'] and cur['ys']:
                bb = (min(cur['xs']), min(cur['ys']), max(cur['xs']), max(cur['ys']))
                if cur['l'] == LAY_POLY:
                    polys.append(bb)
                if cur['l'] == LAY_FRAME:
                    if FCOLOR == 'any' or str(cur['c']) == FCOLOR:
                        w = bb[2] - bb[0]
                        h = bb[3] - bb[1]
                        # ★ 宽高「都」达标才算框 —— 用 or 的话，轮廓自己（长边很长）也会被当成框
                        if w >= MINW and h >= MINW:
                            frames.append(bb)
            if val == b'SECTION':
                fh.readline()
                sec = fh.readline().strip().decode('latin-1', 'replace').upper()
            elif val == b'ENDSEC':
                sec = None
            cur = {'t': val, 'l': '', 'c': '', 'xs': [], 'ys': []}
            continue
        if sec != 'ENTITIES' or cur is None:
            continue
        if code == 8:
            cur['l'] = dec(val.strip())
        elif code == 62:
            try:
                cur['c'] = int(val)
            except ValueError:
                pass
        elif code == 10:
            try:
                cur['xs'].append(float(val))
            except ValueError:
                pass
        elif code == 20:
            try:
                cur['ys'].append(float(val))
            except ValueError:
                pass

print('轮廓图层[%s] LWPOLYLINE %d 个   框图层[%s] 色[%s] 框 %d 个'
      % (LAY_POLY, len(polys), LAY_FRAME, FCOLOR, len(frames)))
frames.sort(key=lambda b: (b[0], b[1]))

picked = []
for i, (fx0, fy0, fx1, fy1) in enumerate(frames):
    fa = max(1.0, (fx1 - fx0) * (fy1 - fy0))
    best = None
    for (px0, py0, px1, py1) in polys:
        # 完全落在框内（留 1mm 容差），且不是框本身（面积必须明显小于框）
        if px0 < fx0 - 1 or py0 < fy0 - 1 or px1 > fx1 + 1 or py1 > fy1 + 1:
            continue
        pa = (px1 - px0) * (py1 - py0)
        if pa >= fa * 0.9:
            continue
        if best is None or pa > best[0]:
            best = (pa, px0, py0, px1, py1)
    if best is None:
        print('  框%2d  (%d,%d)-(%d,%d)  %8.0f x %8.0f   → 框内没有轮廓（空框）'
              % (i, fx0, fy0, fx1, fy1, fx1 - fx0, fy1 - fy0))
        continue
    _, px0, py0, px1, py1 = best
    print('  框%2d  (%d,%d)-(%d,%d)  %8.0f x %8.0f   → 轮廓 %8.0f x %8.0f  (%d,%d)-(%d,%d)'
          % (i, fx0, fy0, fx1, fy1, fx1 - fx0, fy1 - fy0,
             px1 - px0, py1 - py0, px0, py0, px1, py1))
    picked.append((px0, py0, px1, py1))

print('\n挑出轮廓 %d 个' % len(picked))
if OUTCSV:
    # ★ 图框本身常有重复（同一框画两遍）→ 挑出的轮廓会重复，按 bbox 去重
    uniq, seen = [], set()
    for r in picked:
        if r in seen:
            continue
        seen.add(r)
        uniq.append(r)
    if len(uniq) != len(picked):
        print('去重：%d → %d' % (len(picked), len(uniq)))
    with open(OUTCSV, 'w', newline='', encoding='utf-8') as f:
        w = csv.writer(f)
        for r in uniq:
            w.writerow(['%d' % v for v in r])
    print('已写 %s（喂给 inject3in1.py 的 wlpoly=）' % OUTCSV)
