# -*- coding: utf-8 -*-
"""为每个房间编号找最近的房间名文字，并记录房间名文字自身的坐标（供注入时定位源实体）。
用法: extract_roomname.py <dxf> <编号图层|ALL> <候选层(逗号分隔)> [最大距离mm] [输出csv]
                       [--badname 词1,词2] [--badname-file 每行一个词的txt] [--no-default-badname]
                       [--wall-layers WALL,CURTWALL] [--wall-tol 100] [--wall-arc-seg 8]
                       [--wall-max-len 200000] [--unused-csv 未采用清单.csv]
                       [--space-csv 空间列表.csv | --space-b64 sp.b64] [--space-sheet 空间列表]
                       --building "1号病房楼"
输出: 编号,编号x,编号y,房间名,距离,来源层,房名x,房名y[,原最近邻房名]

★ 「最近邻」默认口径不变：编号 10000mm 内最近的一条候选层文字。
  但它是**只看距离、不判归属**的 —— 编号贴墙时，隔壁房间的名字可能更近，
  于是**错配**产生且不会进「未找到」清单（命中率只统计漏配，不统计错配）。

★ 加 --wall-layers 开启「穿墙校验」（可选加严步骤，默认关闭）：
  编号→候选文字的连线若**穿过墙线**，该候选视为不可达（不是同一个房间），跳过取次近。
  贴墙编号用 --wall-tol 放宽起点（编号常压在墙上）。默认 100mm —— 实测容差给太宽
  （如 400mm）会让**小房间（管井/楼梯/前室）**自己的墙被跳过、错配救不回来。
  开启后输出 CSV 末尾多一列「原最近邻房名」，便于逐条看出被修正/被放弃的项。
  前置：源图要有墙图层，且墙必须是**可读线段**（天正代理对象 ACAD_PROXY_ENTITY 读不到几何）。
  实测某项目：病房楼 WALL 8171/8203 可读、国际楼 17716/17815、连廊 7556/7621；
  急诊急救中心平面图 WALL 里 2700/4638 是代理对象 → 该图墙校验会漏墙。
  ★ 层名大小写不敏感、且中文层名可用；**一个实体都没匹配上时会告警**（不静默生效）。
  ★ 「主动留空」（无候选 / 全部穿墙）可用 --unused-csv 落一份完整清单交人工核对。

★ 加 --space-csv / --space-b64 + --building 开启「平台表优先」（可选，默认关闭）：
  房名**以平台权威空间列表为准**，图上文字只用来定位落点、并在平台表没有该编号时兜底。
  为什么：图上文字「最近邻 + 穿墙」最好也只到 ~45% 正确（小房间的编号会抓到隔壁大房间的名字），
  而平台表的「位置编号 → 位置名称」是权威源 —— 实测病房楼 383 条可判编号里，
  平台表能覆盖的编号房名可做到**与平台完全一致**。
  ★ 位置编号**跨楼栋重号** → 必须用 --building 指定楼栋（如「1号病房楼」）。
  ★ base64 表格：先由外部工具把 xlsx 转为 base64 文本，再用 `--space-b64 sp.b64`。
  ★ 名称一律用平台写法（图上写法会被覆盖，数量会在报告里列出）；落点优先用图上房名位置。
"""
import sys, io, math, re, csv, collections, os
from skillcore.input import prepare_dxf_path
from skillcore.paths import UnsafeOutputError, assert_distinct_paths

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from floor_naming import NUM_PATTERN  # 编号正则单一来源

# ---- 参数：位置参数 + 可选开关 ----
_argv = sys.argv[1:]
_opts, _pos, _i = {}, [], 0
while _i < len(_argv):
    a = _argv[_i]
    if a.startswith('--'):
        k = a[2:]
        if k in ('no-default-badname',):
            _opts[k] = True
            _i += 1
        else:
            _opts[k] = _argv[_i + 1] if _i + 1 < len(_argv) else ''
            _i += 2
    else:
        _pos.append(a)
        _i += 1

