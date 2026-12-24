# -*- coding: utf-8 -*-
"""用「几何顶点最近邻」配准两图平移量 Δ（不依赖文字）。
在给定窗口内取 A 图所有 LINE/LWPOLYLINE 顶点，对每个点在 B 图点集里找最近点，
统计 (dx,dy) 的众数（按 500mm 分桶）。
用法: align_by_geom.py <A.dxf> <B.dxf> <x0> <y0> <x1> <y1> [桶mm] [步长]
"""
import io, sys, collections, math
from skillcore.input import prepare_dxf_path
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')

A, B = str(prepare_dxf_path(sys.argv[1]).path), str(prepare_dxf_path(sys.argv[2]).path)
X0, Y0, X1, Y1 = (float(a) for a in sys.argv[3:7])
BUCKET = float(sys.argv[7]) if len(sys.argv) > 7 else 500.0
STEP = int(sys.argv[8]) if len(sys.argv) > 8 else 20


def dec(b):
    for e in ('utf-8', 'gbk', 'latin-1'):
        try:
            return b.decode(e)
        except UnicodeDecodeError:
            continue
    return b.decode('latin-1', 'replace')


def pts(path, win):
    x0, y0, x1, y1 = win
    sec = None
    cur = None
    xs, ys = [], []
    out = []
    cnt = 0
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
                if cur in ('LINE', 'LWPOLYLINE') and xs:
                    n = min(len(xs), len(ys))
                    for i in range(0, n, STEP):
                        if x0 <= xs[i] <= x1 and y0 <= ys[i] <= y1:
                            out.append((xs[i], ys[i]))
                cur = dec(val)
                if cur == 'SECTION':
                    fh.readline(); sec = dec(fh.readline().strip()).upper()
                elif cur == 'ENDSEC':
                    sec = None
                xs, ys = [], []
                continue
            if sec != 'ENTITIES':
                continue
            if code == 10:
                try:
                    xs.append(float(val))
                except ValueError:
                    pass
            elif code == 20:
                try:
                    ys.append(float(val))
                except ValueError:
                    pass
    return out


def grid(ps, cell):
    g = {}
    for p in ps:
        g.setdefault((int(p[0] // cell), int(p[1] // cell)), []).append(p)
    return g


def nearest(g, p, cell, rng=2):
    cx, cy = int(p[0] // cell), int(p[1] // cell)
    best = None
    bd = None
    for i in range(cx - rng, cx + rng + 1):
        for j in range(cy - rng, cy + rng + 1):
            for q in g.get((i, j), ()):
                d = (q[0] - p[0]) ** 2 + (q[1] - p[1]) ** 2
                if bd is None or d < bd:
                    bd = d; best = q
    return best, bd


win = (X0, Y0, X1, Y1)
PA = pts(A, win)
PB = pts(B, (X0 - 2e6, Y0 - 2e6, X1 + 2e6, Y1 + 2e6))
print('A 窗口内顶点 %d 个   B 候选顶点 %d 个' % (len(PA), len(PB)))
CELL = 20000.0
g = grid(PB, CELL)
votes = collections.Counter()
near = 0
for p in PA:
    q, d2 = nearest(g, p, CELL)
    if q is None:
        continue
    if d2 is not None and d2 < 3000 ** 2:
        near += 1
    votes[(round((q[0] - p[0]) / BUCKET) * BUCKET, round((q[1] - p[1]) / BUCKET) * BUCKET)] += 1
print('Δ 众数 top8（桶 %gmm）:' % BUCKET)
for d, n in votes.most_common(8):
    print('   Δ=(%10d,%10d)  票 %d' % (d[0], d[1], n))
