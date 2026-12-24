# -*- coding: utf-8 -*-
"""交付前闸门：核对「设备落进的面板楼层」是否等于「设备自己声明的楼层」。

为什么必须有这个脚本（2026-09-28 连廊实测）：
  两图的 `面积线` 面板框 x/y **逐位完全相同**，于是判了 Δ=(0,0)；
  但两图是同一批图纸的不同版本 —— **框没动、框里的平面图整体挪了 2 格**。
  结果：整套设备错位 414 米、且整体错 2 层。Δ 对了也照样能错楼层，
  所以「逐层实体数 = 原值 + 注入值」那种计数核对**抓不到**，必须单独核楼层归属。

判据（三条，各自独立）：
  ① 面板楼层：面板内/框外下方的**图名**（如 `地下一层平面图`），或用**编号前缀**（`标注12` → `B1/01/02`）；
  ② 设备楼层：设备标签文字（如 `XF-D1-1` → B1、`XF-2-3` → 2F）经 `--label-floor-map` 映射；
  ③ 两者比对：**不一致条数必须为 0**，且「落在所有面板之外的设备数」也必须为 0。

用法:
  python verify_panel_floor.py <产物或目标图.dxf> \
      --frame-layer 面积线 [--frame-color any] [--frame-minw 100000] \
      --label-re "^XF-(D1|\\d+)-" --label-floor-map "D1=B1,1=1F,2=2F,3=3F" \
      [--title-layers PUB_TEXT] [--num-layers 标注12]

退出码：0 = 全部一致；1 = 有错位或落面板外；2 = 参数问题。
"""
import argparse
import collections
import io
import os
import re
import sys
from skillcore.input import prepare_dxf_path
from skillcore.text import mtext_plain

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from floor_naming import (MACHINE, NUM_RE, floor_label, short_title,  # noqa: E402
                          title_to_floor, norm_floor, floor_members)

TEXTLIKE = ('TEXT', 'MTEXT', 'ATTRIB')


def dec(b):
    for enc in ('utf-8', 'gbk', 'latin-1'):
        try:
            return b.decode(enc)
        except UnicodeDecodeError:
            continue
    return b.decode('latin-1', 'replace')


def fnum(b):
    try:
        return float(b)
    except ValueError:
        return None


def inum(b):
    try:
        return int(float(b))
    except ValueError:
        return None


def scan(path):
    """只取 ENTITIES 段的文字与 LWPOLYLINE 顶点（够本脚本用，且省内存）。"""
    sec = None
    cur = None
    e = None
    texts = []
    polys = []

    def flush(o):
        if o is None:
            return
        if o['t'] in TEXTLIKE and o['pts'] and o['pts'][0][0] is not None:
            value = o['txt'].strip()
            if o['t'] == 'MTEXT':
                value = mtext_plain(value, ' ').strip()
            texts.append((o['pts'][0][0], o['pts'][0][1], value, o['lay'], o['h']))
        elif o['t'] == 'LWPOLYLINE' and len(o['pts']) >= 4:
            xs = [p[0] for p in o['pts'] if p[0] is not None]
            ys = [p[1] for p in o['pts'] if p[1] is not None]
            if xs and ys:
                polys.append((min(xs), min(ys), max(xs), max(ys), o['lay'], o['c']))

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
                flush(e)
                e = None
                name = dec(val).strip()
                if name == 'SECTION':
                    fh.readline()
                    sec = dec(fh.readline().strip()).upper()
                    continue
                if name == 'ENDSEC':
                    sec = None
                    continue
                if sec == 'ENTITIES':
                    e = {'t': name, 'lay': '', 'c': None, 'pts': [], 'txt': '', 'h': None}
                continue
            if e is None or sec != 'ENTITIES':
                continue
            if code == 8:
                e['lay'] = dec(val.strip())
            elif code == 62:
                e['c'] = inum(val)
            elif code in (10, 11):
                e['pts'].append([fnum(val), None])
            elif code in (20, 21):
                if e['pts'] and e['pts'][-1][1] is None:
                    e['pts'][-1][1] = fnum(val)
            elif code == 40 and e['t'] in TEXTLIKE:
                e['h'] = fnum(val)
            elif code in (1, 3) and e['t'] in TEXTLIKE:
                e['txt'] += dec(val)
    flush(e)
    return texts, polys


