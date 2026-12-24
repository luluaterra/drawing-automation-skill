# -*- coding: utf-8 -*-
"""汇总平台空间列表：按 楼栋 / 楼层 统计空间数，并给出 位置编号、房间号 样例。
用法：space_summary.py <b64txt> [楼栋关键词]"""
import io, sys, base64, re
from collections import defaultdict, Counter
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')
import openpyxl

wb = openpyxl.load_workbook(io.BytesIO(base64.b64decode(open(sys.argv[1], 'rb').read())), data_only=True)
ws = wb['空间列表']
hdr = [c.value for c in ws[1]]
idx = {h: i for i, h in enumerate(hdr)}
kw = sys.argv[2] if len(sys.argv) > 2 else None

agg = defaultdict(list)
for r in ws.iter_rows(min_row=2, values_only=True):
    bld = str(r[idx['楼栋']] or '')
    if kw and kw not in bld:
        continue
    fl = str(r[idx['楼层']] or '')
    agg[(bld, fl)].append(r)

print('楼栋 / 楼层 汇总：')
for k in sorted(agg):
    lst = agg[k]
    nums = [str(r[idx['位置编号']] or '') for r in lst]
    nums = [n for n in nums if n]
    pats = Counter(re.sub(r'\d', '#', n) for n in nums)
    rms = [str(r[idx['房间号']] or '') for r in lst]
    rms = [x for x in rms if x]
    print('  %-22s %-5s %4d 个空间  位置编号样式=%s' % (k[0], k[1], len(lst), pats.most_common(3)))
    print('       位置编号样例 %s' % sorted(nums)[:8])
    if rms:
        print('       房间号样例   %s' % sorted(set(rms))[:8])
