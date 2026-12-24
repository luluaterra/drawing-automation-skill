# -*- coding: utf-8 -*-
"""按「外围框」批量截图：自动拾取楼层轮廓框，逐框导出 1:N 比例的底图 PNG。

口径（与 AI图片点位编辑器 / 设备点位视觉审查skill 的画布一致）：
    X = (cadX - frame.minx) / scale
    Y = (frame.maxy - cadY) / scale         # Y 轴翻转，原点在左上
    PNG 像素 = 框宽/scale × 框高/scale
所以 --scale 20 就是出图比例 1:20（1 px = 20 mm），产出的 PNG 可直接当
设备点位视觉审查skill 的 --bg-image 用，不需要再做裁切/缩放补偿。

用法:
  python snap_frames.py <dxf> <outdir> [选项]

  # 最常用：自动拾取 000_WK 的框，逐框出 1:20 底图
  python snap_frames.py 图.dxf 出图目录 --frame-layer 000_WK --scale 20

  # 选择图层 + 选择范围：只画指定层、只截窗口内的框
  python snap_frames.py 图.dxf 出图目录 --frame-layer 000_WK \
      --layers "WALL,DRYWALL,000_WK" --extent 0,0,200000,120000

  # 纯底图：不画编号与房名文字
  python snap_frames.py 图.dxf 出图目录 --frame-layer 000_WK \
      --exclude-layers "000_位置编号,000_房间名"

  # 核对用：框外留 12 m 并画出框线 —— 目视判断有没有把建筑内容切掉
  python snap_frames.py <dxf> 核对目录 --frame-layer 000_Kuang \
      --with-frame --margin 12000 --ratio 1:100

  # 出图糊成黑块（厂家图例块塞在平面里）：按块名甩掉，别删整层
  python snap_frames.py <dxf> 出图目录 --frame-layer 000_Kuang --scale 20 \
      --exclude-blocks "箱式物*"


默认单色出图（白底黑线，等价天正单色打印）；要保留图形原色加 --color
（白底下 ACI 2 黄 / 3 绿 / 4 青 / 9 等浅色会看不见 → 默认自动**压暗到对比度≥3:1**；
 要保留原色不压暗加 --no-light-fix。黑底 --bg black 则相反：黑线会改白线）。
"""
import argparse
import collections
from datetime import datetime
from pathlib import Path
from skillcore.input import prepare_dxf_path
import fnmatch
import io
import math
import os
import re
import statistics
import struct
import sys
from ezdxf.colors import DXF_DEFAULT_COLORS
from skillcore import print_manifest, print_render, units
from skillcore.hatch_sanity import filter_self_intersecting_loops
from skillcore.render_quality import dense_tiles as shared_dense_tiles
from skillcore.render_quality import inspect_png as shared_inspect_png
from skillcore.text import mtext_plain as shared_mtext_plain

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# AutoCAD 索引色：完整 1-255；7 号保留黑色，黑底出图时由 color_of() 转白
ACI = {
    index: '#%06X' % value
    for index, value in enumerate(DXF_DEFAULT_COLORS)
    if index > 0
}
ACI[7] = '#000000'

# ★ 白底「浅色压暗」：--color 保留原色时，白底上 ACI 2 黄 / 3 绿 / 4 青 / 9 / 254-255 灰
#   几乎看不见。按对比度判断，偏亮的逐步压暗（保色相），压到与白底对比度 >= 3:1 为止。
#   已够暗的颜色原样返回。结果按颜色缓存 —— 每种颜色只算一次，开销可忽略。
_LIGHT_CACHE = {}
def _contrast_white(r, g, b):
    def ch(v):
        v /= 255.0
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
    L = 0.2126 * ch(r) + 0.7152 * ch(g) + 0.0722 * ch(b)
    return 1.05 / (L + 0.05)

def readable_on_white(hexs):
    if hexs in _LIGHT_CACHE:
        return _LIGHT_CACHE[hexs]
    r, g, b = (int(hexs[i:i + 2], 16) for i in (1, 3, 5))
    out = hexs
    n = 0
    while _contrast_white(r, g, b) < 3.0 and (r or g or b) and n < 24:
        r, g, b = int(r * 0.85), int(g * 0.85), int(b * 0.85)
        out = '#%02X%02X%02X' % (r, g, b)
        n += 1
    _LIGHT_CACHE[hexs] = out
    return out
# ★ MTEXT 文本清洗（2026-10-23 修）：
#   `\P` 是**段落换行**，必须还原成换行符——直接删掉会把竖排压成一行（假修复）。
#   本地图「医疗街」在 CAD 里就是 `医\P\P\P疗\P\P\P街`（竖排，字高 450）。


def mtext_plain(s, sep='\n'):
    """MTEXT 格式化串 → 纯文本。sep = 段落换行的替代（图名用空格）。"""
    return shared_mtext_plain(s, sep)

DRAWABLE = ('LINE', 'LWPOLYLINE', 'POLYLINE', 'CIRCLE', 'ARC', 'ELLIPSE', 'MLINE',
            'SOLID', 'SPLINE', 'HATCH', 'TEXT', 'MTEXT', 'ATTRIB', 'INSERT')
GEOM = ('LINE', 'LWPOLYLINE', 'POLYLINE', 'CIRCLE', 'ARC', 'ELLIPSE', 'MLINE', 'SOLID',
        'SPLINE')
TEXTLIKE = ('TEXT', 'MTEXT', 'ATTRIB')

# ★ 每个实体类型只认它自己的坐标组码，绝不能见 10/11/12/13 就当顶点：
#   MLINE 每个顶点有三组点 —— 11/21 真实坐标、12/22 方向向量、13/23 斜接向量。
#   把后两组当坐标会把每个扶手顶点连到 (1,0)/(0,1)，产生几百万毫米的「飞线」。
PX = {
    'LINE': (10, 11), 'LWPOLYLINE': (10,), 'POLYLINE': (10,), 'VERTEX': (10,),
    'CIRCLE': (10,), 'ARC': (10,), 'ELLIPSE': (10, 11), 'MLINE': (11,),
    # ★ TEXT/ATTRIB 要收 11/21 —— 72/73 非 0 时，真正对齐点在那里（不是 10/20）
    'SOLID': (10, 11, 12, 13), 'TEXT': (10, 11), 'MTEXT': (10,), 'ATTRIB': (10, 11),
    'INSERT': (10,),
}
PY = dict((k, tuple(c + 10 for c in v)) for k, v in PX.items())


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


def bbox_of(pts):
    xs = [p[0] for p in pts if p[0] is not None]
    ys = [p[1] for p in pts if p[1] is not None]
    if not xs or not ys:
        return None
    return (min(xs), min(ys), max(xs), max(ys))


def hits(a, b, tol=0.0):
    """两个包围盒是否相交。"""
    if a is None or b is None:
        return False
    return not (a[2] < b[0] - tol or a[0] > b[2] + tol or
                a[3] < b[1] - tol or a[1] > b[3] + tol)


# 楼层命名规则抽到单一来源 floor_naming.py（两个脚本共用，避免规则分叉）
from floor_naming import (TITLE_SUFFIX, MACHINE, NUM_PATTERN, floor_label, short_title,
                          title_to_floor, norm_floor)


def bulge_arc(p1, p2, b, n=16):
    """LWPOLYLINE 凸度 → 圆弧采样。凸度 = 包含角四分之一的 tan，负值表示顺时针。"""
    if not b:
        return [p1, p2]
    theta = 4.0 * math.atan(b)
    dx, dy = p2[0] - p1[0], p2[1] - p1[1]
    L = math.hypot(dx, dy)
    if L == 0 or abs(math.sin(theta / 2.0)) < 1e-12:
        return [p1, p2]
    r = L / (2.0 * math.sin(theta / 2.0))
    ux, uy = -dy / L, dx / L
    d = r * math.cos(theta / 2.0)
    cx = (p1[0] + p2[0]) / 2.0 + ux * d
    cy = (p1[1] + p2[1]) / 2.0 + uy * d
    a0 = math.atan2(p1[1] - cy, p1[0] - cx)
    return [(cx + abs(r) * math.cos(a0 + theta * i / n),
             cy + abs(r) * math.sin(a0 + theta * i / n)) for i in range(n + 1)]


# ---------------- HATCH ----------------
# ★ DXF 里图案线的 53/43/44/45/46 已经是「缩放 + 旋转后」的最终值
#   （ezdxf 文档原话：The hatch pattern parameters are already scaled and rotated for
#   direct usage），所以绘图时**不要**再乘 41(比例)、也不要再加 52(角度)。
HATCH_MAX_LINES = 4000        # 单个填充最多生成多少条基线，超了按实心处理
HATCH_MAX_SEGS = 60000        # 单个填充最多生成多少段，超了按实心处理


def _hatch_new():
    return {'name': '', 'solid': 0, 'style': 0, 'sec': None,
            'paths': [], 'plines': [], 'path': None, '_loops': None}


def _hatch_tag(hx, code, val):
    """HATCH 组码 → hx。按 DXF 分段：91~97 边界、75~79 图案、98 种子点。"""
    if code == 2:
        hx['name'] = dec(val.strip())
        return
    if code == 70:
        hx['solid'] = inum(val) or 0
        return
    if code == 91:
        hx['sec'] = 'b'
        return
    if code == 92:
        v = inum(val) or 0
        hx['sec'] = 'b'
        # 92 的位标志里 **bit 2(值 2) = 多段线路径**；没有这一位才是 edge 路径。
        # 以前写反了 → 所有多段线边界都被当成 edge 路径解析，环全部解析不出来。
        p = {'edge': not (v & 2), 'pts': [], 'bulges': [], 'closed': 1,
             'hasb': 0, 'edges': [], 'ed': None}
        hx['paths'].append(p)
        hx['path'] = p
        return

    sec = hx.get('sec')
    p = hx.get('path')

    # ★ 先判「段切换」：75/78/53 一出现，边界段就结束了；图案线的 43~49 跟在 53 后面。
    #   以前这段放在 `sec == 'b'` 之后 → 边界分支先 return，永远进不来：
    #   图案线一条都解析不到，98（种子点）也切不过去 → 种子点被当成边界顶点，环被拉飞。
    if code == 75:
        hx['sec'] = 'p'
        hx['style'] = inum(val)
        return
    if code == 78:
        hx['sec'] = 'p'
        return
    if code == 53:
        hx['sec'] = 'p'
        hx['plines'].append({'a': fnum(val) or 0.0, 'b': [0.0, 0.0],
                             'o': [0.0, 0.0], 'dash': []})
        return
    if code in (43, 44, 45, 46, 49) and hx['plines']:
        ln = hx['plines'][-1]
        if code == 49:
            ln['dash'].append(fnum(val) or 0.0)
        else:
            v = fnum(val) or 0.0
            if code == 43:
                ln['b'][0] = v
            elif code == 44:
                ln['b'][1] = v
            elif code == 45:
                ln['o'][0] = v
            else:
                ln['o'][1] = v
        return
    if code == 98:
        hx['sec'] = 's'
        return

    if sec == 'b':
        if p is None:
            return
        if code == 72:
            if p['edge']:
                p['ed'] = {'type': inum(val) or 0, 'p1': None, 'p2': None, 'c': None,
                           'r': None, 'a0': None, 'a1': None, 'ccw': 1, 'bulge': 0.0}
                p['edges'].append(p['ed'])
            else:
                p['hasb'] = inum(val) or 0
            return
        if code == 73:
            if p['edge'] and p['ed'] is not None:
                p['ed']['ccw'] = 0 if (inum(val) or 0) == 0 else 1
            else:
                p['closed'] = inum(val) or 0
            return
        if code == 93:
            return                     # 顶点数/边数：按顺序读，不依赖它
        if code in (10, 20, 11, 21):
            if p['edge']:
                ed = p['ed']
                if ed is None:
                    return
                if code in (10, 20):
                    if ed['p1'] is None:
                        ed['p1'] = [None, None]
                    ed['p1'][0 if code == 10 else 1] = fnum(val)
                    if ed['type'] in (2, 3):
                        ed['c'] = ed['p1']
                else:
                    if ed['p2'] is None:
                        ed['p2'] = [None, None]
                    ed['p2'][0 if code == 11 else 1] = fnum(val)
            else:
                if code == 10:
                    p['pts'].append([fnum(val), None])
                elif code == 20:
                    if p['pts'] and p['pts'][-1][1] is None:
                        p['pts'][-1][1] = fnum(val)
                    else:
                        p['pts'].append([None, fnum(val)])
            return
        if code == 42:
            if p['edge'] and p['ed'] is not None:
                p['ed']['bulge'] = fnum(val) or 0.0
            else:
                while len(p['bulges']) < len(p['pts']):
                    p['bulges'].append(0.0)
                if p['bulges']:
                    p['bulges'][-1] = fnum(val) or 0.0
            return
        if code in (40, 50, 51) and p['edge'] and p['ed'] is not None:
            ed = p['ed']
            if code == 40:
                ed['r'] = fnum(val)
            elif code == 50:
                ed['a0'] = fnum(val)
            else:
                ed['a1'] = fnum(val)
            return
        return