path = str(prepare_dxf_path(_pos[0]).path) if len(_pos) > 0 else None
numlayer = _pos[1] if len(_pos) > 1 else 'ALL'
cand_layers = set((_pos[2] if len(_pos) > 2 else 'PUB_TEXT').split(','))
RMAX = float(_pos[3]) if len(_pos) > 3 else 10000.0
outcsv = _pos[4] if len(_pos) > 4 else None
if not path:
    sys.exit(__doc__)
    for _output in (outcsv, _opts.get('unused-csv')):
        if _output:
            try:
                assert_distinct_paths([_pos[0]], _output)
            except UnsafeOutputError as exc:
                sys.exit(f'[X] {exc}')

# ★ 穿墙校验（可选）：给了墙图层才启用；不给则行为与旧版逐字节一致
#   ★★ 层名按「**解码后 + 大小写不敏感**」比较：
#     DXF 里中文层名是 UTF-8 字节（本文件按 latin-1 读入），拿原始串去比会**静默比不上**。
#     实测踩过：`--wall-layers 人防墙体`（该层 250 条 LINE）报「0 个实体 → 0 段墙线」，不报错也不提示。
WALL_LAYERS = {w.strip().upper() for w in _opts.get('wall-layers', '').split(',') if w.strip()}
WALL_TOL = float(_opts.get('wall-tol', 100) or 100)      # 编号端跳过长度（编号压在墙上时放宽）
ARC_SEG = int(_opts.get('wall-arc-seg', 8) or 8)         # 弧线墙按折线近似的段数
WALL_MAXLEN = float(_opts.get('wall-max-len', 200000) or 0)  # 单段上限(mm，0=不限)：防拉飞实体把网格铺爆

with open(path, 'rb') as fh:
    lines = [l.rstrip('\r') for l in fh.read().decode('latin-1').split('\n')]
a = b = None; i = 0
while i < len(lines) - 3:
    if lines[i].strip() == '0' and lines[i + 1].strip() == 'SECTION' and lines[i + 3].strip().upper() == 'ENTITIES':
        a = i
    elif a is not None and lines[i].strip() == '0' and lines[i + 1].strip() == 'ENDSEC':
        b = i; break
    i += 1

def dec(s):
    try: return s.encode('latin-1').decode('utf-8')
    except Exception: return s

# ★ 天正标注样式：_TCH_DIM(尺寸/说明)、_TCH_LABEL(标签) 里装的是
#   「装饰线/圆心/分水线/女儿墙顶/按两床留设备带/内墙变形缝/集水坑/变更范围」这类
#   标注文字，不是房间名 —— 必须按样式排除。
BAD_STYLE = {'_TCH_DIM', '_TCH_LABEL'}

# ---- 墙线段收集（只在给了 --wall-layers 时用到）----
SEGS = []                        # [x1,y1,x2,y2]
WTYPES = collections.Counter()   # 未参与校验的墙实体类型（登记，不静默丢）
WALL_HIT = collections.Counter() # 实际匹配到的墙层 → 实体数（用于「0 匹配」告警）
WALL_LONG = collections.Counter()# 因超长被丢弃的墙线（登记，不静默丢）
CELL = 5000.0                    # 均匀网格边长（mm）：加速「这条连线穿墙了吗」
GRID = {}

def norm_layer(s):
    """层名归一：先解码（中文层名是 UTF-8 字节），再去空白、转大写（DXF 层名大小写不敏感）。"""
    return dec(s).strip().upper()

def add_seg(x1, y1, x2, y2):
    L = math.hypot(x2 - x1, y2 - y1)
    if WALL_MAXLEN and L > WALL_MAXLEN:
        WALL_LONG['超长墙线'] += 1           # 拉飞实体：不入索引，只登记
        return
    si = len(SEGS)
    SEGS.append((x1, y1, x2, y2))
    for gx in range(int(math.floor(min(x1, x2) / CELL)), int(math.floor(max(x1, x2) / CELL)) + 1):
        for gy in range(int(math.floor(min(y1, y2) / CELL)), int(math.floor(max(y1, y2) / CELL)) + 1):
            GRID.setdefault((gx, gy), []).append(si)

