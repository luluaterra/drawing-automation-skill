# -*- coding: utf-8 -*-
"""画 框 + 编号 + 房间名，验证框是不是楼层框。
用法: render_check2.py <dxf> <out.png> <标题> <框层> <框色|any> <编号层> <房名层|-> [最小宽]
"""
import sys, io, math
from skillcore.input import prepare_dxf_path
from skillcore.paths import UnsafeOutputError, assert_distinct_paths
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from matplotlib.patches import Rectangle

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')
plt.rcParams['font.sans-serif'] = ['SimHei', 'Microsoft YaHei']
plt.rcParams['axes.unicode_minus'] = False

path, outpng, title = str(prepare_dxf_path(sys.argv[1]).path), sys.argv[2], sys.argv[3]
try:
    assert_distinct_paths([sys.argv[1]], outpng)
except UnsafeOutputError as exc:
    raise SystemExit(f'[X] {exc}')
flayer, fcolor, numlayer = sys.argv[4], sys.argv[5], sys.argv[6]
namelayer = sys.argv[7] if len(sys.argv) > 7 and sys.argv[7] != '-' else None
MINW = float(sys.argv[8]) if len(sys.argv) > 8 else 20000.0

def dec(b):
    for enc in ('utf-8', 'gbk', 'latin-1'):
        try: return b.decode(enc)
        except UnicodeDecodeError: continue
    return b.decode('latin-1', 'replace')

sec = None; cur = None; boxes = []; nums = []; names = []
with open(path, 'rb') as fh:
    while True:
        cl = fh.readline()
        if not cl: break
        vl = fh.readline()
        if not vl: break
        try: code = int(cl.strip())
        except ValueError: continue
        val = vl.rstrip(b'\r\n')
        if code == 0:
            if cur:
                if cur['t'] == b'LWPOLYLINE' and cur['l'] == flayer and cur['xs']:
                    ok = (fcolor == 'any') or (str(cur['c']) == fcolor)
                    if ok:
                        w = max(cur['xs']) - min(cur['xs']); h = max(cur['ys']) - min(cur['ys'])
                        if w >= MINW or h >= MINW:
                            boxes.append((min(cur['xs']), min(cur['ys']), w, h))
                elif cur['t'] == b'TEXT' and cur['x'] is not None:
                    if cur['l'] == numlayer: nums.append((cur['x'], cur['y']))
                    elif namelayer and cur['l'] == namelayer: names.append((cur['x'], cur['y']))
            if val == b'SECTION':
                fh.readline(); sec = fh.readline().strip().decode('latin-1', 'replace').upper()
            elif val == b'ENDSEC':
                sec = None
            cur = {'t': val, 'l': '', 'c': '', 'xs': [], 'ys': [], 'x': None, 'y': None}
            continue
        if sec != 'ENTITIES' or cur is None: continue
        if code == 8: cur['l'] = dec(val.strip())
        elif code == 62:
            try: cur['c'] = int(val)
            except ValueError: pass
        elif code == 10:
            try:
                if cur['t'] == b'TEXT': cur['x'] = float(val)
                else: cur['xs'].append(float(val))
            except ValueError: pass
        elif code == 20:
            try:
                if cur['t'] == b'TEXT': cur['y'] = float(val)
                else: cur['ys'].append(float(val))
            except ValueError: pass

print('框 %d / 编号 %d / 房名 %d' % (len(boxes), len(nums), len(names)))
fig, ax = plt.subplots(figsize=(16, 9))
for i, (x, y, w, h) in enumerate(sorted(boxes, key=lambda b: b[0])):
    ax.add_patch(Rectangle((x, y), w, h, fill=False, ec='#2a9d8f', lw=1.2))
    ax.text(x, y + h, str(i), fontsize=7, color='#2a9d8f')
if nums: ax.scatter([p[0] for p in nums], [p[1] for p in nums], s=8, c='#d00000', zorder=3, label='编号')
if names: ax.scatter([p[0] for p in names], [p[1] for p in names], s=6, c='#1d3557', zorder=2, label='房间名')
ax.set_aspect('equal'); ax.grid(alpha=.25, lw=.4); ax.legend(fontsize=8, loc='upper right')
ax.set_title(title, fontsize=12)
fig.tight_layout(); fig.savefig(outpng, dpi=100)
print('已写 ' + outpng)