def _edge_pts(ed, n=20):
    """HATCH 边界边 → 折线点。line / arc / ellipse 都支持；spline 只连两端。

    ★ DXF 对 ccw=0 的弧/椭圆边，50/51 存的是**补角**（360-angle）：
      真实起点 = 360-51、真实终点 = 360-50（ezdxf ArcEdge.load_tags 原话）。
      以前直接按 a0→a1 递减画，等于把这段弧反着扫 300 多度，边界环被拉飞。
    """
    t = ed.get('type')
    if t == 1:
        p1, p2 = ed.get('p1'), ed.get('p2')
        if p1 and p2 and None not in p1 and None not in p2:
            return [(p1[0], p1[1]), (p2[0], p2[1])]
        return []
    if t in (2, 3):
        c = ed.get('c')
        if not c or None in c:
            return []
        deg0 = ed.get('a0')
        deg1 = ed.get('a1')
        deg0 = 0.0 if deg0 is None else deg0
        deg1 = 360.0 if deg1 is None else deg1
        if not ed.get('ccw', 1):
            # 顺时针在 DXF 里是补角存储：真实起止 = 360-end / 360-start
            deg0, deg1 = 360.0 - deg1, 360.0 - deg0
        a0 = math.radians(deg0)
        a1 = math.radians(deg1)
        while a1 <= a0:
            a1 += 2 * math.pi
        if t == 2:
            r = ed.get('r')
            if not r:
                return []
            out = [(c[0] + r * math.cos(a0 + (a1 - a0) * i / n),
                    c[1] + r * math.sin(a0 + (a1 - a0) * i / n)) for i in range(n + 1)]
            # ★ ccw=0：DXF 存的是补角，按补角算出来的弧与相邻边方向相反，
            #   必须反过来接（等价 ezdxf 的 real_start_point/real_end_point），
            #   否则边界环会跨过缺口直连 → 填充出现"三角面"。
            if not ed.get('ccw', 1):
                out.reverse()
            return out
        mv = ed.get('p2')
        if not mv or None in mv:
            return []
        # ★ 11/21 是「相对中心的长轴向量」，不是绝对点 —— 不能再减一次中心
        ax, ay = mv[0], mv[1]
        major = math.hypot(ax, ay)
        if major <= 0:
            return []
        ratio = ed.get('r') or 1.0
        minor = major * ratio
        phi = math.atan2(ay, ax)
        # ★ 50/51 是「相对长轴的夹角」，要换成椭圆参数角：tan(param)=tan(angle)/ratio
        #   （ezdxf math.angle_to_param）
        p0 = math.atan2(math.sin(a0) / ratio, math.cos(a0))
        p1 = math.atan2(math.sin(a1) / ratio, math.cos(a1))
        while p1 <= p0:
            p1 += 2 * math.pi
        out = []
        for i in range(n + 1):
            a = p0 + (p1 - p0) * i / n
            out.append((c[0] + major * math.cos(a) * math.cos(phi)
                        - minor * math.sin(a) * math.sin(phi),
                        c[1] + major * math.cos(a) * math.sin(phi)
                        + minor * math.sin(a) * math.cos(phi)))
        if not ed.get('ccw', 1):
            out.reverse()              # 同 ARC：ccw=0 时接边方向相反
        return out
    p1, p2 = ed.get('p1'), ed.get('p2')
    if p1 and p2 and None not in p1 and None not in p2:
        return [(p1[0], p1[1]), (p2[0], p2[1])]
    return []


def hatch_loops(e):
    """HATCH → 闭合环列表（世界坐标，未做块变换）。结果缓存在 hp['_loops']。"""
    hx = e.hp
    if hx is None:
        return []
    if hx.get('_loops') is not None:
        return hx['_loops']
    loops = []
    for p in hx.get('paths', ()):
        pts = []
        if p['edge']:
            for ed in p['edges']:
                seg = _edge_pts(ed)
                if seg:
                    pts.extend(seg)
        else:
            v = [(q[0], q[1]) for q in p['pts'] if q[0] is not None and q[1] is not None]
            nv = len(v)
            if nv >= 2:
                cnt = nv if p.get('closed') else nv - 1
                for i in range(cnt):
                    pts.extend(bulge_arc(v[i], v[(i + 1) % nv],
                                         p['bulges'][i] if i < len(p['bulges']) else 0.0))
        if len(pts) >= 3:
            if pts[0] != pts[-1]:
                pts.append(pts[0])
            loops.append(pts)
    kept, dropped = list(loops), []
    if hx.get('solid'):
        kept, dropped = filter_self_intersecting_loops(loops)
    for rec in dropped:
        bbox = rec.get('bbox') or (0, 0, 0, 0)
        print('  ⚠️ HATCH 自交边界已忽略: 图层 %s / 图案 %s / %d 点 / 自交 %d 处 / bbox (%.1f,%.1f)-(%.1f,%.1f)'
              % (e.layer, hx.get('name', '') or '-', rec.get('point_count', 0),
                 rec.get('self_intersections', 0), bbox[0], bbox[1], bbox[2], bbox[3]))
    hx['_loops'] = kept
    return kept


def _point_in_loops(pt, loops):
    """偶奇规则：点是否在环组内部（多环一起数穿越次数）。"""
    x, y = pt
    inside = False
    for loop in loops:
        n = len(loop)
        for i in range(n):
            x1, y1 = loop[i]
            x2, y2 = loop[(i + 1) % n]
            if (y1 > y) != (y2 > y):
                xi = x1 + (y - y1) * (x2 - x1) / (y2 - y1)
                if xi > x:
                    inside = not inside
    return inside


def _clip_line(p, d, loops):
    """直线 p + t·d 与环组的交，返回偶奇内部区间 [(t0,t1), …]。"""
    ts = []
    for loop in loops:
        n = len(loop)
        for i in range(n):
            a, b = loop[i], loop[(i + 1) % n]
            ex, ey = b[0] - a[0], b[1] - a[1]
            den = d[0] * ey - d[1] * ex
            if abs(den) < 1e-13:
                continue
            wx, wy = a[0] - p[0], a[1] - p[1]
            t = (wx * ey - wy * ex) / den
            # s 是「边 a→b 上的参数」：解 p+t·d = a+s·e → s = (w×d)/(d×e)，符号不能反
            s = (wx * d[1] - wy * d[0]) / den
            if -1e-9 <= s <= 1.0 + 1e-9:
                ts.append(t)
    if len(ts) < 2:
        return []
    ts.sort()
    out = []
    for i in range(len(ts) - 1):
        t0, t1 = ts[i], ts[i + 1]
        if t1 - t0 < 1e-7:
            continue
        tm = (t0 + t1) * 0.5
        if _point_in_loops((p[0] + d[0] * tm, p[1] + d[1] * tm), loops):
            out.append((t0, t1))
    return out


def _dash_runs(dash, s0, s1, dot=0.0):
    """图案线虚线段：>0 画、<0 空、0 = **点**（AutoCAD 的 dot）。

    ★ 0 长度段不能直接跳过：`加气混凝土` 这类纹理的图案线是「点 + 1200 空」，
      跳过就整块墙一条线都没有（本图 37/37 个加气混凝土填充全空）。
    """
    period = sum(abs(v) for v in dash)
    if period <= 1e-9:
        return [(s0, s1)]
    out = []
    i0 = int(math.floor(s0 / period))
    i1 = int(math.ceil(s1 / period))
    if i1 - i0 > 4000:
        return [(s0, s1)]
    for i in range(i0, i1 + 1):
        s = i * period
        for v in dash:
            if v > 0:
                a = max(s, s0)
                b = min(s + v, s1)
                if b > a:
                    out.append((a, b))
                s += v
            elif v < 0:
                s += -v
            else:
                if dot > 0 and s0 <= s <= s1:
                    out.append((max(s0, s - dot * 0.5), min(s1, s + dot * 0.5)))
    return out


def _hatch_segments(hx, loops, px):
    """图案填充 → 线段列表；px = 每像素多少绘图单位。

    返回 None 表示「太密/太多」，调用方按实心填充处理（等价于打印时的效果）。
    """
    bb = bbox_of([q for lp in loops for q in lp])
    if bb is None:
        return []
    segs = []
    dot = max(px * 0.22, 0.5)         # 点的可见长度：只占 1/4 像素，靠圆头 + 抗锯齿成"点"
    for ln in hx.get('plines', ()):
        ox, oy = ln['o']
        om2 = ox * ox + oy * oy
        if om2 < 1e-12:
            continue
        if math.sqrt(om2) < max(px * 1.2, 1e-9):
            return None
        a = math.radians(ln['a'])
        d = (math.cos(a), math.sin(a))
        bx, by = ln['b']
        # ★ k = 「过该点的图案线」的序号，必须用叉积求：k = ((q-b)×d) / (o×d)。
        #   当偏移**不垂直于**线方向时（如 30° 线 + 水平偏移），点积写法
        #   ((q-b)·o)/|o|² 会严重少算 k 的范围 → 大多数图案线被漏掉（整块墙空）。
        den = ox * d[1] - oy * d[0]
        if abs(den) < 1e-12:          # 偏移与线方向平行：退化图案，画不出来
            continue
        ks = [((cx - bx) * d[1] - (cy - by) * d[0]) / den
              for cx, cy in ((bb[0], bb[1]), (bb[2], bb[1]),
                             (bb[2], bb[3]), (bb[0], bb[3]))]
        k0 = int(math.floor(min(ks))) - 1
        k1 = int(math.ceil(max(ks))) + 1
        if k1 - k0 > HATCH_MAX_LINES:
            return None
        dash = ln.get('dash') or ()
        period = sum(abs(v) for v in dash)
        for k in range(k0, k1 + 1):
            x0, y0 = bx + k * ox, by + k * oy
            for t0, t1 in _clip_line((x0, y0), d, loops):
                if period > 1e-9:
                    ph = (x0 - bx) * d[0] + (y0 - by) * d[1]
                    for u0, u1 in _dash_runs(dash, ph + t0, ph + t1, dot):
                        segs.append(((x0 + d[0] * (u0 - ph), y0 + d[1] * (u0 - ph)),
                                     (x0 + d[0] * (u1 - ph), y0 + d[1] * (u1 - ph))))
                        if len(segs) > HATCH_MAX_SEGS:
                            return None
                else:
                    segs.append(((x0 + d[0] * t0, y0 + d[1] * t0),
                                 (x0 + d[0] * t1, y0 + d[1] * t1)))
                    if len(segs) > HATCH_MAX_SEGS:
                        return None
    return segs


def _fill_evenodd(mask, loops, minx, maxy, scale, W, H):
    """把环组按 DXF 的偶奇规则栅格化进 bool 掩膜（行列与出图像素一一对应）。

    ★ 不能用 matplotlib 的 PathPatch（nonzero 环绕数）：这张图里有多个互相重叠的
      「外边界」路径，nonzero 会把重叠部分涂黑；偶奇才是 HATCH 的规则。
    """
    import numpy as np  # noqa: F401  (类型仅用于提示，mask 由调用方传入)
    edges = []
    ymin, ymax = 1e30, -1e30
    for lp in loops:
        pts = [((x - minx) / scale, (maxy - y) / scale) for x, y in lp]
        for i in range(len(pts) - 1):
            x1, y1 = pts[i]
            x2, y2 = pts[i + 1]
            edges.append((x1, y1, x2, y2))
            if y1 < ymin:
                ymin = y1
            if y1 > ymax:
                ymax = y1
            if y2 < ymin:
                ymin = y2
            if y2 > ymax:
                ymax = y2
    if not edges:
        return
    r0 = max(0, int(math.floor(ymin)))
    r1 = min(H - 1, int(math.ceil(ymax)))
    for y in range(r0, r1 + 1):
        yc = y + 0.5
        xs = []
        for x1, y1, x2, y2 in edges:
            if (y1 > yc) != (y2 > yc):
                xs.append(x1 + (yc - y1) * (x2 - x1) / (y2 - y1))
        if len(xs) < 2:
            continue
        xs.sort()
        for i in range(0, len(xs) - 1, 2):
            a = int(math.floor(xs[i] + 0.5))
            b = int(math.floor(xs[i + 1] + 0.5))
            if b > a:
                mask[y, max(0, a):min(W, b)] = True


def _xform_hatch(hx, xf):
    """块内填充：边界环由调用方变换；这里变换图案基线（角度/基点/偏移/线型）。"""
    ins, sx, sy, rot, base = xf
    c, s = math.cos(math.radians(rot)), math.sin(math.radians(rot))
    k = (abs(sx) + abs(sy)) / 2.0
    pl = []
    for ln in hx.get('plines', ()):
        b = xform([ln['b']], ins, sx, sy, rot, base)[0]
        vx, vy = ln['o'][0] * sx, ln['o'][1] * sy
        pl.append({'a': ln['a'] + rot, 'b': (b[0], b[1]),
                   'o': (vx * c - vy * s, vx * s + vy * c),
                   'dash': [v * k for v in (ln.get('dash') or ())]})
    return pl


