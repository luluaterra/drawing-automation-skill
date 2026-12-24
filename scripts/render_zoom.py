# -*- coding: utf-8 -*-
"""渲染指定坐标窗口：全部 LINE/LWPOLYLINE 灰色，指定图层高亮（线+文字）。
用法: render_zoom.py <dxf> <out.png> <x0> <y0> <x1> <y1> [hl图层1,hl图层2] [标题]
"""
import io, os, sys
from skillcore.input import prepare_dxf_path
from skillcore.paths import UnsafeOutputError, assert_distinct_paths
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from matplotlib.collections import LineCollection

plt.rcParams['font.sans-serif'] = ['Microsoft YaHei', 'SimHei', 'DejaVu Sans']
plt.rcParams['axes.unicode_minus'] = False

_source_arg = sys.argv[1]
path, outpng = str(prepare_dxf_path(_source_arg).path), sys.argv[2]
try:
    assert_distinct_paths([_source_arg], outpng)
except UnsafeOutputError as exc:
    raise SystemExit(f'[X] {exc}')
X0, Y0, X1, Y1 = (float(a) for a in sys.argv[3:7])
hls = sys.argv[7].split(',') if len(sys.argv) > 7 and sys.argv[7] else []
title = sys.argv[8] if len(sys.argv) > 8 else os.path.basename(_source_arg)


def dec(b):
    for enc in ('utf-8', 'gbk', 'latin-1'):
        try:
            return b.decode(enc)
        except UnicodeDecodeError:
            continue
    return b.decode('latin-1', 'replace')


def isnum(b):
    try:
        float(b)
        return True
    except ValueError:
        return False


sec = None
cur = None
grey = []
hl = {h: [] for h in hls}
htxt = {h: [] for h in hls}
xs, ys, x10, y10, x11, y11, txt, lay = [], [], None, None, None, None, '', ''


def flush():
    global xs, ys, x10, y10, x11, y11, txt, lay, cur
    if sec != 'ENTITIES' or cur is None:
        return
    if cur == 'LWPOLYLINE' and len(xs) >= 2:
        n = min(len(xs), len(ys))
        segs = [[(xs[i], ys[i]), (xs[i + 1], ys[i + 1])] for i in range(n - 1)]
        if n >= 3:
            segs.append([(xs[-1], ys[-1]), (xs[0], ys[0])])
        (hl[lay] if lay in hl else grey).extend(segs)
    elif cur == 'LINE' and None not in (x10, y10, x11, y11):
        seg = [(x10, y10), (x11, y11)]
        (hl[lay] if lay in hl else grey).append(seg)
    if cur == 'TEXT' and x10 is not None and lay in htxt:
        htxt[lay].append((x10, y10, txt))
    xs, ys, x10, y10, x11, y11, txt, lay = [], [], None, None, None, None, '', ''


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
            flush()
            cur = dec(val)
            if cur == 'SECTION':
                fh.readline(); sec = dec(fh.readline().strip()).upper()
            elif cur == 'ENDSEC':
                sec = None
            continue
        if sec != 'ENTITIES':
            continue
        if code == 8:
            lay = dec(val.strip())
        elif code == 10 and isnum(val):
            v = float(val); x10 = v; xs.append(v)
        elif code == 11 and isnum(val):
            x11 = float(val)
        elif code == 20 and isnum(val):
            v = float(val); y10 = v; ys.append(v)
        elif code == 21 and isnum(val):
            y11 = float(val)
        elif code == 1:
            txt += dec(val)
flush()

fig, ax = plt.subplots(figsize=(15, 12))
g = [s for s in grey if s[0][0] is not None and s[0][1] is not None]
if g:
    ax.add_collection(LineCollection(g, colors='#c8c8c8', linewidths=.4))
COLORS = ['#EE0000', '#0044EE', '#00A000', '#CC00CC', '#FF8800']
for i, h in enumerate(hls):
    if hl[h]:
        ax.add_collection(LineCollection(hl[h], colors=COLORS[i % len(COLORS)], linewidths=1.0))
    if htxt[h]:
        ax.scatter([p[0] for p in htxt[h]], [p[1] for p in htxt[h]], s=10,
                   c=COLORS[i % len(COLORS)], zorder=5)
        for px, py, t in htxt[h][:500]:
            ax.text(px, py, t, fontsize=5, color=COLORS[i % len(COLORS)], zorder=6)
ax.set_xlim(X0, X1); ax.set_ylim(Y0, Y1)
ax.set_aspect('equal'); ax.grid(alpha=.2, lw=.3); ax.set_title(title, fontsize=11)
fig.tight_layout(); fig.savefig(outpng, dpi=110)
print('已写 %s  (灰线 %d 段)' % (outpng, len(g)))
