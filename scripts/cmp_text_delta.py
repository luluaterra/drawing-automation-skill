# -*- coding: utf-8 -*-
"""用「同名文字」配准两图的平移量 Δ（流式读，省内存）。
用法: cmp_text_delta.py <A.dxf> <B.dxf> <层A> <层B> [最短长度]
"""
import sys, io, math, collections
from skillcore.input import prepare_dxf_path
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')

A, B, LA, LB = str(prepare_dxf_path(sys.argv[1]).path), str(prepare_dxf_path(sys.argv[2]).path), sys.argv[3], sys.argv[4]
MINLEN = int(sys.argv[5]) if len(sys.argv) > 5 else 4
CN = __import__('re').compile('[\u4e00-\u9fff]')

def dec(b):
    for enc in ('utf-8', 'gbk', 'latin-1'):
        try: return b.decode(enc)
        except UnicodeDecodeError: continue
    return b.decode('latin-1', 'replace')

def read(path, layer):
    out = []
    sec = None; cur = None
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
                if cur and cur['l'] == layer and cur['t'] and cur['x'] is not None:
                    t = cur['t'].strip()
                    if len(t) >= MINLEN and CN.search(t):
                        out.append((t, cur['x'], cur['y']))
                if val == b'SECTION':
                    fh.readline(); sec = fh.readline().strip().decode('latin-1', 'replace').upper()
                elif val == b'ENDSEC':
                    sec = None
                cur = {'l': '', 't': '', 'x': None, 'y': None}
                continue
            if sec != 'ENTITIES' or cur is None: continue
            if code == 8: cur['l'] = dec(val.strip())
            elif code == 1: cur['t'] += dec(val)
            elif code == 10:
                try: cur['x'] = float(val)
                except ValueError: pass
            elif code == 20:
                try: cur['y'] = float(val)
                except ValueError: pass
    return out

a = read(A, LA); b = read(B, LB)
print('A %s 层[%s]: %d 条   B %s 层[%s]: %d 条' % (A.split('/')[-1], LA, len(a), B.split('/')[-1], LB, len(b)))
if not a or not b: sys.exit()
idx = collections.defaultdict(list)
for t, x, y in b: idx[t].append((x, y))
votes = collections.Counter()
for t, x, y in a:
    cand = idx.get(t)
    if not cand: continue
    best = min(cand, key=lambda p: math.hypot(p[0]-x, p[1]-y))
    votes[(round(best[0]-x), round(best[1]-y))] += 1
print('Δ 投票 top6:')
for d, c in votes.most_common(6):
    print('   Δ=(%8d,%9d)  票 %d' % (d[0], d[1], c))
