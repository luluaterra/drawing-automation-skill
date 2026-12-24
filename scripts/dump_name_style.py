# -*- coding: utf-8 -*-
"""按样式 dump 指定图层 TEXT 的 (文本, x, y)，用于排查混入的非房间名内容。
用法: dump_name_style.py <dxf> <layer>
"""
import sys, io, collections
from skillcore.input import prepare_dxf_path
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')

path = str(prepare_dxf_path(sys.argv[1]).path)
LAY = sys.argv[2]

def dec(b):
    for enc in ('utf-8', 'gbk', 'latin-1'):
        try:
            return b.decode(enc)
        except UnicodeDecodeError:
            continue
    return b.decode('latin-1', 'replace')

sec = None
recs = []
cur = {}
with open(path, 'rb') as fh:
    while True:
        cl = fh.readline()
        if not cl: break
        vl = fh.readline()
        if not vl: break
        try:
            code = int(cl.strip())
        except ValueError:
            continue
        val = vl.rstrip(b'\r\n')
        if code == 0:
            if cur.get('type') == b'TEXT' and cur.get('layer') == LAY.encode('utf-8'):
                recs.append(cur)
            t = val
            cur = {'type': t}
        elif code == 8:
            cur['layer'] = val
        elif code == 1:
            cur['text'] = dec(val)
        elif code == 7:
            cur['style'] = dec(val)
        elif code == 10:
            try: cur['x'] = float(val)
            except ValueError: pass
        elif code == 20:
            try: cur['y'] = float(val)
            except ValueError: pass
    if cur.get('type') == b'TEXT' and cur.get('layer') == LAY.encode('utf-8'):
        recs.append(cur)

print("图层 %s TEXT 共 %d 个" % (LAY, len(recs)))
by = collections.defaultdict(list)
for r in recs:
    by[r.get('style', '')].append(r)
for st in sorted(by, key=lambda k: -len(by[k])):
    lst = by[st]
    print("\n=== 样式 [%s] : %d 个 ===" % (st, len(lst)))
    seen = set()
    for r in lst:
        t = (r.get('text') or '').strip()
        if t in seen: continue
        seen.add(t)
        print("   %-22s  x=%-12.0f y=%-12.0f" % (t[:22], r.get('x', 0), r.get('y', 0)))