def wall_blocked(ax, ay, bx, by):
    """编号(ax,ay)→文字(bx,by)的连线是否穿过任一段墙线（编号端跳过 WALL_TOL）。"""
    if not SEGS:
        return False
    seen = set()
    for gx in range(int(math.floor(min(ax, bx) / CELL)), int(math.floor(max(ax, bx) / CELL)) + 1):
        for gy in range(int(math.floor(min(ay, by) / CELL)), int(math.floor(max(ay, by) / CELL)) + 1):
            for si in GRID.get((gx, gy), ()):
                if si in seen:
                    continue
                seen.add(si)
                x1, y1, x2, y2 = SEGS[si]
                r1x, r1y = bx - ax, by - ay
                r2x, r2y = x2 - x1, y2 - y1
                den = r1x * r2y - r1y * r2x
                if abs(den) < 1e-9:
                    continue
                t = ((x1 - ax) * r2y - (y1 - ay) * r2x) / den
                u = ((x1 - ax) * r1y - (y1 - ay) * r1x) / den
                L = math.hypot(r1x, r1y)
                if L > 0 and (WALL_TOL / L) < t < 1 - 1e-9 and 1e-9 < u < 1 - 1e-9:
                    return True
    return False

cur = None; texts = []; nwallent = 0
k = a
while k + 1 < b:
    code, val = lines[k].strip(), lines[k + 1]
    if code == '0':
        if cur is not None:
            # ---- 文字 ----
            if cur['x'] is not None:
                t = dec(''.join(cur['c1']) + ''.join(cur['c3'])).strip()
                if t and cur['st'] not in BAD_STYLE:
                    texts.append((dec(cur['l']), t, cur['x'], cur['y']))
            # ---- 墙线（仅当给了墙图层）----
            if WALL_LAYERS and norm_layer(cur['l']) in WALL_LAYERS:
                ty = cur['t'].upper()
                nwallent += 1
                WALL_HIT[dec(cur['l'])] += 1
                if ty == 'LINE' and cur['x'] is not None and cur['x2'] is not None:
                    add_seg(cur['x'], cur['y'], cur['x2'], cur['y2'])
                elif ty == 'LWPOLYLINE' and len(cur['p10']) >= 2:
                    pts = list(zip(cur['p10'], cur['p20']))
                    for j in range(len(pts) - 1):
                        add_seg(pts[j][0], pts[j][1], pts[j + 1][0], pts[j + 1][1])
                    if cur['closed'] and len(pts) > 2:
                        add_seg(pts[-1][0], pts[-1][1], pts[0][0], pts[0][1])
                elif ty == 'ARC' and cur['r'] and cur['a1'] is not None and cur['a2'] is not None:
                    a1 = math.radians(cur['a1']); a2 = math.radians(cur['a2'])
                    if a2 <= a1:
                        a2 += 2 * math.pi
                    px, py = cur['x'] + cur['r'] * math.cos(a1), cur['y'] + cur['r'] * math.sin(a1)
                    for j in range(1, ARC_SEG + 1):
                        ang = a1 + (a2 - a1) * j / ARC_SEG
                        qx, qy = cur['x'] + cur['r'] * math.cos(ang), cur['y'] + cur['r'] * math.sin(ang)
                        add_seg(px, py, qx, qy)
                        px, py = qx, qy
                else:
                    WTYPES[ty] += 1
        cur = {'t': val.strip(), 'l': '', 'st': '', 'c1': [], 'c3': [], 'x': None, 'y': None,
               'x2': None, 'y2': None, 'p10': [], 'p20': [], 'r': None, 'a1': None, 'a2': None,
               'closed': False}
    elif cur is not None:
        if code == '8': cur['l'] = val.strip()
        elif code == '7': cur['st'] = dec(val.strip())
        elif code == '1': cur['c1'].append(val)
        elif code == '3': cur['c3'].append(val)
        elif code == '10':
            try:
                # ★ 与旧版一致：同一实体出现多个 10 时**取最后一个**（不可改成取首个，否则输出会变）
                cur['x'] = float(val)
                cur['p10'].append(cur['x'])
            except Exception: pass
        elif code == '20':
            try:
                cur['y'] = float(val)
                cur['p20'].append(cur['y'])
            except Exception: pass
        elif code == '11':
            try: cur['x2'] = float(val)
            except Exception: pass
        elif code == '21':
            try: cur['y2'] = float(val)
            except Exception: pass
        elif code == '40':
            try: cur['r'] = float(val)
            except Exception: pass
        elif code == '50':
            try: cur['a1'] = float(val)
            except Exception: pass
        elif code == '51':
            try: cur['a2'] = float(val)
            except Exception: pass
        elif code == '70':
            try: cur['closed'] = bool(int(val) & 1)
            except Exception: pass
    k += 2

