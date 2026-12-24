# -*- coding: utf-8 -*-
"""找大尺寸 LWPOLYLINE（候选楼层轮廓框）：按 (图层,色) 汇总，列出尺寸。
用法: find_big_poly.py <dxf> [最小宽度mm]
"""
import sys, io, collections
from skillcore.input import prepare_dxf_path
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')
path = str(prepare_dxf_path(sys.argv[1]).path)
MINW = float(sys.argv[2]) if len(sys.argv) > 2 else 50000.0

def dec(b):
    for enc in ('utf-8', 'gbk', 'latin-1'):
        try: return b.decode(enc)
        except UnicodeDecodeError: continue
    return b.decode('latin-1', 'replace')

sec = None; cur = None
groups = collections.defaultdict(list)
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
            if cur and cur['t'] == b'LWPOLYLINE' and cur['xs'] and cur['ys']:
                w = max(cur['xs']) - min(cur['xs']); h = max(cur['ys']) - min(cur['ys'])
                if w >= MINW or h >= MINW:
                    groups[(cur['l'], cur['c'], round(w), round(h))].append(
                        (round(min(cur['xs'])), round(min(cur['ys']))))
            if val == b'SECTION':
                fh.readline(); sec = fh.readline().strip().decode('latin-1', 'replace').upper()
            elif val == b'ENDSEC':
                sec = None
            cur = {'t': val, 'l': '', 'c': '', 'xs': [], 'ys': []}
            continue
        if sec != 'ENTITIES' or cur is None: continue
        if code == 8: cur['l'] = dec(val.strip())
        elif code == 62:
            try: cur['c'] = int(val)
            except ValueError: pass
        elif code == 10:
            try: cur['xs'].append(float(val))
            except ValueError: pass
        elif code == 20:
            try: cur['ys'].append(float(val))
            except ValueError: pass

print('大 LWPOLYLINE（宽或高 >= %d mm）：' % MINW)
print('%-22s %5s %10s %10s %5s' % ('图层', '色', '宽', '高', '个数'))
for k in sorted(groups, key=lambda k: -k[2] * k[3]):
    l, c, w, h = k
    print('%-22s %5s %10d %10d %5d   min=(%d,%d)' % (l[:22], c, w, h, len(groups[k]),
          groups[k][0][0], groups[k][0][1]))