# ---------------- SPLINE ----------------
# ★ 以前 SPLINE 只登记、不绘制 —— 本图 `WALL` 层有 239 条样条墙（14F 里 20 条，
#   最大 7.8×5.7 m），实测只有 5.6% 的采样点被 LINE/ARC/POLYLINE 覆盖，
#   即这些墙是**独立几何**，不画 = 整类墙消失（用户说的「另一种类型的墙」）。

def _sp_new():
    return {'deg': 3, 'flags': 0, 'knots': [], 'ctrl': [], 'w': [], 'fit': []}


def _sp_tag(sp, code, val):
    """SPLINE 组码：70 标志 / 71 次数 / 40 节点 / 10,20 控制点 / 42 权重 / 11,21 拟合点。"""
    if code == 70:
        sp['flags'] = inum(val) or 0
    elif code == 71:
        sp['deg'] = inum(val) or 3
    elif code == 40:
        sp['knots'].append(fnum(val) or 0.0)
    elif code == 10:
        sp['ctrl'].append([fnum(val), None])
    elif code == 20:
        if sp['ctrl'] and sp['ctrl'][-1][1] is None:
            sp['ctrl'][-1][1] = fnum(val)
    elif code == 42:
        sp['w'].append(fnum(val) or 1.0)
    elif code == 11:
        sp['fit'].append([fnum(val), None])
    elif code == 21:
        if sp['fit'] and sp['fit'][-1][1] is None:
            sp['fit'][-1][1] = fnum(val)


def _de_boor(ctrl, w, knots, deg, n):
    """NURBS 求值（de Boor），返回 n+1 个点。"""
    p = len(ctrl)
    if p < deg + 1 or len(knots) < p + deg + 1:
        return []
    t0, t1 = knots[deg], knots[p]
    if t1 <= t0:
        return []
    if not w or len(w) < p:
        w = [1.0] * p
    out = []
    for i in range(n + 1):
        t = t0 + (t1 - t0) * i / n
        if i == n:
            t = t1 - 1e-9 * (t1 - t0)
        k = deg
        while k < p - 1 and t >= knots[k + 1]:
            k += 1
        d = [[ctrl[j][0] * w[j], ctrl[j][1] * w[j], w[j]] for j in range(k - deg, k + 1)]
        for r in range(1, deg + 1):
            for j in range(deg, r - 1, -1):
                idx = j + k - deg
                den = knots[idx + deg - r + 1] - knots[idx]
                a = 0.0 if abs(den) < 1e-12 else (t - knots[idx]) / den
                for m in range(3):
                    d[j][m] = (1.0 - a) * d[j - 1][m] + a * d[j][m]
        x, y, ww = d[deg]
        out.append((x / ww, y / ww) if abs(ww) > 1e-12 else (x, y))
    return out


def spline_pts(e, step=80.0):
    """SPLINE → 折线点。控制点 + 节点齐全时走 NURBS，否则用拟合点/控制点多边形。"""
    sp = e.sp
    if sp is None:
        return None
    ctrl = [(p[0], p[1]) for p in sp['ctrl'] if p[0] is not None and p[1] is not None]
    knots = sp['knots']
    deg = sp['deg'] or 3
    if len(ctrl) >= deg + 1 and len(knots) >= len(ctrl) + deg + 1:
        L = sum(math.hypot(ctrl[i + 1][0] - ctrl[i][0], ctrl[i + 1][1] - ctrl[i][1])
                for i in range(len(ctrl) - 1))
        n = int(max(16, min(600, L / max(step, 1e-9))))
        pts = _de_boor(ctrl, sp['w'], knots, deg, n)
        if len(pts) >= 2:
            return pts
    fit = [(p[0], p[1]) for p in sp['fit'] if p[0] is not None and p[1] is not None]
    if len(fit) >= 2:
        return fit
    return ctrl if len(ctrl) >= 2 else None


class Ent(object):
    __slots__ = ('t', 'layer', 'color', 'pts', 'flags', 'text', 'h', 'rot', 'r',
                 'a1', 'sx', 'sy', 'block', 'truecolor', 'blist', 'ha', 'va', 'hp', 'sp',
                 'attr_owner', 'ext')

    def __init__(self, t):
        self.t = t
        self.layer = ''
        self.color = None          # 62：None / 0 = BYLAYER / BYBLOCK
        self.pts = []
        self.flags = 0
        self.text = ''
        self.h = None              # 文字字高
        self.rot = 0.0             # 50 旋转角 / ARC 起始角
        self.r = None              # CIRCLE / ARC 半径
        self.a1 = None             # 51 ARC 终止角
        self.sx = None             # 41 INSERT 缩放
        self.sy = None             # 42
        self.block = ''
        self.truecolor = None
        self.blist = []            # LWPOLYLINE 每个顶点的凸度
        self.ha = None             # TEXT/ATTRIB: 72 水平对齐; MTEXT: 71 附着点
        self.va = None             # TEXT/ATTRIB: 73 垂直对齐
        self.hp = None             # HATCH 载荷（见 _hatch_new）
        self.sp = None             # SPLINE 载荷（见 _sp_new）
        self.attr_owner = ''       # ATTRIB 属于哪个 INSERT 的块名（块被排除时属性也要一起甩掉）
        self.ext = None            # 210/220/230 挤出方向（OCS）：目前只处理 (0,0,-1) 镜像


def scan(path, on_entity, layers, styles, blocks, census, poly_ref):
    """流式扫一遍 DXF：组码行 + 值行成对（偶数行才是组码）。

    on_entity(ent) 只对 ENTITIES 段的实体调用；表与块定义在这里统一解析。
    """
    sec = None
    cur = None
    blk = None
    in_block = False
    inside_entities = False
    in_embedded = False       # 101 = Embedded Object：之后的组码属于内嵌对象，不能当实体属性
    attr_owner = ['']         # ENTITIES 段里「上一条 INSERT 的块名」=> 后续 ATTRIB 的归属

    def finish(e):
        if e is None:
            return
        # ★ ATTRIB 是挂在 INSERT 上的属性文字，不是独立实体。不记归属的话，
        #   块被 --exclude-blocks 甩掉后它的属性（常是大号「护士站/一提四箱」）还会单独画出来。
        if inside_entities:
            if e.t == 'ATTRIB':
                e.attr_owner = attr_owner[0]
            elif e.t == 'INSERT':
                attr_owner[0] = e.block
            else:
                attr_owner[0] = ''
        if e.t == 'BLOCK':
            if blk is not None:
                blk['name'] = e.block
                blk['base'] = tuple(e.pts[0]) if e.pts and e.pts[0][0] is not None else (0.0, 0.0)
                blk['layer'] = e.layer
            return
        if e.t == 'VERTEX':
            ow = poly_ref.get('e')
            if ow is not None and e.pts:
                ow.pts.extend([p for p in e.pts if p[0] is not None and p[1] is not None])
            return
        if e.t == 'SEQEND':
            poly_ref['e'] = None
            attr_owner[0] = ''
            return
        if in_block and blk is not None:
            if e.t in DRAWABLE:
                blk['ents'].append(e)
            else:
                census['块内未绘制:' + e.t] += 1
            return
        if inside_entities:
            on_entity(e)
            return
        if sec == 'TABLES':
            if e.t == 'LAYER' and e.block:
                layers[e.block] = e.color
            elif e.t == 'STYLE' and e.block:
                styles[e.block] = e.h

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
                finish(cur)
                cur = None
                in_embedded = False
                name = dec(val)
                if name == 'SECTION':
                    hl = fh.readline()
                    vl2 = fh.readline()
                    sec = dec(vl2.strip()).upper() if vl2 else None
                    continue
                if name == 'ENDSEC':
                    sec = None
                    inside_entities = False
                    continue
                if sec == 'BLOCKS':
                    inside_entities = False
                    if name == 'BLOCK':
                        blk = {'name': '', 'base': (0.0, 0.0), 'layer': '', 'ents': []}
                        blocks.append(blk)
                        in_block = True
                        cur = Ent('BLOCK')
                    elif name == 'ENDBLK':
                        in_block = False
                        blk = None
                    elif in_block:
                        cur = Ent(name)
                    continue
                if sec == 'TABLES':
                    inside_entities = False
                    cur = Ent(name)
                    continue
                if sec == 'ENTITIES':
                    inside_entities = True
                    cur = Ent(name)
                    if name == 'POLYLINE':
                        poly_ref['e'] = cur
                    continue
                inside_entities = False
                continue

            if cur is None:
                continue
            if code == 101:
                # MTEXT 的内嵌对象（如公式/字段）从这里开始，内含的 40/10/20 等组码
                # 属于子结构；不跳过会把参考宽度 3839 当成字高（实测「医疗街」字大 8.5 倍）。
                in_embedded = True
                continue
            if in_embedded:
                continue

            t = cur.t
            if t == 'HATCH' and code not in (8, 62, 420):
                # HATCH 的组码语义和其它实体大量冲突（70=实体填充 / 72=凸度或边类型 /
                # 42=凸度 / 41=图案比例 / 2=图案名 / 40=半径 …），必须单独解析。
                if cur.hp is None:
                    cur.hp = _hatch_new()
                _hatch_tag(cur.hp, code, val)
                continue
            if t == 'SPLINE' and code not in (8, 62, 420):
                # SPLINE 的 40=节点（不是半径/字高）、10/20=控制点、11/21=拟合点、
                # 42=权重（不是凸度），也必须单独解析。
                if cur.sp is None:
                    cur.sp = _sp_new()
                _sp_tag(cur.sp, code, val)
                continue
            if code == 8:
                cur.layer = dec(val.strip())
            elif code == 62:
                cur.color = inum(val)
            elif code == 420:
                cur.truecolor = inum(val)
            elif code == 70:
                v = inum(val)
                if v is not None:
                    cur.flags = v
            elif code in PX.get(t, ()):
                cur.pts.append([fnum(val), None])
            elif code in PY.get(t, ()):
                if cur.pts and cur.pts[-1][1] is None:
                    cur.pts[-1][1] = fnum(val)
                else:
                    cur.pts.append([None, fnum(val)])
            elif code in (72, 73) and t in TEXTLIKE:
                v = inum(val)
                if v is not None:
                    if t == 'MTEXT':
                        pass          # MTEXT 的 72 是绘制方向，不是对齐；附着点看 71
                    elif code == 72:
                        cur.ha = v
                    else:
                        cur.va = v
            elif code == 71 and t == 'MTEXT':
                cur.ha = inum(val)     # MTEXT 附着点 1~9
            elif code == 40:
                if t in TEXTLIKE:
                    cur.h = fnum(val)
                elif t in ('CIRCLE', 'ARC', 'ELLIPSE'):
                    cur.r = fnum(val)
            elif code == 41:
                if t == 'INSERT':
                    cur.sx = fnum(val)
                elif t == 'ELLIPSE':
                    cur.rot = fnum(val) or 0.0      # 起始参数
            elif code == 42:
                if t == 'INSERT':
                    cur.sy = fnum(val)
                elif t == 'ELLIPSE':
                    cur.a1 = fnum(val)              # 终止参数
                elif t in ('LWPOLYLINE', 'POLYLINE'):
                    v = fnum(val) or 0.0
                    while len(cur.blist) < len(cur.pts):
                        cur.blist.append(0.0)
                    if cur.blist:
                        cur.blist[-1] = v
            elif code == 50:
                cur.rot = fnum(val) or 0.0
            elif code == 51:
                cur.a1 = fnum(val)
            elif code in (210, 220, 230):
                # ★ 挤出方向（OCS 的 Az 轴）。CIRCLE/ARC 的圆心与起止角都是 OCS 值，
                #   210/220/230 = (0,0,-1) 时圆心 x 是镜像的（天正镜子块、CAD 镜像后常见）。
                #   不换算就当 WCS 用 → 整条弧跑到 x 取负的位置 → 被「框外」整条丢弃。
                #   （2026-11-02 某高校项目变配电室实测：7 条门弧静默丢失）
                if cur.ext is None:
                    cur.ext = [None, None, None]
                cur.ext[{210: 0, 220: 1, 230: 2}[code]] = fnum(val)
            elif code in (1, 3) and t in TEXTLIKE:
                cur.text += dec(val)
            elif code == 2:
                cur.block = dec(val.strip())
    finish(cur)
    return census


