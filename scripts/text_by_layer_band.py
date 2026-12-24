# -*- coding: utf-8 -*-
"""扫 DXF ENTITIES 段全部文字实体，按 (图层) 汇总、按 y 带(楼层)汇总中文。
正确实现：TEXT 的组码 1 在 10/20 之后 -> 必须在下一个 code 0 或段末 flush。
用法: text_by_layer_band.py <dxf> [只统计这些层(逗号分隔,可选)] [x带细分层(逗号分隔,可选)]
"""
import sys, io, re, collections, os
from skillcore.input import prepare_dxf_path

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from floor_naming import NUM_PATTERN  # 编号正则单一来源

path = str(prepare_dxf_path(sys.argv[1]).path)
only = set(sys.argv[2].split(',')) if len(sys.argv) > 2 else None
_bt = sys.argv[3] if len(sys.argv) > 3 else 'PUB_TEXT'
BAND_TARGETS = tuple([None] + [t.strip() for t in _bt.split(',') if t.strip()])

with open(path, 'rb') as f:
    lines = [l.rstrip('\r') for l in f.read().decode('latin-1').split('\n')]

# 定位 ENTITIES 段
a = b = None
i = 0
while i < len(lines) - 3:
    if lines[i].strip() == '0' and lines[i + 1].strip() == 'SECTION' and lines[i + 3].strip().upper() == 'ENTITIES':
        a = i
    elif a is not None and lines[i].strip() == '0' and lines[i + 1].strip() == 'ENDSEC':
        b = i
        break
    i += 1
print(f'ENTITIES 段 行 {a}~{b}')

TEXTY = {'TEXT', 'MTEXT', 'ATTRIB', 'ATTDEF'}
ents = []
cur = None
k = a
while k + 1 < b:
    code, val = lines[k].strip(), lines[k + 1]
    if code == '0':
        if cur:
            ents.append(cur)
        cur = {'type': val.strip(), 'code1': [], 'code3': [], 'layer': '', 'x': None, 'y': None}
    elif cur is not None:
        if code == '8':
            cur['layer'] = val.strip()
        elif code == '1':
            cur['code1'].append(val)
        elif code == '3':
            cur['code3'].append(val)
        elif code == '10':
            try:
                cur['x'] = float(val)
            except Exception:
                pass
        elif code == '20':
            try:
                cur['y'] = float(val)
            except Exception:
                pass
    k += 2
if cur:
    ents.append(cur)

def dec(s):
    """DXF 文本可能是 UTF-8 字节被 latin-1 解读"""
    try:
        return s.encode('latin-1').decode('utf-8')
    except Exception:
        return s

cjk = re.compile('[\u4e00-\u9fff]')
six = re.compile(NUM_PATTERN)

by_layer = collections.Counter()
cn_by_layer = collections.Counter()
num_by_layer = collections.Counter()
rows = []
for e in ents:
    if e['type'] not in TEXTY:
        continue
    t = dec(''.join(e['code1']) + ''.join(e['code3']))
    if not t.strip():
        continue
    by_layer[e['layer']] += 1
    if cjk.search(t):
        cn_by_layer[e['layer']] += 1
    if six.match(t.strip()):
        num_by_layer[e['layer']] += 1
    rows.append((e['layer'], t, e['x'], e['y']))

print('\n=== 按图层：文字总数 / 含中文数 / 六位编号数（只列有中文或有编号的层）===')
layers = set(cn_by_layer) | set(num_by_layer)
for L in sorted(layers, key=lambda x: -by_layer[x]):
    print(f'  {L:24s} 文字 {by_layer[L]:6d}  中文 {cn_by_layer[L]:6d}  编号 {num_by_layer[L]:6d}')

print('\n=== 全部图层文字数 top25 ===')
for L, c in by_layer.most_common(25):
    print(f'  {c:7d}  {L}')

# 按 x 带分区（每层平面横向排开）
print('\n=== 按 x 带（宽 50000）分区统计：全部文字 / 中文 / 编号 ===')
if rows:
    xs = [r[2] for r in rows if r[2] is not None]
    print(f'  文字 x 范围 {min(xs):.0f} ~ {max(xs):.0f}')
    for target in BAND_TARGETS:
        sub = [r for r in rows if r[2] is not None and (target is None or r[0] == target)]
        if not sub:
            continue
        band = collections.defaultdict(lambda: [0, 0, 0])
        for L, t, x, y in sub:
            key = int(x // 50000) * 50000
            band[key][0] += 1
            if cjk.search(t):
                band[key][1] += 1
            if six.match(t.strip()):
                band[key][2] += 1
        print(f'\n  -- {target or "全部层"}：x 带 -> 文字/中文/编号')
        for x0 in sorted(band):
            c, cn, nm = band[x0]
            flag = '  <<< 有编号' if nm else ''
            print(f'   x {x0:>10d} ~ {x0+50000:<10d}  {c:6d} / {cn:6d} / {nm:5d}{flag}')

# PUB_TEXT 中文样例
print('\n=== PUB_TEXT 中文样例（前 40 条，带坐标）===')
n = 0
for L, t, x, y in rows:
    if L == 'PUB_TEXT' and cjk.search(t):
        print(f'   ({x:>10.0f},{y:>10.0f})  {t.strip()[:40]}')
        n += 1
        if n >= 40:
            break