NUM = re.compile(NUM_PATTERN)
NOISE = re.compile(r'(详|参见|见|余同|耐火|极限|防火|施工|装修|安装|留洞|净高|标高|坡向|散水|护栏|栏杆|玻璃|幕墙|遮雨|防水|保温|管井|支架|排水|轴|厚|宽|高|小时|平方米|底坑|电梯选用|载重|速度|门窗|五金|涂|饰面|砂浆|混凝土|砖|钢|板|图集|规范|标准|备注|说明|注[:：]|第|页|比例|设计|审核|制图|校对|项目|子项|建设单位|日期|图号|版本)')
PURE_SYM = re.compile(r'^[\W_]+$')
# ★ 房间名必须含中文，或是短的纯英文缩写（DR/CT/UPS/MRI）；
#   否则会混进标高(-12.100)、坡度(2%)、耐火(1.00h)、荷载(1600Kg)、层号((4F))
CN = re.compile('[\u4e00-\u9fff]')
EN = re.compile(r'^[A-Za-z]{1,8}$')
# ★ 精确黑名单：源图上确实写着、但显然不是房间名的图面说明词。
#   内置的是实测命中的常见项；用 --badname / --badname-file 追加项目专属词，
#   用 --no-default-badname 关掉内置（默认开）。
BADNAME_DEFAULT = {
    # 通用
    '图层', '加铜网', '阴影区域为连廊', '本层不开',
    # 连廊实测（PUB_TEXT 里混入的图面说明）
    '此阴影区域为人防急救医院', '平时封堵', '烟囱、通风道出地面', '覆土', '圆心',
    '距屋面完成面', '至地面完成面', '距道路完成面', '距楼面完成面',
    '上层轮廓投影线', '一上一下，倾角', '国标', '扶梯深度', '墙身大样', '通向', '挡土墙',
}
BADNAME = set() if _opts.get('no-default-badname') else set(BADNAME_DEFAULT)
if _opts.get('badname'):
    BADNAME |= {w.strip() for w in _opts['badname'].split(',') if w.strip()}
if _opts.get('badname-file'):
    with open(_opts['badname-file'], encoding='utf-8') as bf:
        BADNAME |= {ln.strip() for ln in bf if ln.strip() and not ln.startswith('#')}

# ★ 平台权威空间列表（可选）：房名以平台为准
#   为什么需要：图上文字读不准（错配 / 留空）时，平台「位置编号 → 位置名称」是权威源。
#   ★★ 位置编号**跨楼栋重号**（急诊楼 1F 与连廊 3F 都可能有 010206）→ **必须给 --building 过滤**。
#   ★ 源表若是 xlsx：先转成 base64 文本，再喂 --space-b64。
SPACE = {}
SPACE_SRC = _opts.get('space-csv') or _opts.get('space-b64') or ''
BUILDING = _opts.get('building', '')
if SPACE_SRC:
    if not BUILDING:
        sys.exit('用 --space-csv / --space-b64 时必须同时给 --building <楼栋名>（位置编号跨楼栋重号）')
    _rows_sp = []
    if _opts.get('space-csv'):
        with open(_opts['space-csv'], encoding='utf-8-sig', newline='') as _f:
            for _r in csv.DictReader(_f):
                _rows_sp.append((_r.get('楼栋', ''), _r.get('位置编号', ''), _r.get('位置名称', '')))
    else:
        import base64
        try:
            import openpyxl
        except ImportError:
            sys.exit('读 --space-b64 需要 openpyxl（本机 venv 已装）')
        _b64 = open(_opts['space-b64'], 'rb').read()
        _wb = openpyxl.load_workbook(io.BytesIO(base64.b64decode(_b64)), data_only=True)
        _sn = _opts.get('space-sheet') or ('空间列表' if '空间列表' in _wb.sheetnames else _wb.sheetnames[0])
        if _sn not in _wb.sheetnames:
            sys.exit(f'空间表里没有工作表 [{_sn}]，实际有：{_wb.sheetnames}')
        _grid = list(_wb[_sn].iter_rows(values_only=True))
        _head = [str(v or '').strip() for v in _grid[0]]
        def _ci(n):
            return _head.index(n) if n in _head else -1
        _iB, _iC, _iN = _ci('楼栋'), _ci('位置编号'), _ci('位置名称')
        if min(_iB, _iC, _iN) < 0:
            sys.exit('空间表缺 楼栋/位置编号/位置名称 列，实际表头：' + ','.join(_head))
        for _r in _grid[1:]:
            _rows_sp.append((str(_r[_iB] or '').strip(), str(_r[_iC] or '').strip(), str(_r[_iN] or '').strip()))
    for _b, _c, _n in _rows_sp:
        if _b == BUILDING and _c:
            SPACE.setdefault(_c, _n)
    if not SPACE:
        sys.exit(f'平台表里没有楼栋 [{BUILDING}] 的行 —— 楼栋名要写全（如「1号病房楼」），'
                 f'实际楼栋：{sorted({b for b, _, _ in _rows_sp if b})}')

