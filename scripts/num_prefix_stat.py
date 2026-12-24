# -*- coding: utf-8 -*-
"""统计某层 TEXT 编号的「前缀分布」与重复项，并可按框图层分桶。
用法: num_prefix_stat.py <dxf> <编号图层> [框图层 框色]
"""
import sys, io, re, collections, os
from skillcore.input import prepare_dxf_path
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from floor_naming import NUM_RE  # 编号正则单一来源
path, numlayer = str(prepare_dxf_path(sys.argv[1]).path), sys.argv[2]
flayer = sys.argv[3] if len(sys.argv) > 3 else None
fcolor = sys.argv[4] if len(sys.argv) > 4 else 'any'


def dec(b):
    for enc in ('utf-8', 'gbk', 'latin-1'):
        try:
            return b.decode(enc)
        except UnicodeDecodeError:
            continue
    return b.decode('latin-1', 'replace')


sec = None
cur = None
nums = []
boxes = []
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
            if cur:
                if cur['t'] == b'TEXT' and cur['l'] == numlayer and cur['x'] is not None:
                    nums.append((cur['txt'].strip(), cur['x'], cur['y']))
                elif flayer and cur['t'] == b'LWPOLYLINE' and cur['l'] == flayer and cur['xs']:
                    if fcolor == 'any' or str(cur['c']) == fcolor:
                        w = max(cur['xs']) - min(cur['xs']); h = max(cur['ys']) - min(cur['ys'])
                        if w >= 20000 or h >= 20000:
                            boxes.append((min(cur['xs']), min(cur['ys']), max(cur['xs']), max(cur['ys'])))
            if val == b'SECTION':
                fh.readline(); sec = fh.readline().strip().decode('latin-1', 'replace').upper()
            elif val == b'ENDSEC':
                sec = None
            cur = {'t': val, 'l': '', 'c': '', 'xs': [], 'ys': [], 'x': None, 'y': None, 'txt': ''}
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
                if cur['t'] == b'TEXT':
                    cur['x'] = float(val)
                else:
                    cur['xs'].append(float(val))
            except ValueError:
                pass
        elif code == 20:
            try:
                if cur['t'] == b'TEXT':
                    cur['y'] = float(val)
                else:
                    cur['ys'].append(float(val))
            except ValueError:
                pass
        elif code == 1:
            cur['txt'] += dec(val)

print('层[%s] 编号总数 %d' % (numlayer, len(nums)))
pref = collections.Counter()
for t, x, y in nums:
    if NUM_RE.match(t):
        pref[t[:2]] += 1
    else:
        pref['??' + t] += 1
for k in sorted(pref):
    print('   前缀 %-4s : %d' % (k, pref[k]))
dup = [t for t, c in collections.Counter(t for t, _, _ in nums).items() if c > 1]
print('重复编号 %d 个: %s' % (len(dup), dup))

if boxes:
    boxes.sort(key=lambda b: b[0])
    print('按框分桶（框 %d 个）:' % len(boxes))
    for i, (x0, y0, x1, y1) in enumerate(boxes):
        c = collections.Counter()
        n = 0
        for t, x, y in nums:
            if x0 <= x <= x1 and y0 <= y <= y1:
                n += 1
                c[t[:2]] += 1
        print('   框%d  (%d,%d)-(%d,%d) 共%d: %s' % (i, x0, y0, x1, y1, n, dict(sorted(c.items()))))
