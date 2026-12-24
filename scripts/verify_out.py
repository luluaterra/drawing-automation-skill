# -*- coding: utf-8 -*-
"""交付前复核：图层实体数 / 编号与房间名内容 / 有效字高 / handle。
用法: verify_out.py <dxf> <编号图层> <房间名图层>
"""
import sys, io, re, collections, os
from skillcore.input import prepare_dxf_path

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from floor_naming import NUM_PATTERN  # 编号正则单一来源

path = str(prepare_dxf_path(sys.argv[1]).path)
LAY_NUM = sys.argv[2] if len(sys.argv) > 2 else '000_位置编号'
LAY_NAME = sys.argv[3] if len(sys.argv) > 3 else '000_房间名'
NUM = re.compile(NUM_PATTERN)


def dec(b):
    for enc in ('utf-8', 'gbk', 'latin-1'):
        try:
            return b.decode(enc)
        except UnicodeDecodeError:
            continue
    return b.decode('latin-1', 'replace')


# ---------- STYLE 表 ----------
styles = {}
sec = None; pend = False; in_style = False; rec = {}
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
            if rec and in_style and 2 in rec:
                try:
                    styles[dec(rec[2])] = float(rec.get(40, b'0') or 0)
                except ValueError:
                    styles[dec(rec[2])] = 0.0
            rec = {}
            if val == b'SECTION':
                pend = True
            elif val == b'ENDSEC':
                sec = None
            elif val == b'STYLE' and sec == 'TABLES':
                in_style = True
            else:
                in_style = False
            continue
        if pend and code == 2:
            sec = val.decode('latin-1'); pend = False; continue
        if in_style and code in (2, 40):
            rec[code] = val
if rec and in_style and 2 in rec:
    try:
        styles[dec(rec[2])] = float(rec.get(40, b'0') or 0)
    except ValueError:
        styles[dec(rec[2])] = 0.0

# ---------- ENTITIES + HANDSEED ----------
layers = collections.Counter()
ents = []
handseed = None
sec = None; pend = False; cur = None; buf = {}; lay = None
seen_hs = False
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
        if seen_hs and code == 5 and handseed is None:
            handseed = dec(val).strip(); seen_hs = False
        if code == 9 and dec(val) == '$HANDSEED':
            seen_hs = True
        if code == 0:
            if sec == 'ENTITIES' and cur:
                L = dec(lay) if lay else ''
                layers[(L, dec(cur))] += 1
                ents.append((L, dec(cur), dec(buf.get(1, b'') + buf.get(3, b'')).strip(),
                             buf.get(10), buf.get(20), dec(buf.get(7, b'')), buf.get(40),
                             buf.get(5)))
            cur = val; buf = {}; lay = None
            if val == b'SECTION':
                pend = True
            elif val == b'ENDSEC':
                sec = None
            continue
        if pend and code == 2:
            sec = val.decode('latin-1'); pend = False; continue
        if sec != 'ENTITIES':
            continue
        if code == 8:
            lay = val
        elif code == 1:
            buf[1] = buf.get(1, b'') + val
        elif code == 3:
            buf[3] = buf.get(3, b'') + val
        else:
            buf.setdefault(code, val)

print(f'=== {path.split("/")[-1]} ===')
print(f'$HANDSEED = {handseed}')
mx = 0
for e in ents:
    if e[7]:
        try:
            mx = max(mx, int(e[7], 16))
        except ValueError:
            pass
print(f'实体最大 handle = {format(mx, "X")}  → HANDSEED > 最大 handle ? '
      f'{int(handseed, 16) > mx if handseed else "?"}')

print('\n--- 000_ 开头图层实体数 ---')
for (L, T), c in sorted(layers.items()):
    if L.startswith('000_'):
        print(f'  {L:<16s} {T:<12s} {c}')

for LAY, label in ((LAY_NUM, '位置编号'), (LAY_NAME, '房间名')):
    sel = [e for e in ents if e[0] == LAY]
    vals = [e[2] for e in sel if e[2]]
    print(f'\n--- {LAY} ({label}) 实体 {len(sel)} 个, 非空文本 {len(vals)} ---')
    if not vals:
        continue
    uniq = sorted(set(vals))
    print(f'  去重 {len(uniq)} 个   前缀分布 {collections.Counter(v[:2] for v in vals).most_common(12)}')
    dup = [v for v, c in collections.Counter(vals).items() if c > 1]
    print(f'  重复值 {len(dup)} 个: {sorted(dup)[:10]}')
    print(f'  样例 {uniq[:6]} ... {uniq[-4:]}')
    if label == '位置编号':
        bad = [v for v in uniq if not NUM.match(v)]
        print(f'  不符合编号格式的 {len(bad)} 个: {bad[:10]}')
    # 样式与字高
    st = collections.Counter(e[5] for e in sel)
    hh = collections.Counter(e[6] for e in sel)
    print(f'  引用样式 {dict(st)}')
    print(f'  实体字高 40 {dict(hh)}')
    for s in st:
        fx = styles.get(s)
        print(f'   样式[{s}] 固定字高={fx}  → {"★会被顶掉！" if fx else "OK"}')