_BRK = re.compile(r'[（(][^）)]*[）)]')
def norm_name(s):
    """房间名归一：去括号内容（面积等）+ 去尾部序号（平台名常带「风机房4」这种序号）。"""
    s = _BRK.sub('', s or '').strip()
    return re.sub(r'\d+$', '', s).strip()

def same_room(a, b):
    """图上名与平台名是否指同一个房间（归一后相等或互相包含）。"""
    a, b = norm_name(a), norm_name(b)
    if not a or not b:
        return False
    return a == b or (len(a) >= 2 and len(b) >= 2 and (a in b or b in a))

def make_row(t, x, y, name, dist, srclayer, nx, ny, orig, namesrc):
    r = [t, round(x), round(y), name, dist, srclayer, round(nx, 3), round(ny, 3)]
    if WALL_LAYERS:
        r.append(orig if orig is not None else '')
    if SPACE:
        r.append(namesrc)
    return tuple(r)

nums = [(t, x, y) for l, t, x, y in texts
        if NUM.match(t) and (numlayer == 'ALL' or l == numlayer)]
# ★ 不静默：源图常有重复编号实体（实测病房楼 `B10016` 出现两次 → 447 实体 / 446 编号）。
#   这里**不擅自去重**（去重可能丢掉真实的一层），只登记 —— 它会各出一行，下游按编号查表也会重复。
_dup = [t for t, c in collections.Counter(t for t, _, _ in nums).items() if c > 1]
if _dup:
    print(f'★ 注意：源图有重复编号 {len(_dup)} 个（实体 {len(nums)} 条 / 去重 {len(set(t for t,_,_ in nums))} 个）:'
          f' {sorted(_dup)[:10]} —— 各出一行，不去重')
cands = [(l, t, x, y) for l, t, x, y in texts if l in cand_layers]
print(f'编号 {len(nums)} 条（层={numlayer}）  候选房间名文字 {len(cands)} 条（层={sorted(cand_layers)}）')
if WALL_LAYERS:
    print(f'穿墙校验: 开 —— 墙层 {sorted(WALL_LAYERS)}，{nwallent} 个实体 → {len(SEGS)} 段墙线'
          f'（起点跳过 {WALL_TOL:.0f}mm，弧线按 {ARC_SEG} 段近似）')
    print(f'  实际命中的墙层: {dict(WALL_HIT) if WALL_HIT else "（无）"}')
    # ★ 不静默丢：层名写错 / 大小写不符 / 该层根本没有实体 → 必须喊出来，否则用户以为开了校验其实没开
    if not SEGS:
        print('  ★★ 告警：--wall-layers 指定的墙层一个实体都没匹配上 → 穿墙校验**实际未生效**！'
              '请核对层名（中文层名要能对上、大小写不敏感，但仍须与图上一致）。')
    else:
        miss = sorted(WALL_LAYERS - {norm_layer(k) for k in WALL_HIT})
        if miss:
            print(f'  ★ 告警：这些墙层没匹配到任何实体（已忽略）: {miss}')
    if WALL_LONG:
        print(f'  ★ 超长墙线（>{WALL_MAXLEN/1000:.0f}m，疑似拉飞）已丢弃不入索引: {dict(WALL_LONG)}'
              f'（可用 --wall-max-len 调整）')
    if WTYPES:
        print(f'  未参与校验的墙实体类型（已登记）: {dict(WTYPES)}')

