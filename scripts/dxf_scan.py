# -*- coding: utf-8 -*-
"""DXF 实体最小扫描器：dump_labels / detect_frame_layer / verify_frame_cover 共用。

只扫 ENTITIES 段，块定义（BLOCKS）不展开 —— INSERT 按插入点计一个点。
凹度（bulge）不展开、圆弧按整圆/整弧包围盒近似，**只用于覆盖核对这类粗粒度统计**，
不要拿它出图（出图请用 snap_frames.py，它按真实几何折线化）。

口径（重要，写死在这里，避免同一份图算出两套数）：
    entity_bbox(e)  = 实体自身包围盒（文字按字高×估算字宽，圆按中心±半径）
    entity_center(e)= 上面那个包围盒的中心
归属某个框的三种口径由调用方显式选择：
    center    —— 包围盒中心落在框内（snap_frames 的 ngeom 口径）
    intersect —— 包围盒与框相交（跨框实体就是与 ≥2 个框相交的那些）
没有第三种。

用法（当模块）:
    from dxf_scan import scan_entities, entity_bbox, entity_center, TEXTLIKE
    scan_entities(path, lambda e: ...)
"""
import math
from skillcore.input import prepared_dxf

TEXTLIKE = ('TEXT', 'MTEXT', 'ATTRIB')

# TEXT 72/73 对齐：有对齐码时 11/21 才是真实锚点
_TEXT_HA = {0: 'left', 1: 'center', 2: 'right', 3: 'left', 4: 'center', 5: 'center'}
_TEXT_VA = {0: 'baseline', 1: 'bottom', 2: 'center', 3: 'top'}
# 不同字符的平均宽/字高比：中文按 1.0，西文按 0.6，取折中 0.75
_CHAR_W_RATIO = 0.75


def dec(b):
    """DXF 字符串解码：UTF-8 → GBK → latin-1 兜底。"""
    for enc in ('utf-8', 'gbk', 'latin-1'):
        try:
            return b.decode(enc)
        except UnicodeDecodeError:
            continue
    return b.decode('latin-1', 'replace')


class Ent(object):
    """一个 DXF 实体的最小视图。"""
    __slots__ = ('t', 'layer', 'color', 'flags', 'pts', 'text', 'h', 'rot', 'r',
                 'a1', 'ins', 'ins2', 'ha', 'va', 'block', 'sx', 'sy')

    def __init__(self, t):
        self.t = t
        self.layer = ''
        self.color = None
        self.flags = 0
        self.pts = []          # [(x, y), ...]：几何点（LWPOLYLINE 顶点 / LINE 端点 / HATCH 边界点 …）
        self.text = ''
        self.h = None          # 字高（40）
        self.rot = 0.0         # 50
        self.r = None          # 40（CIRCLE/ARC 半径；与 TEXT 字高共用组码，按类型取）
        self.a1 = None         # 51
        self.ins = None        # (10, 20)
        self.ins2 = None       # (11, 21)
        self.ha = None         # 72 / MTEXT 71
        self.va = None         # 73
        self.block = ''        # INSERT 的块名（2）
        self.sx = None         # 41
        self.sy = None         # 42

    def __repr__(self):
        return '<Ent %s %s>' % (self.t, self.layer)


def _num(v):
    try:
        return float(v)
    except ValueError:
        return None


_POINT_AS_INS = TEXTLIKE + ('INSERT', 'CIRCLE', 'ARC', 'ELLIPSE')


def scan_entities(path, on_entity):
    """Prepare the input once, then scan the readable DXF."""
    with prepared_dxf(path) as prepared:
        return _scan_prepared_entities(prepared.path, on_entity)