def main():
    ap = argparse.ArgumentParser(description='核对设备落进的面板楼层')
    ap.add_argument('dxf')
    ap.add_argument('--frame-layer', default='面积线', help='面板框所在图层（默认 面积线）')
    ap.add_argument('--frame-color', default='any', help='面板框索引色，any 或 1-255')
    ap.add_argument('--frame-minw', type=float, default=50000.0, help='框最小宽（mm）')
    ap.add_argument('--frame-minh', type=float, default=50000.0, help='框最小高（mm）')
    ap.add_argument('--frame-maxw', type=float, default=0.0,
                    help='框最大宽（mm），0=不限。★ 面板层里常混着「总面积线/大样图框」，'
                         '不给上限会把它们当面板（连廊：总面积线 2611 m）')
    ap.add_argument('--frame-maxh', type=float, default=0.0, help='框最大高（mm），0=不限')
    ap.add_argument('--label-re', required=True,
                    help='设备标签正则，**必须带一个捕获组**，组内容经 --label-floor-map 映射楼层')
    ap.add_argument('--label-floor-map', required=True,
                    help='标签楼层映射，如 "D1=B1,1=1F,2=2F,3=3F"')
    ap.add_argument('--label-layers', default='', help='只在这些图层找标签（逗号分隔，空=全部）')
    ap.add_argument('--title-layers', default='PUB_TEXT', help='面板图名所在图层')
    ap.add_argument('--title-re',
                    default='平面图|公用层|共用层|机房层|设备层|夹层|屋顶层|屋面层',
                    help='图名必须匹配这个正则（挡掉尺寸数字、说明文字）')
    ap.add_argument('--title-margin', type=float, default=15000.0,
                    help='图名常在框外正下方，向外找的边距（mm）')
    ap.add_argument('--num-layers', default='', help='用编号前缀判面板楼层的图层（可选，兜底）')
    ap.add_argument('--room-layers', default='PUB_TEXT,FIRE_TEXT',
                    help='房间名所在图层：用来数「该层实际有多少个房间」，交叉验证楼层')
    ap.add_argument('--top', type=int, default=20, help='最多列几条错位明细')
    a = ap.parse_args()
    a.dxf = str(prepare_dxf_path(a.dxf).path)

    if '(' not in a.label_re or ')' not in a.label_re:
        print('[X] --label-re 必须带一个捕获组，如 "^XF-(D1|\\d+)-"')
        return 2
    lre = re.compile(a.label_re)
    if lre.groups < 1:
        print('[X] --label-re 里没有捕获组')
        return 2
    lmap = {}
    for kv in (s for s in a.label_floor_map.split(',') if s.strip()):
        k, _, v = kv.partition('=')
        if not v:
            print('[X] --label-floor-map 格式应为 "键=楼层,..."（收到 %r）' % kv)
            return 2
        lmap[k.strip()] = v.strip()
    only_lab = set(s.strip() for s in a.label_layers.split(',') if s.strip())
    num_layers = set(s.strip() for s in a.num_layers.split(',') if s.strip())
    fcol = None if a.frame_color == 'any' else int(a.frame_color)
    tlayers = set(s.strip() for s in a.title_layers.split(',') if s.strip())
    rlayers = set(s.strip() for s in a.room_layers.split(',') if s.strip())
    tre = re.compile(a.title_re) if a.title_re else None
    fmaxw = a.frame_maxw if a.frame_maxw > 0 else float('inf')
    fmaxh = a.frame_maxh if a.frame_maxh > 0 else float('inf')

    texts, polys = scan(a.dxf)
    print('文字 %d 条 / LWPOLYLINE %d 条' % (len(texts), len(polys)))

    frames = []
    for (x0, y0, x1, y1, lay, col) in polys:
        if lay != a.frame_layer:
            continue
        if fcol is not None and col != fcol:
            continue
        if (x1 - x0) < a.frame_minw or (y1 - y0) < a.frame_minh:
            continue
        if (x1 - x0) > fmaxw or (y1 - y0) > fmaxh:
            continue
        if any(abs(x0 - f[0]) <= 1 and abs(y0 - f[1]) <= 1 and
               abs(x1 - f[2]) <= 1 and abs(y1 - f[3]) <= 1 for f in frames):
            continue
        frames.append((x0, y0, x1, y1))
    frames.sort(key=lambda f: f[0])
    print('面板框：图层 %s → %d 个' % (a.frame_layer, len(frames)))
    if not frames:
        print('[X] 没找到面板框。用 dump_rects.py 确认框在哪一层/什么色。')
        return 2

    def panel_floor(f):
        """面板楼层：① 图名（框内或框外下边距）② 编号前缀（弱证据，见下）。"""
        tm = a.title_margin
        title = ''
        nums = collections.Counter()
        rooms = 0
        for (x, y, t, lay, h) in texts:
            if not t:
                continue
            inb = f[0] <= x <= f[2] and f[1] <= y <= f[3]
            near = (f[0] - tm <= x <= f[2] + tm) and (f[1] - tm <= y <= f[3] + tm)
            if lay in tlayers and near and len(t) <= 40 and len(t) > len(title) \
                    and (tre is None or tre.search(t)):
                title = mtext_plain(t, ' ')
            if inb and NUM_RE.match(t):
                nums[t[:2]] += 1
            # 房间名 = 含中文、不是编号、不是尺寸数字、长度合理
            if inb and lay in rlayers and 2 <= len(t) <= 14 \
                    and not NUM_RE.match(t) and re.search(r'[\u4e00-\u9fff]', t) \
                    and not re.match(r'^[\d\.\-\+×xX\s]+$', t):
                rooms += 1
        fl_t = title_to_floor(title) if title else ''
        fl_n = ''
        if nums:
            top = nums.most_common()
            if len(top) == 1 or top[1][1] < top[0][1]:
                fl_n = floor_label(top[0][0])
        return title, fl_t, fl_n, sum(nums.values()), rooms

    # ★★ 判「面板是几楼」的证据优先级（用户 2026-09-28 明确）：
    #    ① **面板标注（图名）** —— 权威；
    #    ② **该层实际房间数量** —— 交叉验证（机房层只有 21 间却挂了 71 个编号 → 一眼看出错）；
    #    ③ ~~编号前缀~~ —— **最弱，可能根本没跟着改**。
    #       编号是「注入时抄过来的文本」，不是楼层声明；拿它判楼层会把
    #       **已经改好的面板判成错的**（病房楼机房层被里面的 `07xxxx` 带成 7F）。
    raw = [panel_floor(f) for f in frames]
    mx = 0
    for (_t, fl_t, _n, _c, _r) in raw:
        if fl_t and fl_t != MACHINE:
            for n in re.findall(r'\d+', fl_t):
                mx = max(mx, int(n))
    machine_fl = ('%dF' % (mx + 1)) if mx else ''

    print('\n%-4s %-26s %-12s %-9s %-6s %-6s %-11s %s'
          % ('#', '面板 x / y 范围', '图名判定', '编号前缀', '编号数', '房名数', '面板楼层', '图名（权威）'))
    pfloors, psrc = [], []
    for i, (title, fl_t, fl_n, nnum, nroom) in enumerate(raw):
        f = frames[i]
        if fl_t and fl_t != MACHINE:
            fl, src = fl_t, '图名'
        elif fl_t == MACHINE:
            fl, src = machine_fl, '机房层(=最大层+1)'
        elif fl_n:
            fl, src = fl_n, '编号前缀(弱)'
        else:
            fl, src = '', '无'
        pfloors.append(fl)
        psrc.append(src)
        flag = ''
        if fl_t and fl_t != MACHINE and fl_n and norm_floor(fl_t) != norm_floor(fl_n):
            flag = '  ⚠ 编号前缀与图名不符（前缀可能是没改过的旧编号，以图名为准）'
        print('%-4d %11.0f~%-10.0f %-12s %-9s %-6d %-6d %-11s %s%s'
              % (i, f[0], f[2], fl_t or '-', fl_n or '-', nnum, nroom, fl or '-',
                 short_title(title)[:18], flag))
        print('     %11.0f~%-10.0f' % (f[1], f[3]))
    print('\n※ 「房名数」是**参考值**（统计房间名/说明文字的条数，不去重），用来人工交叉验证：'
          '\n   某面板「编号数」明显多于「房名数」= 该面板可能被塞进了别的楼层的编号。'
          '\n   它只是线索，脚本**不据此报警**（说明文字会干扰计数）。判楼层以「图名」为准。')
    if any(s == '编号前缀(弱)' for s in psrc):
        print('\n⚠ 有面板只能靠「编号前缀」判楼层 —— 该证据不可靠（编号可能没跟着楼层改）。')
        print('  请改用面板标注 / 该层实际房间数量确认，或用 --floor-map 显式指定。')

    # ---------- 设备楼层 vs 面板楼层 ----------
    devs = []
    unparsed = 0
    for (x, y, t, lay, h) in texts:
        if only_lab and lay not in only_lab:
            continue
        m = lre.search(t)
        if not m:
            continue
        tok = m.group(1)
        fl = lmap.get(tok, '')
        if not fl:
            unparsed += 1
            continue
        devs.append((t, lay, x, y, fl))
    print('\n设备标签命中 %d 条（--label-floor-map 未覆盖 %d 条）' % (len(devs), unparsed))
    if not devs:
        print('[X] 没命中任何设备标签，检查 --label-re / --label-layers。')
        return 2

    outside, bad = 0, []
    unknown = []
    per = collections.Counter()
    for (t, lay, x, y, fl) in devs:
        hit = [k for k, f in enumerate(frames) if f[0] <= x <= f[2] and f[1] <= y <= f[3]]
        if not hit:
            outside += 1
            continue
        # 同一位置可能有多层嵌套框：取第一个「能判出楼层」的
        k = next((h for h in hit if pfloors[h]), hit[0])
        pf = pfloors[k]
        if not pf:
            # 面板楼层判不出来：不能静默当通过
            unknown.append((k, t, fl, x, y))
            per[(fl, '?')] += 1
            continue
        per[(fl, pf)] += 1
        declared_floors = floor_members(fl)
        if not declared_floors or not declared_floors.issubset(floor_members(pf)):
            bad.append((k, t, fl, pf, x, y))

    print('\n%-10s %-12s %s' % ('设备声明楼层', '落进面板', '台数'))
    for (fl, pf), n in sorted(per.items(), key=lambda kv: -kv[1]):
        declared_floors = floor_members(fl)
        matches = bool(declared_floors) and declared_floors.issubset(floor_members(pf))
        mark = '' if matches else '   ← ❌ 楼层不符'
        print('%-10s %-12s %d%s' % (fl, pf or '-', n, mark))

    print('\n落面板内 %d 台 / 落所有面板外 %d 台' % (len(devs) - outside, outside))
    if unknown:
        print('★ 面板楼层无法判定 %d 台（该面板既无图名也无编号前缀）：' % len(unknown))
        for (k, t, fl, x, y) in unknown[:a.top]:
            print('   面板#%-3d 设备「%s」声明 %s  (%.0f, %.0f)' % (k, t[:26], fl, x, y))
    if bad:
        print('\n★ 楼层错位 %d 台（最多列 %d 条）：' % (len(bad), a.top))
        for (k, t, fl, pf, x, y) in bad[:a.top]:
            print('   面板#%-3d 设备「%s」声明 %s，实际落在 %s   (%.0f, %.0f)'
                  % (k, t[:26], fl, pf or '?', x, y))
    else:
        print('\n✔ 全部设备都落在自己声明的楼层面板内')

    if bad or outside or unknown:
        print('\n结论：❌ 暂缓交付 —— 楼层错位 %d 台、落面板外 %d 台、面板楼层不明 %d 台'
              % (len(bad), outside, len(unknown)))
        return 1
    print('\n结论：✔ 楼层核对通过')
    return 0


if __name__ == '__main__':
    sys.exit(main())