rows = []
nohit = []           # 没有任何候选（含被过滤掉的）
noblock = []         # 有候选但全部穿墙 → 留空，不猜
fixed = []           # 原最近邻穿墙、改选了次近（同腔）
sp_stat = collections.Counter()   # 平台表命中分类
sp_fix = []                       # 图上名与平台不一致 → 已按平台纠正（样例）
for t, x, y in nums:
    pool = []
    for l2, t2, x2, y2 in cands:
        if NUM.match(t2) or PURE_SYM.match(t2) or NOISE.search(t2) or t2 in BADNAME:
            continue
        if len(t2) < 2 or len(t2) > 14:
            continue
        if t2.isdigit():
            continue
        if not (CN.search(t2) or EN.match(t2)):
            continue
        d = math.hypot(x2 - x, y2 - y)
        if d <= RMAX:
            pool.append((d, t2, l2, x2, y2))
    # 稳定排序（只按距离）→ 并列时保持原出现顺序，与旧版 `<` 取首个的语义一致
    pool.sort(key=lambda r: r[0])
    orig = pool[0] if pool else None
    best = None
    if pool:
        if WALL_LAYERS:
            for r in pool:
                if not wall_blocked(x, y, r[3], r[4]):
                    best = r
                    break
            if best is None:
                noblock.append((t, round(x), round(y), orig[1], round(orig[0])))
            elif best is not orig:
                fixed.append((t, orig[1], round(orig[0]), best[1], round(best[0])))
        else:
            best = orig
    else:
        nohit.append((t, round(x), round(y)))

    plat = SPACE.get(t) if SPACE else None
    if plat:
        # ★ 名称一律以平台为准；落点尽量用图上的房名位置（同房间时），否则用编号自身坐标
        if best is not None and same_room(best[1], plat):
            sp_stat['图上一致'] += 1
            rows.append(make_row(t, x, y, plat, round(best[0]), best[2], best[3], best[4], orig, '平台表'))
        else:
            if best is not None:
                sp_stat['图上不一致→纠正'] += 1
                sp_fix.append((t, best[1], plat))
            else:
                sp_stat['图上无→补齐'] += 1
            rows.append(make_row(t, x, y, plat, '', '平台表', x, y, orig, '平台表'))
        continue
    if best is not None:
        rows.append(make_row(t, x, y, best[1], round(best[0]), best[2], best[3], best[4], orig, '图上文字'))

print(f'\n找到房间名 {len(rows)} / {len(nums)}  ({len(rows)/max(1,len(nums))*100:.1f}%)')
print(f'未找到 {len(nohit)} 条: {[t for t, _, _ in nohit][:25]}')
if SPACE:
    n_sp = sum(sp_stat.values())
    n_draw = sum(1 for r in rows if r[-1] == '图上文字')
    print(f'★ 平台表优先: 楼栋[{BUILDING}] {len(SPACE)} 间 —— 命中编号 {n_sp} 条'
          f'（图上一致 {sp_stat["图上一致"]} / 图上不一致→纠正 {sp_stat["图上不一致→纠正"]}'
          f' / 图上无→补齐 {sp_stat["图上无→补齐"]}）；图上文字兜底 {n_draw} 条；仍未给名 {len(nums)-len(rows)} 条')
    if sp_fix:
        print(f'  图上写错、已按平台纠正 前 20 条:')
        for t, o, p in sp_fix[:20]:
            print(f'    {t}: 图上[{o}] → 平台[{p}]')