def ent_pts(e):
    """实体折线化；文字与 INSERT 返回 None。"""
    if e.t == 'SPLINE':
        return spline_pts(e)
    if e.t == 'LINE':
        p = [q for q in e.pts if q[0] is not None and q[1] is not None]
        return p if len(p) >= 2 else None
    if e.t == 'SOLID':
        p = [q for q in e.pts if q[0] is not None and q[1] is not None]
        if len(p) >= 4:
            return [p[0], p[1], p[3], p[2], p[0]]   # DXF SOLID 第 3/4 点顺序相反
        return p + [p[0]] if len(p) >= 3 else None
    if e.t == 'MLINE':
        p = [q for q in e.pts if q[0] is not None and q[1] is not None]
        return p if len(p) >= 2 else None
    if e.t in ('LWPOLYLINE', 'POLYLINE'):
        p = [q for q in e.pts if q[0] is not None and q[1] is not None]
        if len(p) < 2:
            return None
        if not any(e.blist):
            return p + [p[0]] if e.flags & 1 else p
        n = len(p)
        count = n if (e.flags & 1) else n - 1
        out = []
        for i in range(count):
            a, b = p[i], p[(i + 1) % n]
            seg = bulge_arc(a, b, e.blist[i] if i < len(e.blist) else 0.0)
            if out and seg and seg[0] == out[-1]:
                out.extend(seg[1:])
            else:
                out.extend(seg)
        return out if len(out) >= 2 else None
    if e.t in ('CIRCLE', 'ARC') and e.r and e.pts and e.pts[0][0] is not None:
        cx, cy = e.pts[0][0], e.pts[0][1]
        # ★ OCS → WCS：挤出方向 (0,0,-1) 时 x 镜像、角度按 180°-θ 翻转、起止互换。
        #   漏换算会把弧放到 x 取负的位置（实测 7 条门弧整条丢失）。
        mirrored = (e.ext is not None and e.ext[2] is not None and e.ext[2] < 0
                    and abs(e.ext[0] or 0.0) < 1e-9 and abs(e.ext[1] or 0.0) < 1e-9)
        if mirrored:
            cx = -cx
        n = 64
        if e.t == 'CIRCLE':
            return [(cx + e.r * math.cos(2 * math.pi * i / n),
                     cy + e.r * math.sin(2 * math.pi * i / n)) for i in range(n + 1)]
        a0 = e.rot or 0.0
        a1 = e.a1 if e.a1 is not None else a0 + 360.0
        while a1 <= a0:
            a1 += 360.0
        if mirrored:
            a0, a1 = 180.0 - a1, 180.0 - a0
        span = math.radians(a1 - a0)
        return [(cx + e.r * math.cos(math.radians(a0) + span * i / n),
                 cy + e.r * math.sin(math.radians(a0) + span * i / n)) for i in range(n + 1)]
    if e.t == 'ELLIPSE' and len(e.pts) >= 2 and e.pts[0][0] is not None and e.pts[1][0] is not None:
        cx, cy = e.pts[0][0], e.pts[0][1]
        ax, ay = e.pts[1][0], e.pts[1][1]
        major = math.hypot(ax, ay)
        if major <= 0:
            return None
        minor = major * (e.r if e.r else 1.0)
        phi = math.atan2(ay, ax)
        p0 = e.rot or 0.0
        p1 = e.a1 if e.a1 is not None else p0 + 2 * math.pi
        while p1 <= p0:
            p1 += 2 * math.pi
        n = 64
        out = []
        for i in range(n + 1):
            t = p0 + (p1 - p0) * i / n
            out.append((cx + major * math.cos(t) * math.cos(phi)
                        - minor * math.sin(t) * math.sin(phi),
                        cy + major * math.cos(t) * math.sin(phi)
                        + minor * math.sin(t) * math.cos(phi)))
        return out
    return None


_TEXT_HA = {0: 'left', 1: 'center', 2: 'right', 3: 'left', 4: 'center', 5: 'center'}
_TEXT_VA = {0: 'baseline', 1: 'bottom', 2: 'center', 3: 'top'}
_MTEXT_ATT = {1: ('left', 'top'), 2: ('center', 'top'), 3: ('right', 'top'),
              4: ('left', 'center'), 5: ('center', 'center'), 6: ('right', 'center'),
              7: ('left', 'bottom'), 8: ('center', 'bottom'), 9: ('right', 'bottom')}


def text_anchor(e, ins, ins2):
    """文字锚点 + 对齐 → (点, ha, va)。

    ★ 以前一律用插入点 + `ha='left', va='baseline'`，**从不读对齐组码**，
      居中的文字会偏半个到一个字宽（1:20 下 6 位编号约 19 px/字 → 最大偏 100+ px）。
      这批 PNG 是喂给「设备点位视觉审查skill」当 `--bg-image` 的，
      而那份 skill 明确要求「文字取真实显示包围盒中心、禁止用 insertion point」→ 这里必须对齐口径。
    实测非默认对齐占比：连廊 138/3126、国际楼 204/11699、病房楼 63/2399。
    `72=3(aligned)/5(fit)` 不是简单锚点，按「左对齐 / 居中」近似处理（登记在案）。
    """
    if e.t == 'MTEXT':
        ha, va = _MTEXT_ATT.get(e.ha or 1, ('left', 'top'))
        return ins, ha, va
    hcode, vcode = (e.ha or 0), (e.va or 0)
    if (hcode or vcode) and ins2 is not None:
        return ins2, _TEXT_HA.get(hcode, 'left'), _TEXT_VA.get(vcode, 'baseline')
    return ins, 'left', 'baseline'


def ent_bbox(e):
    if e.t == 'HATCH':
        pts = [q for lp in hatch_loops(e) for q in lp]
        return bbox_of(pts) if pts else None
    p = ent_pts(e)
    if p is not None:
        return bbox_of(p)
    if e.pts and e.pts[0][0] is not None:
        return (e.pts[0][0], e.pts[0][1], e.pts[0][0], e.pts[0][1])
    return None


def xform(pts, ins, sx, sy, rot, base):
    """块内容到世界坐标：减基点、按 41/42 缩放、绕基点旋转、平移到插入点。"""
    out = []
    c = math.cos(math.radians(rot))
    s = math.sin(math.radians(rot))
    for p in pts:
        x = (p[0] - base[0]) * sx
        y = (p[1] - base[1]) * sy
        out.append((x * c - y * s + ins[0], x * s + y * c + ins[1]))
    return out