def _scan_prepared_entities(path, on_entity):
    """流式扫 ENTITIES 段，每结束一个实体调用 on_entity(e)。

    POLYLINE 要把随后的 VERTEX 收齐才回调（否则包围盒为空）。
    LINE 的 11/21 是终点、SOLID/DIMENSION 的 12/22、13/23 是其余角点，一并收进 pts。
    """
    cur = None
    sec = None
    pend = False
    poly_parent = None
    px = py = qx = 0.0
    skip = False          # 101 = Embedded Object 之后是子对象数据，不能当实体自己的组码
    hatch_in = False      # HATCH：只有边界路径块（91 之后、97/98/75 之前）的坐标算边界
    with open(path, 'rb') as fh:
        head = fh.read(22)
        if head.startswith(b'AutoCAD Binary DXF'):
            raise RuntimeError('这是二进制 DXF，先转成 ASCII DXF')
        fh.seek(0)

        def emit(e):
            if e is None:
                return
            if e.t == 'LINE' and e.ins2 and (not e.pts or e.pts[-1] != e.ins2):
                e.pts.append(e.ins2)
            on_entity(e)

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
                if cur is not None:
                    if cur.t == 'VERTEX':
                        if poly_parent is not None:
                            poly_parent.pts.extend(cur.pts)
                    elif cur.t == 'SEQEND':
                        emit(poly_parent)
                        poly_parent = None
                    elif cur.t == 'POLYLINE':
                        if poly_parent is not None:
                            emit(poly_parent)
                        poly_parent = cur
                    else:
                        if poly_parent is not None:
                            emit(poly_parent)
                            poly_parent = None
                        emit(cur)
                    cur = None
                t = dec(val).strip()
                if t == 'SECTION':
                    pend = True
                    sec = None
                    continue
                if t == 'ENDSEC':
                    emit(poly_parent)
                    poly_parent = None
                    sec = None
                    continue
                if sec == 'ENTITIES':
                    cur = Ent(t)
                    skip = False
                    hatch_in = False
                    if t == 'VERTEX' and poly_parent is not None:
                        cur.layer = poly_parent.layer
                continue

            if pend:
                if code == 2:
                    sec = dec(val).strip().upper()
                    pend = False
                continue
            if sec != 'ENTITIES' or cur is None:
                continue
            if skip:
                continue
            if code == 101:
                skip = True
                continue

            n = _num(val)
            if cur.t == 'HATCH':
                if code == 91:
                    hatch_in = True
                elif code in (97, 98, 75, 76, 78):
                    hatch_in = False
            take_pts = (cur.t != 'HATCH') or hatch_in
            if code == 8:
                cur.layer = dec(val.strip())
            elif code == 62:
                cur.color = int(n) if n is not None else None
            elif code == 70:
                cur.flags = int(n) if n is not None else 0
            elif code == 10:
                px = n
            elif code == 20:
                if n is None or px is None:
                    continue
                if cur.t in _POINT_AS_INS:
                    if cur.ins is None:
                        cur.ins = (px, n)
                elif take_pts:
                    cur.pts.append((px, n))
                px = None
            elif code == 11:
                qx = n
            elif code == 21:
                if n is None or qx is None:
                    continue
                if cur.ins2 is None:
                    cur.ins2 = (qx, n)
                if cur.t in ('SOLID', 'DIMENSION', '3DFACE') or (cur.t == 'HATCH' and take_pts):
                    cur.pts.append((qx, n))
                qx = None
            elif code in (12, 13):
                if n is not None:
                    qx = n
            elif code in (22, 23):
                if n is not None and qx is not None:
                    cur.pts.append((qx, n))
                    qx = None
            elif code == 40:
                if n is None:
                    continue
                if cur.t in ('CIRCLE', 'ARC'):
                    cur.r = n
                else:
                    cur.h = n
            elif code == 41:
                cur.sx = n
            elif code == 42:
                cur.sy = n
            elif code == 50:
                if n is not None:
                    cur.rot = n
            elif code == 51:
                cur.a1 = n
            elif code == 71:
                if n is not None and cur.t == 'MTEXT':
                    cur.ha = int(n)
            elif code == 72:
                if n is not None:
                    cur.ha = int(n)
            elif code == 73:
                if n is not None:
                    cur.va = int(n)
            elif code in (1, 3):
                if cur.t in TEXTLIKE:
                    cur.text += dec(val)
            elif code == 2:
                cur.block = dec(val).strip()

    if cur is not None and cur.t != 'POLYLINE':
        emit(cur)
    if poly_parent is not None:
        emit(poly_parent)


def text_anchor(e):
    """有对齐码（72/73 非 0）时用 11/21，否则用插入点 10/20。"""
    if e.t == 'MTEXT':
        return e.ins
    if (e.ha or 0) or (e.va or 0):
        if e.ins2 is not None:
            return e.ins2
    return e.ins


def entity_bbox(e):
    """实体包围盒 (x0,y0,x1,y1)；判不出返回 None。

    文字：按 anchor + 字高×0.75×字符数估算（近似，不读实际字宽）；
    圆/弧：中心 ± 半径（弧不裁角）；INSERT：插入点（块不展开）。
    """
    if e.t in TEXTLIKE:
        p = text_anchor(e)
        if p is None:
            return None
        h = e.h if e.h and e.h > 0 else 1.0
        lines = (e.text or '').split('\n')
        w = max((len(s) for s in lines), default=1) * h * _CHAR_W_RATIO
        return (p[0], p[1], p[0] + w, p[1] + h * max(1, len(lines)))
    if e.t in ('CIRCLE', 'ARC') and e.ins and e.r:
        return (e.ins[0] - e.r, e.ins[1] - e.r, e.ins[0] + e.r, e.ins[1] + e.r)
    if e.t == 'ELLIPSE' and e.ins:
        if e.ins2:
            ax, ay = e.ins2
            r = math.hypot(ax, ay)
        else:
            r = e.r or 0.0
        return (e.ins[0] - r, e.ins[1] - r, e.ins[0] + r, e.ins[1] + r)
    if e.t == 'INSERT' and e.ins:
        return (e.ins[0], e.ins[1], e.ins[0], e.ins[1])
    if e.pts:
        xs = [p[0] for p in e.pts]
        ys = [p[1] for p in e.pts]
        return (min(xs), min(ys), max(xs), max(ys))
    if e.ins:
        return (e.ins[0], e.ins[1], e.ins[0], e.ins[1])
    return None


def entity_center(e, bb=None):
    bb = bb or entity_bbox(e)
    if bb is None:
        return None
    return ((bb[0] + bb[2]) / 2.0, (bb[1] + bb[3]) / 2.0)


def point_in(box, x, y):
    return box[0] <= x <= box[2] and box[1] <= y <= box[3]


def boxes_hit(a, b, tol=0.0):
    return not (a[2] < b[0] - tol or a[0] > b[2] + tol or
                a[3] < b[1] - tol or a[1] > b[3] + tol)


def bbox_of(pts):
    if not pts:
        return None
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    return (min(xs), min(ys), max(xs), max(ys))


def rect_of(e):
    """LWPOLYLINE/POLYLINE 的包围盒（用于找框）。"""
    if e.t not in ('LWPOLYLINE', 'POLYLINE'):
        return None
    return bbox_of(e.pts) if e.pts else None


def area(b):
    return max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1])
