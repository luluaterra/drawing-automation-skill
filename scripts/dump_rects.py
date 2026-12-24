# -*- coding: utf-8 -*-
"""列出某层 LWPOLYLINE 的包围盒（可按色/最小尺寸过滤），按 minx 排序。
用法: dump_rects.py <dxf> <层> <色|any> [最小宽] [最小高]
"""
import sys, io
from skillcore.input import prepare_dxf_path
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')
path, layer = str(prepare_dxf_path(sys.argv[1]).path), sys.argv[2]
color = sys.argv[3] if len(sys.argv) > 3 else 'any'
minw = float(sys.argv[4]) if len(sys.argv) > 4 else 0
minh = float(sys.argv[5]) if len(sys.argv) > 5 else 0


def dec(b):
    for enc in ('utf-8', 'gbk', 'latin-1'):
        try:
            return b.decode(enc)
        except UnicodeDecodeError:
            continue
    return b.decode('latin-1', 'replace')


sec = None
cur = None
out = []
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
            if cur and cur['t'] == b'LWPOLYLINE' and cur['l'] == layer and cur['xs']:
                if color == 'any' or str(cur['c']) == color:
                    w = max(cur['xs']) - min(cur['xs']); h = max(cur['ys']) - min(cur['ys'])
                    if w >= minw and h >= minh:
                        out.append((min(cur['xs']), min(cur['ys']), max(cur['xs']), max(cur['ys']), w, h, cur['c'], len(cur['xs'])))
            if val == b'SECTION':
                fh.readline(); sec = fh.readline().strip().decode('latin-1', 'replace').upper()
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

print('层[%s] 色[%s] 命中 %d 个' % (layer, color, len(out)))
out.sort(key=lambda r: (r[0], r[1]))
for i, (x0, y0, x1, y1, w, h, c, n) in enumerate(out):
    print('%3d  色%-3s 点%3d  x[%12.0f,%12.0f] y[%12.0f,%12.0f]  %8.0f x %8.0f' % (i, c, n, x0, x1, y0, y1, w, h))