if WALL_LAYERS:
    print(f'穿墙校验结果: 修正错配 {len(fixed)} 条 / 全部候选穿墙留空 {len(noblock)} 条')
    if fixed:
        print(f'  修正（原选 → 改选）前 25 条:')
        for t, o, od, nb, nd in fixed[:25]:
            print(f'    {t}: {o}({od}) → {nb}({nd})')
    if noblock:
        print(f'  留空（原最近邻穿墙，存疑不猜）前 25 条: {[f"{t}:{o}({od})" for t, _, _, o, od in noblock[:25]]}')
if rows:
    # 平台表补齐的行「距离」是空的 → 只统计有距离的（图上落点）
    ds = sorted(r[4] for r in rows if isinstance(r[4], int))
    if ds:
        print(f'距离分布: min {ds[0]} / p25 {ds[len(ds)//4]} / 中位 {ds[len(ds)//2]}'
              f' / p75 {ds[len(ds)*3//4]} / max {ds[-1]}（{len(ds)} 条有图上落点）')
    uniq = {(r[3], r[6], r[7]) for r in rows}
    print(f'房间名文字去重后 {len(uniq)} 个不同位置')
    # ★ 同一个房间名文字被多个编号占用 = 错配的间接信号（一个房间一般只有一个编号）。
    #   只登记、不擅自改（改成一对一属于二次加工），交人工核对。
    claim = collections.Counter((r[3], r[6], r[7]) for r in rows)
    multi = [(k2, c) for k2, c in claim.items() if c > 1]
    if multi:
        multi.sort(key=lambda kv: -kv[1])
        nvid = sum(c for _, c in multi)
        print(f'★ 同一房名被多个编号占用: {len(multi)} 处，涉及 {nvid} 个编号'
              f'（错配/共腔信号，只登记不改）')
        for (nm, mx, my), c in multi[:8]:
            who = [r[0] for r in rows if (r[3], r[6], r[7]) == (nm, mx, my)]
            print(f'    {nm} @({mx:.0f},{my:.0f}) ×{c}: {who[:10]}')
    # ★ 天正转文字会把长房间名拆成多段（如「康复训练室（儿童）」→「康复训练室」+「（儿童）」，
    #   「床（西」+「、东」）—— 统计残段数量，供判断是否需要拼接
    FRAGL = re.compile(r'^[（(、，,）)]')
    frag_l = [r for r in rows if FRAGL.match(r[3])]
    frag_r = [r for r in rows
              if r[3].count('（') + r[3].count('(') > r[3].count('）') + r[3].count(')')]
    print(f'残段(以括号/顿号开头，需向左拼) {len(frag_l)}: {sorted({r[3] for r in frag_l})[:25]}')
    print(f'残段(左括号未闭合，需向右拼) {len(frag_r)}: {sorted({r[3] for r in frag_r})[:25]}')

if outcsv:
    with open(outcsv, 'w', newline='', encoding='utf-8-sig') as w_:
        w = csv.writer(w_)
        head = ['编号', '编号x', '编号y', '房间名', '距离', '来源层', '房名x', '房名y']
        if WALL_LAYERS:
            head.append('原最近邻房名')
        if SPACE:
            head.append('名称来源')
        w.writerow(head)
        w.writerows(rows)
    print(f'已写 {outcsv}')

# ★ 「未采用」清单：没有候选 / 全部候选穿墙 → 这批是**主动留空（存疑不猜）**，
#   宁可留空也不编造，但必须可审 —— 用 --unused-csv 落一份完整清单交人工核对。
#   （以前只打印前 25 条，113 条这种规模根本看不过来。）
unused_csv = _opts.get('unused-csv')
if unused_csv:
    with open(unused_csv, 'w', newline='', encoding='utf-8-sig') as w_:
        w = csv.writer(w_)
        w.writerow(['编号', '编号x', '编号y', '原因', '原最近邻房名', '原距离'])
        for t, x, y in nohit:
            w.writerow([t, x, y, '半径内无候选', '', ''])
        for t, x, y, o, od in noblock:
            w.writerow([t, x, y, '全部候选穿墙', o, od])
    print(f'已写未采用清单 {unused_csv}（无候选 {len(nohit)} + 全部穿墙 {len(noblock)} = {len(nohit)+len(noblock)} 条）')
elif noblock:
    print(f'（提示：{len(noblock)} 条「全部穿墙」明细可用 --unused-csv <路径> 落盘核对）')
