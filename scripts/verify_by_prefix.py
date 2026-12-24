# -*- coding: utf-8 -*-
"""按「编号前缀 = 楼层」精确核对图纸编号 <-> 平台空间列表（不依赖 x 分区，流式读，省内存）。
用法: verify_by_prefix.py <b64txt> <dxf> <楼栋> [层列表(逗号)|ALL] [--exact]
  <b64txt>  = xlsx 的 base64 文本文件
  <楼栋>    = 平台「楼栋」列的匹配值；默认子串匹配，--exact 时要求完全相等（去空格后）
  <层列表>  = 只统计这些图层里的编号，默认 ALL（全图层）
⚠️ 子串匹配会过宽：平台里「门诊医技综合楼、2号病房楼」会被「病房楼」命中。
   查清平台全部楼栋名后，用完整名 + --exact 最稳（先跑 space_summary.py 看全部楼栋名）。
⚠️ 判楼层只看「编号前缀」，绝不用 x 分区（x 分区会把 x 跨度大的层切走 → 误报缺号）。
"""
import io, sys, base64, re, collections, os
from skillcore.input import prepare_dxf_path
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from floor_naming import NUM_PATTERN  # 编号正则单一来源
import openpyxl

_argv = sys.argv[1:]
_opts, _pos, _i = {}, [], 0
while _i < len(_argv):
    a = _argv[_i]
    if a.startswith('--'):
        k = a[2:]
        if k in ('exact',):
            _opts[k] = True
            _i += 1
        else:
            _opts[k] = _argv[_i + 1] if _i + 1 < len(_argv) else ''
            _i += 2
    else:
        _pos.append(a)
        _i += 1

b64txt, dxfpath, bldg = _pos[0], str(prepare_dxf_path(_pos[1]).path), _pos[2]
layers = _pos[3] if len(_pos) > 3 else 'ALL'
LAY = None if layers == 'ALL' else set(layers.split(','))
EXACT = bool(_opts.get('exact'))


def bldg_match(v):
    v = str(v or '').strip()
    return v == bldg.strip() if EXACT else (bldg in v)


wb = openpyxl.load_workbook(io.BytesIO(base64.b64decode(open(b64txt, 'rb').read())), data_only=True)
ws = wb['空间列表']
it = ws.iter_rows(min_row=1, values_only=True)
hdr = [str(v) if v is not None else '' for v in next(it)]
idx = {n: i for i, n in enumerate(hdr)}
plat = collections.defaultdict(dict)
for r in it:
    if bldg_match(r[idx['楼栋']]):
        f = str(r[idx['楼层']]).strip()
        plat[f][str(r[idx['位置编号']] or '').strip()] = str(r[idx['位置名称']] or '').strip()
if not plat:
    sys.exit('平台侧没有匹配到楼栋 [%s]（--exact=%s）→ 检查楼栋名' % (bldg, EXACT))


def dec(b):
    if isinstance(b, str):
        b = b.encode('latin-1')
    for enc in ('utf-8', 'gbk', 'latin-1'):
        try:
            return b.decode(enc)
        except UnicodeDecodeError:
            continue
    return b.decode('latin-1', 'replace')


NUM = re.compile(NUM_PATTERN)
figs = []
sec = None
cur = None
with open(dxfpath, 'rb') as fh:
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
            if cur and cur['x'] is not None:
                t = dec(b''.join(cur['c1']) + b''.join(cur['c3'])).strip()
                if NUM.match(t) and (LAY is None or cur['l'] in LAY):
                    figs.append(t)
            if val == b'SECTION':
                fh.readline()
                sec = fh.readline().strip().decode('latin-1', 'replace').upper()
            elif val == b'ENDSEC':
                sec = None
            cur = {'l': '', 'c1': [], 'c3': [], 'x': None, 'y': None}
            continue
        if sec != 'ENTITIES' or cur is None:
            continue
        if code == 8:
            cur['l'] = dec(val.strip())
        elif code == 1:
            cur['c1'].append(val)
        elif code == 3:
            cur['c3'].append(val)
        elif code == 10:
            try:
                cur['x'] = float(val)
            except ValueError:
                pass
        elif code == 20:
            try:
                cur['y'] = float(val)
            except ValueError:
                pass


def norm(s):
    if re.match(r'^\d{6}$', s) and s[:2] == '10':
        return '01' + s[2:]
    return s


def pre(s):
    return s[:2].upper()


fig_set = collections.Counter(norm(t) for t in figs)
fig_by = collections.defaultdict(set)
for t in figs:
    fig_by[pre(norm(t))].add(norm(t))
print('图纸编号 %d 条（去重 %d，层=%s）' % (len(figs), len(fig_set), layers))


def plat_pre(f):
    f = f.strip().upper()
    m = re.match(r'^-(\d+)F', f)          # 平台地下层写 -1F / -2F，图纸写 B1 / B2
    if m:
        return 'B' + m.group(1)
    if f.startswith('B'):
        return f[:2]
    m = re.match(r'^(\d+)', f)
    return ('%02d' % int(m.group(1))) if m else f


print('')
print('%-8s %6s %6s %6s   %s' % ('前缀', '平台', '图纸', '差', '说明'))
allmiss, allmore = [], []
for f in sorted(plat, key=lambda x: (x.upper().startswith('B'), x)):
    p = plat_pre(f)
    pset = set(plat[f])
    fset = fig_by.get(p, set())
    miss = pset - fset
    more = fset - pset
    tag = []
    if miss:
        tag.append('缺%d' % len(miss))
        allmiss += [(f, v, plat[f][v]) for v in sorted(miss)]
    if more:
        tag.append('多%d' % len(more))
        allmore += [(f, v) for v in sorted(more)]
    dup = [t for t, c in fig_set.items() if pre(t) == p and c > 1]
    if dup:
        tag.append('重复%d' % len(dup))
    print('%-8s %6d %6d %6d   %s' % (p, len(pset), len(fset), len(fset) - len(pset), ' '.join(tag)))
print('')
print('合计：平台 %d / 图纸 %d' % (sum(len(v) for v in plat.values()), len(fig_set)))

# ★ 图纸上有、但平台里「整个楼层前缀」都不存在的 —— 上面按 plat 遍历会静默漏掉这些，
#   曾因此把一整层 27 个编号当成不存在（连廊 04F 实测）。
plat_prefs = {plat_pre(f) for f in plat}
orphan = {p: v for p, v in fig_by.items() if p not in plat_prefs}
if orphan:
    print('')
    print('★★ 图纸有、平台里完全没有的「整层前缀」%d 个（共 %d 个编号）：'
          % (len(orphan), sum(len(v) for v in orphan.values())))
    for p in sorted(orphan):
        print('   %-6s 共 %3d 个: %s' % (p, len(orphan[p]), sorted(orphan[p])[:14]))

if allmiss:
    print('')
    print('★ 平台有、图纸无 %d 个：' % len(allmiss))
    for f, v, nm in allmiss:
        print('   %-6s %-8s %s' % (f, v, nm))
if allmore:
    print('')
    print('★ 图纸有、平台无 %d 个：' % len(allmore))
    for f, v in allmore:
        print('   %-6s %-8s' % (f, v))
