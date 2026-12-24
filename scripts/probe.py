# -*- coding: utf-8 -*-
"""列出 DXF ENTITIES 段的图层名（解码后）+ 每层实体类型统计，并附结构摘要。

结构摘要补的是「拿到一张陌生图，第一眼要知道的事」：
块定义数 / 块引用数 / 布局数 / 文字总数 —— 之前这些要另写脚本。

用法: probe.py <dxf> [只列这些层(逗号分隔)]
"""
import sys, io, collections
from skillcore.input import prepare_dxf_path

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')

_source_path = sys.argv[1]
path = str(prepare_dxf_path(_source_path).path)
only = set(sys.argv[2].split(',')) if len(sys.argv) > 2 else None


def dec(b):
    for enc in ('utf-8', 'gbk', 'latin-1'):
        try:
            return b.decode(enc)
        except UnicodeDecodeError:
            continue
    return b.decode('latin-1', 'replace')


lay_types = collections.defaultdict(collections.Counter)
blocks = set()
layouts = []
blk_pending = False
type_total = collections.Counter()

with open(path, 'rb') as fh:
    sec = None; pend = False; cur = None; lay = None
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
            if sec == 'ENTITIES' and cur and lay is not None:
                lay_types[lay][dec(cur)] += 1
                type_total[dec(cur)] += 1
            cur = val
            lay = None
            blk_pending = (val == b'BLOCK' and sec == 'BLOCKS')
            if val == b'SECTION':
                pend = True
            elif val == b'ENDSEC':
                sec = None
            elif val == b'LAYOUT' and sec == 'OBJECTS':
                cur = b'LAYOUT'
            continue
        if pend and code == 2:
            sec = val.decode('latin-1'); pend = False; continue
        if sec == 'BLOCKS':
            if code == 2 and blk_pending:
                blocks.add(dec(val.strip()))
                blk_pending = False
            continue
        if sec == 'OBJECTS':
            if cur == b'LAYOUT' and code == 1:
                name = dec(val.strip())
                if name and name not in layouts:
                    layouts.append(name)
            continue
        if sec != 'ENTITIES':
            continue
        if code == 8:
            lay = val

print(f'{_source_path}\nENTITIES 段图层共 {len(lay_types)} 个:')
for l, c in sorted(lay_types.items(), key=lambda kv: -sum(kv[1].values())):
    name = dec(l)
    if only and name not in only:
        continue
    tot = sum(c.values())
    print(f'  {name:<22s} 实体 {tot:7d}  类型 {dict(c.most_common(6))}')

ntext = sum(type_total[k] for k in ('TEXT', 'MTEXT', 'ATTRIB'))
print('\n结构摘要:')
print('  块定义 %d 个 ｜ 块引用 INSERT %d 个 ｜ 布局 %d 个'
      % (len(blocks), type_total.get('INSERT', 0), len(layouts)))
print('  文字 TEXT %d ／ MTEXT %d ／ ATTRIB %d ｜ 合计 %d'
      % (type_total.get('TEXT', 0), type_total.get('MTEXT', 0),
         type_total.get('ATTRIB', 0), ntext))
if type_total.get('ACAD_PROXY_ENTITY'):
    proxy_layers = sorted({dec(l) for l, c in lay_types.items() if c.get('ACAD_PROXY_ENTITY')})
    print('  天正对象 ACAD_PROXY_ENTITY %d 个（%d 层，如 %s）'
          % (type_total['ACAD_PROXY_ENTITY'], len(proxy_layers),
             '、'.join(proxy_layers[:5])))
    print('    ⚠️ 原始天正图里这类对象常没有代理图形 —— 普通 CAD 看不到形状，'
          '要用 clean_plan.py 前先在天正里「分解对象」')
print('  实体总计 %d ｜ 类型: %s'
      % (sum(type_total.values()),
         ', '.join('%s=%d' % kv for kv in type_total.most_common(8))))
if blocks:
    sample = '、'.join(sorted(blocks)[:6])
    print('  块定义示例: %s%s' % (sample, ' …' if len(blocks) > 6 else ''))
if layouts:
    print('  布局: %s' % '、'.join(layouts[:8]))