def main():
    ap = argparse.ArgumentParser(description='按外围框批量截图（1:N 底图）')
    ap.add_argument('dxf')
    ap.add_argument('outdir')
    ap.add_argument('--frame-layer', default='000_WK', help='外框所在图层（默认 000_WK）')
    ap.add_argument('--frame-color', default='any', help='外框索引色，any 或 1-255')
    ap.add_argument('--frame-minw', type=float, default=0.0)
    ap.add_argument('--frame-minh', type=float, default=0.0)
    ap.add_argument('--frame-maxw', type=float, default=0.0, help='0 = 不限')
    ap.add_argument('--frame-maxh', type=float, default=0.0, help='0 = 不限')
    ap.add_argument('--frame', default='', help='显式范围 x0,y0,x1,y1（给了就跳过自动拾取）')
    ap.add_argument('--nest-mode', default='auto', choices=['auto', 'outermost', 'all'],
                    help='auto：取成员最多的嵌套层级 + 该层尺寸最一致的组；'
                         'outermost：只留最外层；all：全留（仅去重）')
    ap.add_argument('--nest-level', type=int, default=-1, help='手工指定嵌套层级（0=最外层）')
    ap.add_argument('--extent', default='', help='选择范围 x0,y0,x1,y1：只保留窗口内的框')
    ap.add_argument('--extent-mode', default='inside', choices=['inside', 'center', 'intersect'])
    ap.add_argument('--scale', type=float, default=None,
                    help='出图比例分母，20 = 1:20（1px=20mm）。默认 20')
    ap.add_argument('--ratio', default='',
                    help='比例的另一种写法，如 "1:20" 或 "1:50"；与 --scale 等效，二选一')
    ap.add_argument('--dpi', type=float, default=100.0, help='换算字号/线宽用，不改变像素总数')
    ap.add_argument('--width-px', type=int, default=None,
                    help='直接指定每张图宽度；高度按框比例自动算，与 --scale/--ratio 互斥')
    ap.add_argument('--quality', choices=sorted(print_render.QUALITY_WIDTHS), default=None,
                    help='按档位指定每张图宽度；与 --scale/--ratio/--width-px 互斥')
    ap.add_argument('--render-dpi', type=float, default=600.0,
                    help='完整渲染（renderer=full）的 DPI，默认 600；fast 仍用 --dpi')
    ap.add_argument('--renderer', choices=['auto', 'fast', 'full'], default='auto',
                    help='auto=检测到 fast 不支持的实体时自动用完整渲染；默认 auto')
    ap.add_argument('--qa', choices=['off', 'warn', 'strict'], default='warn',
                    help='出图后检查空白/尺寸/颜色/墨量；默认 warn')
    ap.add_argument('--json-manifest', default='',
                    help='批量 JSON 清单路径；默认 <出图目录>/manifest.json')
    ap.add_argument('--layers', default='', help='只画这些图层（逗号分隔，空 = 全部）')
    ap.add_argument('--exclude-layers', default='',
                    help='排除这些图层（★ 对块内实体同样生效；子实体在层 0 时按块参照的层算）')
    ap.add_argument('--exclude-blocks', default='',
                    help='排除块名匹配的 INSERT（逗号分隔，支持 * 通配，如 "箱式物*"）；'
                         '用于甩掉塞在平面里、1:N 下必然糊成黑块的厂家图例块')
    ap.add_argument('--dense-threshold', type=float, default=0.85,
                    help='出图后查墨量：64px 方块内黑像素占比 >= 该值即告警（0 = 关闭）')
    ap.add_argument('--blocks', default='expand', choices=['expand', 'marker', 'skip'])
    ap.add_argument('--marker', type=float, default=500.0, help='marker 模式块十字臂长（mm）')
    ap.add_argument('--max-block-depth', type=int, default=4)
    ap.add_argument('--text', default='on', choices=['on', 'off'])
    ap.add_argument('--max-text', type=int, default=4000, help='每框最多绘制文字条数')
    ap.add_argument('--text-height-ratio', type=float, default=6.0,
                    help='同一图层文字字高超过中位数的该倍数时告警（0=关闭）；'
                         '用于发现 MTEXT/内嵌段导致的字号异常')
    ap.add_argument('--fly-ratio', type=float, default=3.0,
                    help='单段长度超过「框对角线 ×该倍数」判为异常长线段（飞线）')
    ap.add_argument('--drop-flying', action='store_true',
                    help='剔除异常长线段（默认照实绘制，只统计报警）')
    ap.add_argument('--color', action='store_true',
                    help='保留图形原索引色（白底下黄色等浅色会看不清，默认不用）')
    ap.add_argument('--no-light-fix', action='store_true',
                    help='白底时**不**自动压暗浅色（默认会压：黄/青/绿等压到与白底对比度≥3:1）')
    ap.add_argument('--bg', default='white', choices=['white', 'black'])
    ap.add_argument('--name-by', default='title', choices=['index', 'prefix', 'title'],
                    help='title=按框内图名判楼层（默认）；prefix=按编号前缀；index=序号')
    ap.add_argument('--building', default='',
                    help='楼栋名：给了就输出到 <outdir>/<楼栋>/，且图片名只写楼层（多楼栋各建一个文件夹）')
    ap.add_argument('--floor-map', default='',
                    help='人工指定楼层名，最高优先级。键=编号前缀（或 #框序号），如 "05=5-11F,07=12F"')
    ap.add_argument('--title-layers', default='PUB_TEXT,TEL_TITLE',
                    help='取图名用的图层（--name-by title 时生效）')
    ap.add_argument('--title-margin', type=float, default=15000.0,
                    help='图名常在框外正下方，按此边距(mm)向外找；0=只在框内找')
    ap.add_argument('--title-re',
                    default='平面图|公用层|共用层|机房层|设备层|夹层|屋顶层|屋面层',
                    help='图名匹配正则（默认只认「…平面图 / 公共层 / 机房层」这类面板标题）')
    ap.add_argument('--skip-empty', action='store_true',
                    help='框内几乎没有几何（设备版该处没有图）时不出图，只登记')
    ap.add_argument('--empty-min-lines', type=int, default=1,
                    help='几何段数 <= 该值判为「没有图」，配合 --skip-empty')
    ap.add_argument('--num-re', default=NUM_PATTERN,
                    help='房间编号正则（默认取 floor_naming.NUM_PATTERN = 2 字符字母数字前缀+4 位序号，或纯 6 位）。'
                         '别的项目编号体系不同时用它覆盖')
    ap.add_argument('--min-nums', type=int, default=0,
                    help='框内六位/字母编号少于该数就不出图（0=不限）。'
                         '★ 比 --skip-empty 更准：图纸的「空框」常常**有线条但没有编号**，'
                         '如连廊 `面积线` 层另一排 6 个空图框（各有线条、0 个编号）')
    ap.add_argument('--prefix', default='', help='文件名前缀（默认取 DXF 文件名）')
    ap.add_argument('--num-layers', default='000_位置编号', help='取编号前缀用的图层')
    ap.add_argument('--sort', default='x', choices=['x', 'y', 'area', 'none'])
    ap.add_argument('--max-px', type=float, default=3.0e8, help='单图像素上限，超过则跳过')
    ap.add_argument('--manifest', default='', help='清单 CSV（默认 <outdir>/frames.csv）')
    ap.add_argument('--dry-run', action='store_true', help='只列框，不出图')
    ap.add_argument('--margin', type=float, default=0.0,
                    help='出图范围在框基础上外扩多少 mm（默认 0；正数同时按比例扩大像素）')
    ap.add_argument('--with-frame', action='store_true',
                    help='在 PNG 上画出框线（框正好在裁剪边界上，要配合 --margin 才看得见）')
    ap.add_argument('--no-overwrite', action='store_true',
                    help='兼容旧参数；目标 PNG 已存在时拒绝覆盖（当前默认行为）')
    ap.add_argument('--overwrite', action='store_true',
                    help='显式允许覆盖已存在的同名 PNG')
    a = ap.parse_args()
    if a.no_overwrite and a.overwrite:
        print('[X] --no-overwrite 与 --overwrite 不能同时使用')
        return 2
    original_dxf = a.dxf
    source_path = Path(original_dxf).expanduser().resolve(strict=False)
    try:
        prepared = prepare_dxf_path(original_dxf)
    except Exception as exc:
        print('[X] 输入准备失败: %s' % exc)
        return 2
    a.dxf = str(prepared.path)

    scale_given = a.scale is not None or bool(a.ratio)
    if a.ratio:
        txt = a.ratio.strip().replace('：', ':').replace('\\', '/')
        try:
            if ':' in txt:
                num, _, den = txt.partition(':')
                ratio_scale = float(den) / float(num)
            else:
                ratio_scale = float(txt)
        except (ValueError, ZeroDivisionError):
            print('[X] 无法解析 --ratio %r，请用 "1:20" 或 "20" 这类写法' % a.ratio)
            return 2
        if a.scale is not None and abs(a.scale - ratio_scale) > 1e-9:
            print('[X] --scale %g 与 --ratio %s 冲突（前者=%g），只给一个'
                  % (a.scale, a.ratio, ratio_scale))
            return 2
        a.scale = ratio_scale
    if a.scale is None:
        a.scale = 20.0
    if a.scale <= 0:
        print('[X] 比例必须 > 0（1:N 里的 N）')
        return 2
    if a.width_px is not None and a.quality:
        print('[X] --width-px 与 --quality 只能给一个')
        return 2
    if (a.width_px is not None or a.quality) and scale_given:
        print('[X] --width-px / --quality 与 --scale / --ratio 互斥，只给一种尺寸口径')
        return 2
    if a.width_px is not None and a.width_px <= 0:
        print('[X] --width-px 必须 > 0')
        return 2
    if a.render_dpi <= 0:
        print('[X] --render-dpi 必须 > 0')
        return 2
    target_width = (
        a.width_px
        if a.width_px is not None
        else print_render.QUALITY_WIDTHS[a.quality]
        if a.quality
        else None
    )
    quality_label = 'custom' if a.width_px is not None else (a.quality or 'scale')
    try:
        unit_info = units.read_insunits(a.dxf)
    except Exception:
        unit_info = units.unit_info(0)
    try:
        source_sha256 = print_manifest.sha256_file(source_path)
    except OSError:
        source_sha256 = None
    only = set(s.strip() for s in a.layers.split(',') if s.strip())
    excl = set(s.strip() for s in a.exclude_layers.split(',') if s.strip())
    # 块名排除：按 glob 匹配（不区分大小写），支持 "箱式物*" 这类写法
    excl_blocks = [s.strip().lower() for s in a.exclude_blocks.split(',') if s.strip()]
    fmaxw = a.frame_maxw if a.frame_maxw > 0 else float('inf')
    fmaxh = a.frame_maxh if a.frame_maxh > 0 else float('inf')
    fcol = None if a.frame_color == 'any' else int(a.frame_color)
    num_layers = set(s.strip() for s in a.num_layers.split(',') if s.strip())
    title_layers = set(s.strip() for s in a.title_layers.split(',') if s.strip())
    title_re = re.compile(a.title_re) if a.title_re else None
    try:
        num_re = re.compile(a.num_re)
    except re.error as ex:
        print('[X] --num-re 不是合法正则：%s' % ex)
        return 2
    floor_map = {}
    for kv in (s for s in a.floor_map.split(',') if s.strip()):
        k, _, v = kv.partition('=')
        if not v:
            print('[X] --floor-map 格式应为 "键=楼层名,..."，如 "05=5-11F,07=12F"（收到 %r）' % kv)
            return 2
        floor_map[k.strip()] = v.strip()

    layers = {}
    styles = {}
    blocks = []
    census = collections.Counter()
    poly_ref = {'e': None}

    # ---------- pass 1：表 + 块定义 + 外框候选 ----------
    frames = []
    dropped = collections.Counter()

    def aci_of(e):
        """实体有效索引色：实体 62 优先，其次本体图层色（BYLAYER），最后 7。"""
        c = e.color
        if c is None or c == 0:
            c = layers.get(e.layer)
        return 7 if (c is None or c == 0) else abs(int(c))

    def p1(e):
        if e.t not in ('LWPOLYLINE', 'POLYLINE') or e.layer != a.frame_layer:
            return
        if fcol is not None and aci_of(e) != abs(fcol):
            return
        bb = bbox_of([p for p in e.pts if p[0] is not None and p[1] is not None])
        if bb is None:
            return
        w = bb[2] - bb[0]
        h = bb[3] - bb[1]
        if w < a.frame_minw or h < a.frame_minh or w > fmaxw or h > fmaxh:
            return
        frames.append(bb)

    scan(a.dxf, p1, layers, styles, blocks, census, poly_ref)

    if a.frame:
        x0, y0, x1, y1 = [float(v) for v in a.frame.split(',')]
        frames = [(min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))]
        picked = '显式 --frame'
    else:
        picked = '自动拾取图层 %s' % a.frame_layer

    # 去重（同包围盒，容差 1mm）
    uniq = []
    for f in sorted(frames, key=lambda b: -(b[2] - b[0]) * (b[3] - b[1])):
        if any(abs(f[0] - u[0]) <= 1 and abs(f[1] - u[1]) <= 1 and
               abs(f[2] - u[2]) <= 1 and abs(f[3] - u[3]) <= 1 for u in uniq):
            dropped['重复框'] += 1
            continue
        uniq.append(f)

    if not uniq:
        print('外框：%s -> 0 个' % picked)
        print('[X] 没有可用外框。先用 find_big_poly.py / dump_rects.py 确认框在哪一层、什么颜色。')
        print('    如果这张图本来就没有框、要整张出图，请改用流程 ⑤：')
        print('    python scripts/print_full.py <图.dxf> <输出.png> --quality print --bg black')
        return 1

    # 外围框：按「被多少个别的候选包含」算嵌套层级
    def contains(outer, inner):
        return (outer[0] <= inner[0] + 1 and outer[1] <= inner[1] + 1
                and outer[2] >= inner[2] - 1 and outer[3] >= inner[3] - 1)

    if a.nest_mode == 'all':
        frames = list(uniq)
    else:
        depth = [sum(1 for j, u in enumerate(uniq) if u is not f and contains(u, f))
                 for f in uniq]
        buckets = collections.defaultdict(list)
        for d, f in zip(depth, uniq):
            buckets[d].append(f)
        for d in sorted(buckets):
            print('  嵌套层级 %d：%d 个（例 %s）'
                  % (d, len(buckets[d]),
                     unit_info.size_label(
                         buckets[d][0][2] - buckets[d][0][0],
                         buckets[d][0][3] - buckets[d][0][1],
                     )))
        if a.nest_level >= 0:
            level = a.nest_level
        elif a.nest_mode == 'outermost':
            level = 0
        elif len(buckets.get(0, [])) >= 2:
            level = 0                       # 最外层就是成组的外框（000_WK 这类图层）
        else:
            level = max(sorted(buckets), key=lambda d: (len(buckets[d]), -d))
        pool = buckets.get(level, [])
        bigger = [d for d in buckets if d != level and len(buckets[d]) > len(pool)]
        if bigger and a.nest_level < 0:
            print('  提示：层级 %s 的框比选用的层级 %d 更多；若第 0 层是总面积线/图纸图框，'
                  '用 --nest-level %d 或 --nest-mode all 配合尺寸过滤。'
                  % (','.join(str(d) for d in sorted(bigger)), level, min(bigger)))
        dropped['非选用层级'] += len(uniq) - len(pool)
        frames = pool

    if a.extent:
        ex0, ey0, ex1, ey1 = [float(v) for v in a.extent.split(',')]
        ext = (min(ex0, ex1), min(ey0, ey1), max(ex0, ex1), max(ey0, ey1))
        out = []
        for f in frames:
            if a.extent_mode == 'inside':
                ok = f[0] >= ext[0] and f[1] >= ext[1] and f[2] <= ext[2] and f[3] <= ext[3]
            elif a.extent_mode == 'center':
                cx, cy = (f[0] + f[2]) / 2.0, (f[1] + f[3]) / 2.0
                ok = ext[0] <= cx <= ext[2] and ext[1] <= cy <= ext[3]
            else:
                ok = hits(f, ext)
            if ok:
                out.append(f)
            else:
                dropped['范围外'] += 1
        frames = out

    if a.sort == 'x':
        frames.sort(key=lambda f: (f[0], f[1]))
    elif a.sort == 'y':
        frames.sort(key=lambda f: (-f[3], f[0]))
    elif a.sort == 'area':
        frames.sort(key=lambda f: -(f[2] - f[0]) * (f[3] - f[1]))

    print('外框：%s -> %d 个' % (picked, len(frames)))
    if dropped:
        print('  过滤：' + '，'.join('%s %d' % (k, v) for k, v in sorted(dropped.items())))
    if not frames:
        print('[X] 没有可用外框。先用 find_big_poly.py / dump_rects.py 确认框在哪一层。')
        print('    如果这张图本来就没有框、要整张出图，请改用流程 ⑤：')
        print('    python scripts/print_full.py <图.dxf> <输出.png> --quality print --bg black')
        return 1

    # ---------- pass 2：框内几何 ----------
    keep = []
    skipped = collections.Counter()
    outside = [0]

    # ★★ 顶层 INSERT 绝不能用「插入点单点」判它落不落在框内（2026-09-28 国际楼实测丢图）。
    #   建筑底图块常见形态：**插入点在楼层框外一点点、块内容跨满整框**。
    #   国际楼 `1层底图`（7153 实体）插入点 (166146, 1201586)，落在 1F 框
    #   (182633…330709, 1080265…1196778) 的左上方框外 → 按单点判会被**整块丢弃**，
    #   出图就只剩文字和桥架、建筑全没了。
    #   这里给每个块预计算「内容 bbox（块内坐标，未变换）」，顶层 INSERT 用它判交。
    #   块定义缺失 / 空块 / 嵌套超深 → 返回 None，表示「判不了」，一律放行，
    #   交给 pass 3 的 sink 按展开后的真实 bbox 裁剪（宁可多展开，不可丢内容）。
    blkmap = {}
    _blk_ready = [False]

    def _ensure_blkmap():
        if not _blk_ready[0]:
            for b in blocks:
                if b['name'] and b['name'] not in blkmap:
                    blkmap[b['name']] = b
            _blk_ready[0] = True

    _ext_cache = {}

    def block_ext(name, depth=0):
        """块内容 bbox（块内坐标，未做插入变换）；算不出返回 None。"""
        if name in _ext_cache:
            return _ext_cache[name]
        if depth > 3:
            return None
        b = blkmap.get(name)
        pts = []
        if b is not None:
            for sub in b['ents']:
                if sub.t == 'INSERT':
                    ip = sub.pts[0] if sub.pts and sub.pts[0][0] is not None else None
                    e2 = block_ext(sub.block, depth + 1)
                    if ip is not None and e2 is not None:
                        sx = sub.sx or 1.0
                        sy = sub.sy or 1.0
                        pts.append((ip[0] + e2[0] * sx, ip[1] + e2[1] * sy))
                        pts.append((ip[0] + e2[2] * sx, ip[1] + e2[3] * sy))
                    elif ip is not None:
                        pts.append(ip)
                    continue
                for p in sub.pts:
                    if p[0] is not None and p[1] is not None:
                        pts.append((p[0], p[1]))
        r = bbox_of(pts)
        _ext_cache[name] = r
        return r

    def ent_bbox_w(e):
        """顶层实体的世界 bbox。INSERT = 插入点 + 块内容 bbox 变换；判不出返回 None。"""
        if e.t != 'INSERT':
            return ent_bbox(e)
        ins = e.pts[0] if e.pts and e.pts[0][0] is not None else None
        if ins is None:
            return None
        _ensure_blkmap()
        b = blkmap.get(e.block)
        if b is None:
            return None
        ext = block_ext(e.block)
        if ext is None:
            return None
        sx = e.sx or 1.0
        sy = e.sy or 1.0
        rot = e.rot or 0.0
        corners = xform([(ext[0], ext[1]), (ext[2], ext[1]),
                         (ext[2], ext[3]), (ext[0], ext[3])],
                        ins, sx, sy, rot, b['base'])
        return bbox_of(corners)

    # 图名常在框外正下方：这一圈里的「标题图层文字」也保留（仅用于判楼层，不画进图）
    ftboxes = [(f[0] - a.title_margin, f[1] - a.title_margin,
                f[2] + a.title_margin, f[3] + a.title_margin) for f in frames]

    def p2(e):
        if e.t not in DRAWABLE:
            skipped[e.t] += 1
            return
        # 属性文字跟着它所属的块走：块被排除/跳过，属性也一起不要
        if e.t == 'ATTRIB' and e.attr_owner:
            if excl_blocks and any(fnmatch.fnmatch(e.attr_owner.lower(), p) for p in excl_blocks):
                skipped['排除块属性:' + e.attr_owner] += 1
                return
            if a.blocks == 'skip':
                skipped['属性(块已跳过)'] += 1
                return
        if only and e.layer not in only:
            skipped['图层外:' + e.layer] += 1
            return
        if e.layer in excl:
            skipped['排除层:' + e.layer] += 1
            return
        if e.t in TEXTLIKE and a.text == 'off':
            skipped['文字关'] += 1
            return
        bb = ent_bbox_w(e)
        if e.t in TEXTLIKE and e.layer in title_layers and bb is not None \
                and any(hits(bb, g) for g in ftboxes):
            keep.append(e)
            return
        # bb is None = 块范围判不出 → 放行（不能凭单点丢弃整块）
        if bb is not None and not any(hits(bb, f) for f in frames):
            outside[0] += 1
            return
        keep.append(e)

    scan(a.dxf, p2, layers, styles, blocks, census, poly_ref)

    # ---------- 渲染器选择 ----------
    auto_unsupported = collections.Counter()
    for key, count in list(skipped.items()) + list(census.items()):
        name = key.split(':', 1)[1] if key.startswith('块内未绘制:') else key
        if not name or not name.isupper():
            continue
        if name in print_render.FAST_DRAWABLE or name in print_render.FAST_IGNORED:
            continue
        auto_unsupported[name] += count
    renderer_choice = print_render.choose_renderer(
        a.renderer, auto_unsupported
    )
    renderer_used = renderer_choice.name
    if renderer_used == 'full' and a.blocks == 'marker':
        print('[X] renderer=full 不支持 --blocks marker；请改 --blocks expand/skip，或 --renderer fast')
        return 2
    if renderer_choice.unsupported:
        print('渲染器: %s -> %s（fast 不支持: %s）'
              % (a.renderer, renderer_used,
                 '，'.join('%s %d' % item for item in renderer_choice.unsupported.items())))
    else:
        print('渲染器: %s -> %s' % (a.renderer, renderer_used))
    doc_full = None
    full_census = collections.Counter()
    if renderer_used == 'full':
        try:
            import ezdxf
            doc_full = ezdxf.readfile(a.dxf)
            full_census = print_render.entity_census(doc_full)
        except Exception as exc:
            print('[X] 完整渲染器读取 DXF 失败: %s' % exc)
            return 1

    def color_of(e, parent=None):
        """parent 是已经解析好的颜色（块内实体按 BYBLOCK 继承插入点颜色）。"""
        if not a.color:                      # 默认单色：白底黑线，等价天正单色出图
            return '#000000' if a.bg == 'white' else '#FFFFFF'
        c = e.color
        if c is None or c == 0:
            if parent:
                return parent
            c = layers.get(e.layer)
        if c is None or c == 0:
            c = 7
        col = ACI.get(abs(int(c)), '#000000')
        if a.bg == 'black':
            return '#FFFFFF' if col == '#000000' else col
        # ★ 白底：把浅色压暗到看得清（黑底那侧的对称处理见上一行）
        return col if a.no_light_fix else readable_on_white(col)

    def aci_e(e, parent_aci=None):
        """实体有效索引色（块内 BYBLOCK 继承插入点）。"""
        c = e.color
        if c == 0 and parent_aci:
            return parent_aci
        return aci_of(e)

    def fill_tone(e, col, parent_aci=None):
        """实心填充的**填充色**（线仍用 col）。

        ★ 单色模式不能把实心填充一律涂黑：本图 `H` 层有 158 个 ACI 251 的
          大面积实心填充（单块最大 41×16 m，合计 1675 m²），涂黑等于把整张
          平面图糊死。CAD 里它们是浅灰，灰度出图也应是浅灰 → 按原色明度做筛网。
        """
        if a.color:
            return col
        rgb = ACI.get(aci_e(e, parent_aci), '#000000')
        r, g, b = (int(rgb[i:i + 2], 16) for i in (1, 3, 5))
        lum = 0.299 * r + 0.587 * g + 0.114 * b
        # 白底：浅色→接近白、深色→最深 80% 黑；黑底反过来
        v = int(round(255 - (255 - lum) * 0.80)) if a.bg == 'white' else int(round(lum * 0.80))
        v = max(0, min(255, v))
        return '#%02X%02X%02X' % (v, v, v)

    def emit_marker(sink, p, col, size):
        sink(('line', [(p[0] - size, p[1]), (p[0] + size, p[1])], col))
        sink(('line', [(p[0], p[1] - size), (p[0], p[1] + size)], col))

    render_scale = a.scale

    def expand(e, depth, parent, sink, xf=None, parent_aci=None, parent_layer=None):
        """把实体（含块展开）交给 sink：('line', 点列, 颜色) / ('text', 参数, 颜色)。"""
        ins = e.pts[0] if e.pts and e.pts[0][0] is not None else None
        if xf is not None and ins is not None:
            ins = xform([ins], xf[0], xf[1], xf[2], xf[3], xf[4])[0]
        col = color_of(e, parent)
        if e.t == 'INSERT':
            if a.blocks == 'skip':
                skipped['INSERT(跳过)'] += 1
                return
            # ★ 块名排除：块内实体在 transform 之后才看得见层，只能整块甩掉
            if excl_blocks and e.block and \
                    any(fnmatch.fnmatch(e.block.lower(), p) for p in excl_blocks):
                skipped['排除块:' + e.block] += 1
                return
            if ins is None:
                return
            b = blkmap.get(e.block)
            if a.blocks == 'marker' or b is None or depth >= a.max_block_depth:
                if b is None and e.block:
                    skipped['块定义缺失:' + e.block] += 1
                emit_marker(sink, ins, col, a.marker)
                return
            sx = (e.sx if e.sx else 1.0) * (xf[1] if xf else 1.0)
            sy = (e.sy if e.sy else 1.0) * (xf[2] if xf else 1.0)
            rot = (e.rot or 0.0) + (xf[3] if xf else 0.0)
            for sub in b['ents']:
                expand(sub, depth + 1, col, sink, (ins, sx, sy, rot, b['base']),
                       aci_e(e, parent_aci), e.layer)
            return
        # ★ 块内实体也要走 --layers / --exclude-layers（2026-10-23 修：以前只在顶层 p2 过滤，
        #   块内实体一律照画，用户没法用排除层甩掉塞在块里的图例/填充）。
        #   层 0 的块内实体在 CAD 语义里继承块参照的层，这里按父层参与过滤。
        if xf is not None:
            eff_layer = e.layer if e.layer not in ('', '0') else (parent_layer or e.layer)
            if only and eff_layer not in only:
                skipped['图层外(块内):' + eff_layer] += 1
                return
            if eff_layer in excl:
                skipped['排除层(块内):' + eff_layer] += 1
                return
        if e.t == 'HATCH':
            loops = hatch_loops(e)
            if not loops:
                return
            hx = e.hp
            plines = hx.get('plines')
            if xf is not None:
                loops = [xform(lp, xf[0], xf[1], xf[2], xf[3], xf[4]) for lp in loops]
                plines = _xform_hatch(hx, xf)
            if hx.get('solid'):
                sink(('poly', loops, fill_tone(e, col, parent_aci)))
            else:
                segs = _hatch_segments({'plines': plines}, loops, render_scale)
                if segs is None:
                    # 图案比一个像素还密 / 线太多 → 按实心画（和打印出来一样）
                    sink(('poly', loops, fill_tone(e, col, parent_aci)))
                else:
                    for p0, p1 in segs:
                        sink(('hline', (p0, p1), col))
            sink(('geom', None, col))
            return
        if e.t in GEOM:
            pts = ent_pts(e)
            if pts and len(pts) >= 2:
                if xf is not None:
                    pts = xform(pts, xf[0], xf[1], xf[2], xf[3], xf[4])
                sink(('line', pts, col))
            return
        if e.t in TEXTLIKE and a.text == 'on' and ins is not None:
            h = e.h or styles.get('') or 300.0
            txt = mtext_plain(e.text) if e.t == 'MTEXT' else e.text
            # 第二对齐点（11/21）也要跟着块变换一起走
            ins2 = None
            if len(e.pts) >= 2 and e.pts[1] and e.pts[1][0] is not None:
                ins2 = list(e.pts[1])
                if xf is not None:
                    ins2 = xform([ins2], xf[0], xf[1], xf[2], xf[3], xf[4])[0]
            q, ha, va = text_anchor(e, ins, ins2)
            sink(('text', (q, txt, h * abs((xf[2] if xf else 1.0) or 1.0),
                           (e.rot or 0.0) + (xf[3] if xf else 0.0), e.layer, ha, va), col))

    # ---------- 出图 ----------
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    import numpy as np
    from matplotlib.collections import LineCollection
    from matplotlib.patches import Rectangle
    plt.rcParams['font.sans-serif'] = ['Microsoft YaHei', 'SimHei', 'DejaVu Sans']
    plt.rcParams['axes.unicode_minus'] = False

    def dense_tiles(path, tile=64, thresh=0.85, max_hits=5):
        """出图后查「墨量堆积」：返回 (命中方块数, [(px,py,黑占比), ...])。

        1:N 出图时，块里几毫米的细线/密到比 1px 还细的图案填充会各自占满 1px，
        几千条叠在几米内就糊成纯黑块（2026-10-23 4F「箱式物流」图例块实测 92% 黑）。
        这不是算错坐标，但必须**显式告警**并给出可操作的排除手段，不能静默出图。
        解不出 PNG（没装 Pillow / 解码失败）就返回 None，不影响出图。
        """
        return shared_dense_tiles(
            path,
            background=a.bg,
            tile=tile,
            threshold=thresh,
            max_hits=max_hits,
        )

    if not a.dry_run:
        os.makedirs(a.outdir, exist_ok=True)
    stem = a.prefix or os.path.splitext(os.path.basename(original_dxf))[0]
    # 多楼栋：给了楼栋名就输出到 <outdir>/<楼栋>/，图片名只写楼层
    building = a.building or a.prefix
    outdir = os.path.join(a.outdir, building) if building else a.outdir
    if not a.dry_run and building:
        os.makedirs(outdir, exist_ok=True)

    rows = []
    warnings = []
    qa_by_name = {}
    strict_qa_failures = []
    fly_total = [0]
    fly_by = collections.Counter()

    # ---------- 命名预扫 ----------
    def final_name(i):
        """框序号 → 最终文件名主体（与循环里用的规则必须一致）。"""
        lab = labels[i][0]
        if lab:
            return lab if building else ('%s_%s' % (stem, lab))
        return '框%02d' % i

    # 「机房层 = 最大数字层 + 1」必须跨框才知道，所以先扫一遍每框的 编号前缀 + 图名
    basis = []
    for f in frames:
        tm0 = a.title_margin
        ft0 = (f[0] - tm0, f[1] - tm0, f[2] + tm0, f[3] + tm0)
        nums0 = collections.Counter()
        title0 = ''
        ngeom = 0
        for e in keep:
            if e.t not in TEXTLIKE:
                # ⚠️ 这里必须用「插入点」口径（ent_bbox），**不能**用 ent_bbox_w：
                #    ngeom 是「该框里有没有平面图」的判据 —— 用来排除设备版里的空框，
                #    再据此算「机房层 = 最大数字层 + 1」。
                #    换成 ent_bbox_w 后，那些「bbox 覆盖整张图的大块」会与**每一个**框都相交，
                #    连空框都被算成"有图" → 病房楼空框(12F)被计入 → 机房层被算成 13F（应为 12F）。
                if hits(ent_bbox(e), f):
                    ngeom += 1
                continue
            if not e.pts or e.pts[0][0] is None:
                continue
            x, y = e.pts[0]
            if num_re.match((e.text or '').strip()) and f[0] <= x <= f[2] and f[1] <= y <= f[3]:
                nums0[(e.text or '').strip()[:2]] += 1
            if e.layer in title_layers and ft0[0] <= x <= ft0[2] and ft0[1] <= y <= ft0[3]:
                s = mtext_plain(e.text, ' ') if e.t == 'MTEXT' else (e.text or '')
                s = s.strip()
                if s and len(s) <= 40 and (title_re is None or title_re.search(s)) and len(s) > len(title0):
                    title0 = s
        dom0 = ''
        if nums0:
            top0 = nums0.most_common()
            if len(top0) == 1 or top0[1][1] < top0[0][1]:
                dom0 = top0[0][0]
        basis.append({'dom': dom0, 'title': title0, 'ng': ngeom})
        if ngeom <= a.empty_min_lines:
            skipped['空框(无平面图)'] += 1

    # 第一轮：先给「非机房层」定名，并统计最大数字层
    plan = []       # (label, src, s_title) 或 (None, '机房层', ...) 待定
    for i, b in enumerate(basis):
        s_title = short_title(b['title'])
        fl = title_to_floor(b['title']) if a.name_by == 'title' else ''
        k = '#%d' % i
        if k in floor_map:
            plan.append([floor_map[k], '人工指定(#%d)' % i, s_title])
        elif b['dom'] and b['dom'] in floor_map:
            plan.append([floor_map[b['dom']], '人工指定(前缀%s)' % b['dom'], s_title])
        elif fl == MACHINE:
            plan.append([None, '机房层(=最大层+1)', s_title])
        elif fl:
            plan.append([fl, '图名', s_title])
        elif b['dom']:
            plan.append([floor_label(b['dom']), '编号前缀', s_title])
        else:
            plan.append(['', '序号', s_title])

    mx = 0
    for idx, (lab, src0, _) in enumerate(plan):
        # 「最大数字层」只按真正有平面图的框算（排除设备版里没有图的空框）
        if lab and basis[idx]['ng'] > a.empty_min_lines:
            for n in re.findall(r'\d+', lab):
                mx = max(mx, int(n))
    for i, it in enumerate(plan):
        if it[0] is not None:
            continue
        # 机房层占位符
        if mx:
            it[0] = '%dF' % (mx + 1)
        else:
            # ★ 没有任何「数字层」可推算时不能硬算成 1F
            #   （只有一块框、且它是机房层时会踩到）
            #   回落到编号前缀；连前缀也没有就用「机房层」
            dom_i = basis[i]['dom']
            if dom_i:
                it[0] = floor_label(dom_i)
                it[1] = '机房层(无层可推,回落编号前缀 %s)' % dom_i
            else:
                it[0] = '机房层'
                it[1] = '机房层(无层可推,未定)'
    labels = [(it[0], it[1], it[2]) for it in plan]

    # ★★ 同名碰撞：会把已经画好的图**覆盖掉**（2026-09-30 实测：病房楼 8 框只落 7 张，
    #    真机房层被空框的 12F.png 覆盖）。这里在**渲染之前**判掉，宁可不出图也不静默丢。
    real_set = set(i for i in range(len(labels)) if basis[i]['ng'] > a.empty_min_lines)
    planned = collections.defaultdict(list)
    for i in range(len(frames)):
        planned[final_name(i)].append(i)
    hard_hit = {nm: ids for nm, ids in planned.items()
                if len([i for i in ids if i in real_set]) > 1}
    if hard_hit:
        print('[X] 有 %d 个楼层名被两个『真实层』同时占用 —— 继续出图会互相覆盖：' % len(hard_hit))
        for nm, ids in sorted(hard_hit.items()):
            print('      %-10s ← 框 %s（line %s）'
                  % (nm, ids, ', '.join(str(basis[i]['ng']) for i in ids)))
        print('   请用 --floor-map 指定，如 --floor-map "B1=B1,01=1F"（键＝编号前缀，也可用 "#5=5F" 指第 5 个框）')
        print('   本次未写出任何 PNG。')
        return 1
    name_override = {}
    for nm, ids in planned.items():
        reals = [i for i in ids if i in real_set]
        empties = [i for i in ids if i not in real_set]
        if reals and empties:
            for i in empties:
                name_override[i] = nm + '_空框'
            warnings.append('楼层名「%s」同时被真实层（框 %s）和空框（框 %s）占用：'
                            '空框改名为「%s_空框」以免覆盖真实层（无 --skip-empty 时会写出）'
                            % (nm, reals, empties, nm))
    written = set()
    overwrite_n = [0]
    if a.with_frame and not a.margin:
        warnings.append('--with-frame 未配合 --margin：框线正好压在图像边界上，只会看到半条')

    for i, f in enumerate(frames):
        mg = a.margin or 0.0
        vf = (f[0] - mg, f[1] - mg, f[2] + mg, f[3] + mg)   # 实际出图窗口
        if target_width is not None:
            W = int(target_width)
            H = int(round(W * (vf[3] - vf[1]) / (vf[2] - vf[0])))
            frame_scale = (vf[2] - vf[0]) / W
        else:
            W = int(round((vf[2] - vf[0]) / a.scale))
            H = int(round((vf[3] - vf[1]) / a.scale))
            frame_scale = a.scale
        render_scale = frame_scale
        if W <= 0 or H <= 0:
            warnings.append('框 %d 尺寸为 0，跳过' % i)
            continue
        if W * H > a.max_px:
            warnings.append('框 %d 输出 %d×%d px 超过 --max-px，跳过（调 --scale 或 --max-px）'
                            % (i, W, H))
            continue

        segs = collections.defaultdict(list)
        polys = collections.defaultdict(list)     # 实心填充：颜色 → [环组, …]
        hsegs = collections.defaultdict(list)     # 图案填充的线段（比实体线细）
        texts = []
        ttexts = []            # 图名候选：框内 + 框下方 --title-margin 范围
        nums = collections.Counter()
        nline = [0]
        fly = [0]
        flyrec = collections.Counter()
        limit = a.fly_ratio * math.hypot(f[2] - f[0], f[3] - f[1])
        tm = a.title_margin
        ft = (f[0] - tm, f[1] - tm, f[2] + tm, f[3] + tm)

        def sink(item, _f=vf, _ft=ft, _segs=segs, _polys=polys, _hsegs=hsegs,
                 _texts=texts, _ttexts=ttexts, _nums=nums, _nline=nline):
            if item[0] == 'poly':
                loops = item[1]
                bb = bbox_of([q for lp in loops for q in lp])
                if not hits(bb, _f):
                    return
                _polys[item[2]].append(loops)
                return
            if item[0] == 'hline':
                p0, p1 = item[1]
                mx, my = (p0[0] + p1[0]) * 0.5, (p0[1] + p1[1]) * 0.5
                if not (_f[0] <= mx <= _f[2] and _f[1] <= my <= _f[3]):
                    return
                _hsegs[item[2]].append(item[1])
                return
            if item[0] == 'geom':
                _nline[0] += 1
                return
            if item[0] == 'line':
                pts = item[1]
                if not hits(bbox_of(pts), _f):
                    return
                col = item[2]
                bad = False
                for j in range(len(pts) - 1):
                    x0, y0 = pts[j]
                    x1, y1 = pts[j + 1]
                    if math.hypot(x1 - x0, y1 - y0) > limit:
                        bad = True
                        fly[0] += 1
                        flyrec[col] += 1
                if bad and a.drop_flying:
                    run = [pts[0]]
                    for j in range(len(pts) - 1):
                        x0, y0 = pts[j]
                        x1, y1 = pts[j + 1]
                        if math.hypot(x1 - x0, y1 - y0) > limit:
                            if len(run) >= 2:
                                _segs[col].append(run)
                            run = [pts[j + 1]]
                        else:
                            run.append(pts[j + 1])
                    if len(run) >= 2:
                        _segs[col].append(run)
                else:
                    _segs[col].append(pts)
                _nline[0] += 1
                return
            q, txt, h, rot, lay, ha, va = item[1]
            if not (_f[0] <= q[0] <= _f[2] and _f[1] <= q[1] <= _f[3]):
                if _ft[0] <= q[0] <= _ft[2] and _ft[1] <= q[1] <= _ft[3]:
                    _ttexts.append((q[0], q[1], txt, h, rot, item[2], lay, ha, va))
                return
            _texts.append((q[0], q[1], txt, h, rot, item[2], lay, ha, va))
            _ttexts.append((q[0], q[1], txt, h, rot, item[2], lay, ha, va))
            if _nums is not None:
                s = txt.strip()
                if num_re.match(s):
                    _nums[s[:2]] += 1

        for e in keep:
            bb = ent_bbox_w(e)
            # 图名图层在「框 + --title-margin」内的文字也派发（只进图名候选，不画）
            # bb is None（块范围判不出）→ 不拦，直接展开
            if bb is not None and not hits(bb, vf):
                if not (e.t in TEXTLIKE and e.layer in title_layers and hits(bb, ft)):
                    continue
            expand(e, 0, None, sink)

        truncated = 0
        if len(texts) > a.max_text:
            truncated = len(texts) - a.max_text
            texts = texts[:a.max_text]
        text_outliers = []
        if a.text_height_ratio > 0:
            by_layer = collections.defaultdict(list)
            for item in texts:
                h = item[3]
                if h and h > 0:
                    by_layer[item[6]].append(item)
            for lay, items in by_layer.items():
                if len(items) < 5:
                    continue
                med = statistics.median(item[3] for item in items)
                if med <= 0:
                    continue
                for tx, ty, s, h, rot, col, _, ha, va in items:
                    if h > med * a.text_height_ratio or h < med / a.text_height_ratio:
                        text_outliers.append((tx, ty, s, h, med, lay))
                        if len(text_outliers) >= 5:
                            break
                if len(text_outliers) >= 5:
                    break

        dom = ''
        if nums:
            top = nums.most_common()
            if len(top) == 1 or top[1][1] < top[0][1]:
                dom = top[0][0]
        mixed = len(nums) > 1

        # 图名（面板标题）：判「这是几楼」比编号前缀更可靠
        # 只在「框内或框下方 --title-margin 内 + --title-layers 图层 + 匹配 --title-re」取最长的那个
        title = ''
        for (tx, ty, s, h, rot, col, lay, ha, va) in ttexts:
            t = s.strip()
            if not t or len(t) > 40 or lay not in title_layers:
                continue
            if title_re is not None and not title_re.search(t):
                continue
            if len(t) > len(title):
                title = t
        s_title = short_title(title)

        label, src = labels[i][0], labels[i][1]
        # 命名：有楼栋 → 只写楼层（多楼栋用文件夹区分）；无楼栋 → <前缀>_<楼层>
        name = name_override.get(i) or final_name(i)
        png = os.path.join(outdir, name + '.png')

        if a.skip_empty and nline[0] <= a.empty_min_lines:
            skipped['空框(按 --skip-empty 未出图)'] += 1
            warnings.append('框 %d 判为「该处没有平面图」（几何 %d 段），已按 --skip-empty 跳过：%s'
                            % (i, nline[0], name))
            rows.append([i, name, '(未出图)', f[0], f[1], f[2], f[3], round(f[2] - f[0], 1),
                         round(f[3] - f[1], 1), W, H, nline[0], len(texts),
                         sum(nums.values()), dom,
                         '空框未出图|图名:%s|命名来源:%s' % (title, src)])
            continue
        if a.min_nums and sum(nums.values()) < a.min_nums:
            skipped['空框(编号不足 --min-nums 未出图)'] += 1
            warnings.append('框 %d 只有 %d 个编号（< --min-nums %d），已跳过：%s'
                            % (i, sum(nums.values()), a.min_nums, name))
            rows.append([i, name, '(未出图)', f[0], f[1], f[2], f[3], round(f[2] - f[0], 1),
                         round(f[3] - f[1], 1), W, H, nline[0], len(texts),
                         sum(nums.values()), dom,
                         '编号不足未出图|图名:%s|命名来源:%s' % (title, src)])
            continue

        # 命名相关的告警放在「跳过」判定之后：空框不值得再报命名问题
        if not label:
            warnings.append('框 %d 未能判定楼层（既无编号前缀也无图名），回落「%s」' % (i, name))
        if s_title and dom and a.name_by == 'title' and not src.startswith('人工指定'):
            fl_pre = floor_label(dom)
            if fl_pre and norm_floor(s_title) != norm_floor(fl_pre) and not label.endswith(fl_pre):
                warnings.append('框 %d 图名「%s」与编号前缀「%s」不一致；命名 =「%s」（来源:%s）'
                                % (i, s_title, fl_pre, label, src))

        if a.dry_run:
            rows.append([i, name, png, f[0], f[1], f[2], f[3], round(f[2] - f[0], 1),
                         round(f[3] - f[1], 1), W, H, '', '', '', dom, 'dry-run'])
            print('  [%02d] %-28s %5d×%-5d px  %s  前缀:%-4s %-22s 来源:%s'
                  % (i, name + '.png', W, H,
                     unit_info.size_label(f[2] - f[0], f[3] - f[1]),
                     dom or '-', (title or '-')[:22], src))
            continue

        if os.path.exists(png):
            if not a.overwrite:
                skipped['已存在(未覆盖)'] += 1
                warnings.append('框 %d 目标文件已存在，未覆盖：%s；需覆盖时加 --overwrite'
                                % (i, png))
                rows.append([i, name, '(未覆盖)', f[0], f[1], f[2], f[3],
                             round(f[2] - f[0], 1), round(f[3] - f[1], 1), W, H,
                             nline[0], len(texts), sum(nums.values()), dom,
                             '已存在未覆盖|图名:%s|命名来源:%s' % (title, src)])
                continue
            overwrite_n[0] += 1

        if name in written:
            print('[X] 内部错误：本次运行已写过 %s.png，拒绝覆盖' % name)
            return 1
        written.add(name)
        if renderer_used == 'full':
            try:
                print_render.render_png(
                    doc_full,
                    print_render.Extent(vf[0], vf[1], vf[2], vf[3]),
                    png,
                    width_px=W,
                    height_px=H,
                    dpi=a.render_dpi,
                    background=a.bg,
                    mono=not a.color,
                    only_layers=only,
                    exclude_layers=excl,
                    exclude_blocks=excl_blocks,
                    text=a.text == 'on',
                    blocks=a.blocks,
                    frame_rect=f if a.with_frame else None,
                )
            except Exception as exc:
                print('[X] 框 %d 完整渲染失败: %s' % (i, exc))
                return 1
        else:
            fig = plt.figure(figsize=(W / a.dpi, H / a.dpi), dpi=a.dpi)
            ax = fig.add_axes([0, 0, 1, 1])
            bg = '#FFFFFF' if a.bg == 'white' else '#000000'
            fig.patch.set_facecolor(bg)
            ax.set_facecolor(bg)
            lw = max(0.35, 72.0 / a.dpi)
            # ★ 填充先画（在实体线下面）：实心填充按偶奇规则栅格化成掩膜再贴图
            for col, groups in polys.items():
                mask = np.zeros((H, W), bool)
                for loops in groups:
                    _fill_evenodd(mask, loops, f[0], f[3], frame_scale, W, H)
                if not mask.any():
                    continue
                rgba = np.zeros((H, W, 4), np.uint8)
                r, g, b = (int(col[i:i + 2], 16) for i in (1, 3, 5))
                rgba[mask] = (r, g, b, 255)
                ax.imshow(rgba, extent=(f[0], f[2], f[1], f[3]), origin='upper',
                          interpolation='nearest', zorder=1)
            # 图案填充：细线，比实体线再细一点；圆头让 0 长度段的「点」显示成圆点
            lw_h = max(0.22, lw * 0.5)
            for col, group in hsegs.items():
                if group:
                    ax.add_collection(LineCollection(group, colors=col, linewidths=lw_h,
                                                     antialiased=True, capstyle='round',
                                                     zorder=1.5))
            for col, group in segs.items():
                group = [g for g in group if len(g) >= 2]
                if group:
                    ax.add_collection(LineCollection(group, colors=col, linewidths=lw,
                                                     antialiased=True, zorder=2))
            if a.text == 'on':
                for (tx, ty, s, h, rot, col, lay, ha, va) in texts:
                    if not s.strip():
                        continue
                    # ★ 用实体自己的对齐（72/73 或 MTEXT 71），不再一律 left/baseline
                    ax.text(tx, ty, s, fontsize=max(0.5, h * 72.0 / (frame_scale * a.dpi)),
                            rotation=rot, rotation_mode='anchor', color=col,
                            ha=ha, va=va, clip_on=True)
            if a.with_frame:
                # 框线画在原框边界；--margin>0 时它落在图内，margin=0 时正好压在图边
                ax.add_patch(Rectangle((f[0], f[1]), f[2] - f[0], f[3] - f[1],
                                       fill=False, edgecolor='#D00000',
                                       linewidth=max(1.0, 2.0 * 72.0 / a.dpi),
                                       zorder=4))
            ax.set_xlim(vf[0], vf[2])
            ax.set_ylim(vf[1], vf[3])
            ax.set_aspect('auto')
            ax.axis('off')
            fig.savefig(png, dpi=a.dpi, facecolor=bg)
            plt.close(fig)

        with open(png, 'rb') as fh:
            head = fh.read(24)
        pw = ph = 0
        if len(head) >= 24 and head[:4] == b'\x89PNG':
            pw = struct.unpack('>I', head[16:20])[0]
            ph = struct.unpack('>I', head[20:24])[0]
        note = ''
        qa = None
        if a.qa != 'off':
            qa = shared_inspect_png(
                png,
                background=a.bg,
                expected_size=(W, H),
                dense_threshold=0,
            )
            qa_by_name[name] = qa
            if qa.get('errors'):
                note = (note + ' QA失败').strip()
                warnings.extend('框 %d QA: %s' % (i, item)
                                for item in qa['errors'])
            if qa.get('warnings'):
                note = (note + ' QA警告').strip()
                warnings.extend('框 %d QA: %s' % (i, item)
                                for item in qa['warnings'])
            if a.qa == 'strict' and (qa.get('errors') or qa.get('warnings')):
                strict_qa_failures.append(name)
        if a.margin:
            note = (note + ' 外扩%gmm' % a.margin).strip()
        if a.with_frame:
            note = (note + ' 带框线').strip()
        if pw != W or ph != H:
            note = '像素差:实际%d×%d' % (pw, ph)
            warnings.append('框 %d 像素与预期不符 %d×%d vs %d×%d' % (i, pw, ph, W, H))
        if a.dense_threshold > 0:
            dt = dense_tiles(png, 64, a.dense_threshold)
            if dt and dt[0]:
                n_hit, spots = dt
                note = (note + ' 墨量堆积%d处' % n_hit).strip()
                smp = '，'.join('%.0f%%@CAD(%.0f,%.0f)'
                                % (s[2] * 100.0, f[0] + (s[0] * 64 + 32) * frame_scale,
                                   f[3] - (s[1] * 64 + 32) * frame_scale)
                                for s in spots)
                warnings.append(
                    '框 %d 有 %d 个 64px 区块墨量≥%d%%（%s）——通常是块内超密图例/叠加填充，'
                    '1:N 下必然糊成黑块；可用 --exclude-blocks "<块名通配>" 或 '
                    '--exclude-layers "<图层>" 甩掉，或换更小的比例'
                    % (i, n_hit, int(round(a.dense_threshold * 100)), smp))
        if nline[0] <= 1:
            note = (note + ' 框内无几何').strip()
            warnings.append('框 %d 框内只有 %d 条几何（可能空框，或该层平面不在本图）'
                            % (i, nline[0]))
        if truncated:
            note = (note + ' 文字截断%d' % truncated).strip()
            warnings.append('框 %d 文字超 --max-text，截断 %d 条' % (i, truncated))
        if text_outliers:
            note = (note + ' 字号异常%d' % len(text_outliers)).strip()
            smp = '；'.join('%s h=%.1f/中位%.1f@(%.0f,%.0f)'
                           % ((s.strip()[:24] or '<空>'), h, med, tx, ty)
                           for tx, ty, s, h, med, _ in text_outliers[:3])
            warnings.append('框 %d 有 %d 条同层文字字高异常，请人工核对：%s'
                            % (i, len(text_outliers), smp))
        if not dom:
            note = (note + ' 楼层前缀未定').strip()
        if mixed:
            note = (note + ' 混前缀' + ','.join(k for k, _ in nums.most_common())).strip()
        if fly[0]:
            note = (note + ' 异常长线段%d%s' % (fly[0], '(已剔除)' if a.drop_flying else '')).strip()
            fly_total[0] += fly[0]
            fly_by.update(flyrec)
            warnings.append('框 %d 有 %d 段异常长线段（> 框对角线×%g）%s'
                            % (i, fly[0], a.fly_ratio,
                               '已剔除' if a.drop_flying else '按原样绘制，可加 --drop-flying 剔除'))

        note = (note + ' 命名来源:' + src).strip()
        if title:
            note = (note + ' 图名:' + title).strip()
        rows.append([i, name, png, f[0], f[1], f[2], f[3], round(f[2] - f[0], 1),
                     round(f[3] - f[1], 1), W, H, nline[0], len(texts),
                     sum(nums.values()), dom, note])
        print('  [%02d] %-30s %5d×%-5d px  %s  线%7d 字%5d 编号%4d %-8s %s'
              % (i, name + '.png', W, H,
                 unit_info.size_label(f[2] - f[0], f[3] - f[1]),
                 nline[0], len(texts), sum(nums.values()), dom, title))

    # ---------- 清单 ----------
    if not a.dry_run and rows:
        mf = a.manifest or os.path.join(outdir, 'frames.csv')
        with open(mf, 'w', encoding='utf-8-sig', newline='') as fh:
            fh.write('序号,名称,文件,minx,miny,maxx,maxy,宽(图单位),高(图单位),像素宽,像素高,'
                     '线数,文字数,编号数,楼层前缀,备注\n')
            for r in rows:
                fh.write(','.join('"%s"' % str(v).replace('"', '""') for v in r) + '\n')
        print('\n清单: %s' % mf)
        json_manifest_path = (
            a.json_manifest
            if a.json_manifest
            else os.path.join(outdir, 'manifest.json')
        )
        try:
            prepared_sha256 = print_manifest.sha256_file(a.dxf)
        except OSError:
            prepared_sha256 = None
        manifest_frames = []
        for r in rows:
            frame_name = str(r[1])
            frame_file = str(r[2])
            record = {
                "index": r[0],
                "name": frame_name,
                "file": frame_file,
                "extent": {
                    "minx": r[3],
                    "miny": r[4],
                    "maxx": r[5],
                    "maxy": r[6],
                    "width": r[7],
                    "height": r[8],
                },
                "size_px": {"width": r[9], "height": r[10]},
                "lines": r[11],
                "texts": r[12],
                "numbers": r[13],
                "floor_prefix": r[14],
                "note": r[15],
                "qa": qa_by_name.get(frame_name),
            }
            if os.path.isfile(frame_file):
                record["output"] = print_manifest.file_info(frame_file)
            manifest_frames.append(record)
        manifest = {
            "tool": "snap_frames.py",
            "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "workflow": "3-frame-print",
            "source": {
                "path": str(source_path),
                "sha256": source_sha256,
                "kind": prepared.kind,
                "note": prepared.note,
                "prepared_sha256": prepared_sha256,
            },
            "units": unit_info.as_dict(),
            "renderer": {
                "requested": a.renderer,
                "used": renderer_used,
                "unsupported_by_fast": dict(renderer_choice.unsupported),
                "full_census": dict(sorted(full_census.items())) if full_census else None,
            },
            "size": {
                "mode": "width-px" if target_width is not None else "scale",
                "quality": quality_label,
                "width_px": target_width,
                "scale": None if target_width is not None else a.scale,
                "render_dpi": a.render_dpi,
                "background": a.bg,
                "color": bool(a.color),
            },
            "frames": manifest_frames,
            "skipped": dict(skipped),
            "warnings": warnings,
            "qa_strict_failures": strict_qa_failures,
        }
        try:
            print_manifest.write_json(json_manifest_path, manifest)
            print('JSON 清单: %s' % json_manifest_path)
        except OSError as exc:
            warnings.append('JSON 清单写入失败 %s: %s' % (json_manifest_path, exc))

    if target_width is None:
        print('坐标口径: X=(cadX-minx)/%g, Y=(maxy-cadY)/%g  (1px = %g mm)'
              % (a.scale, a.scale, a.scale))
    else:
        print('坐标口径: 每张图宽度固定 %d px，高度按框比例自动计算' % target_width)
    if a.margin:
        print('注意: 已外扩 %g mm，实际窗口是 (minx-%g, miny-%g) 起算，像素按扩大后的窗口算'
              % (a.margin, a.margin, a.margin))
    print('框内实体: %d ｜ 框外丢弃: %d' % (len(keep), outside[0]))
    if overwrite_n[0]:
        print('同名覆盖: %d 个已有 PNG 被显式覆盖' % overwrite_n[0])
    if fly_total[0]:
        print('异常长线段（疑似飞线/解析异常）: %d 段%s'
              % (fly_total[0], '，已剔除' if a.drop_flying else '，已按原样绘制'))
        for k, v in fly_by.most_common(5):
            print('   %s %d' % (k, v))
    if skipped:
        print('未绘制（登记）:')
        for k, v in skipped.most_common(20):
            print('  %s %d' % (k, v))
    other = collections.Counter({k: v for k, v in census.items() if k.startswith('块内未绘制')})
    for k, v in other.most_common(10):
        print('  %s %d' % (k, v))
    if warnings:
        print('提示:')
        for w in warnings:
            print('  - %s' % w)
    if a.qa == 'strict' and strict_qa_failures:
        print('[X] --qa strict：%d 张图有 QA 问题，退出码 1'
              % len(strict_qa_failures))
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
