# -*- coding: utf-8 -*-
"""读 base64 编码的 xlsx 文本：base64 文本 -> BytesIO -> openpyxl。
用法：rd_b64_xlsx.py <b64txt> [sheet名] [最大行]"""
import io, sys, base64
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')
import openpyxl

b64 = open(sys.argv[1], 'rb').read()
wb = openpyxl.load_workbook(io.BytesIO(base64.b64decode(b64)), data_only=True)
print('sheets:', wb.sheetnames)
name = sys.argv[2] if len(sys.argv) > 2 else wb.sheetnames[0]
ws = wb[name]
maxn = int(sys.argv[3]) if len(sys.argv) > 3 else 15
print('sheet=%s  %d 行 x %d 列' % (name, ws.max_row, ws.max_column))
for r in ws.iter_rows(min_row=1, max_row=min(maxn, ws.max_row), values_only=True):
    print([('' if v is None else str(v))[:24] for v in r])
