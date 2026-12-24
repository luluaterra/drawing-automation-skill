# -*- coding: utf-8 -*-
"""整理图纸：把施工图清理成「纯建筑」DXF（去标注 / 图框 / 填充 / 家具 / 机电，只留墙柱门窗楼梯）。

对应手工流程（用户 2026-10-23 描述，天正 CAD）：
    全选 → BU(BURST) → 分解对象 → 楼层编号与划线框同层(000_Kuang)
    → 关闭多余图层 → 检查线宽 → 打印 → W 写块输出 DXF

⚠️ 天正原始图的前置条件（实测 2026-10-23）：
   天正对象在 DXF 里是 `ACAD_PROXY_ENTITY`，**原始 DWG 往往只存对象、不存代理图形**
   （实测一份 24k 实体的图，12288 个天正对象全是 8 字节空图形）。
   这种图普通 CAD 和本脚本都读不到墙/门窗的形状 —— 必须先在**天正里执行「分解对象」**再导出。
   本脚本会检测并**拒绝**在保留层上留下这种不可见对象（除非 `--allow-invisible-proxy`）。

口径：
  ① 只做减法 + 分解，不重绘、不修补、不改坐标、不改比例；
  ② 分类顺序：`--keep` > 内置保留 → `--drop` > 内置删除 → 未命中则**保留并标「待定」**；
  ③ 每一次删除都按图层登记实体数（不静默丢失）；
  ④ 源文件只读，产出写到新文件；
  ⑤ `_0` 是块内容容器的别名（与 `0` 同义）；炸块后，块内若只剩待删图层，
     整个 INSERT 也会清掉，避免灯具/家具藏在嵌套块里继续可见。
     `0` / `_0` 默认强制保留（容器层，删了会连带丢柱/门/窗）；
     要删必须**显式** `--drop "0"`（例如 0 层被画成了弱电设备的杂物层）。

用法:
  # 先看会删什么（不写文件）
  python scripts/clean_plan.py 图.dxf 图_纯建筑.dxf --dry-run --report-csv 分类表.csv

  # 按手工流程：分解对象 + 清理 + 单色 + 线宽 0.25
  python scripts/clean_plan.py 图.dxf 图_纯建筑.dxf --explode --mono --lineweight 0.25

  # 保留范围覆盖
  python scripts/clean_plan.py 图.dxf out.dxf --keep "WALL,COLUMN,1-楼梯" --drop "可见线"
"""
import argparse
import collections
import io
import logging
import math
import os
import re
import sys

from setup_oda import install_oda
from skillcore.input import prepare_dxf_path
from skillcore.paths import UnsafeOutputError, assert_distinct_paths, atomic_target
from text_rules import classify_text
from skillcore.validation import report_ok, validate_dxf

# 内置保留规则（按顺序匹配；命中即保留）
KEEP_RULES = [
    (r'^_?0$', '块内容容器'),
    (r'WALL|CURT|幕墙|衬墙|隔墙|砌体|砌块|砌筑|地墙|剪力墙|栏板|女儿墙|压顶', '墙体'),
    (r'COLUMN|COLU|柱', '柱'),
    (r'(?<!阀)门(?!禁)|WINDOW(?!_TEXT)|窗(?!帘|饰)', '门窗'),
    (r'STAIR|楼梯|台阶|坡道|栏杆|扶手|挡烟垂壁', '楼梯/栏杆'),
    (r'可见线|建筑底图|轮廓|开洞|洞口|集水坑|散水|排水沟', '轮廓/洞口'),
]

# 内置删除规则（保留规则优先）
DROP_RULES = [
    (r'标注|文字|TEXT|DIM|索引|标高|图例|说明|引线|PROMPT|需求|批注', '标注/文字'),
    (r'家具|洁具|窗帘|灯具|光源|设备|风口|阀门|轨道|滑轨|天花|吊顶|材料|装饰|装修|造型|消火栓|灭火器|空调|烟罩|KITCHEN|LATRINE|LVTRY|FIXTURE|卫浴', '家具/装修/设备'),
    (r'填充|HATCH|灰色', '填充'),
    (r'VPIPE|DUCT|喷淋|暖通|消防|给水|排水|污水|雨水|废水|通气|风管|排风|新风|送风', '机电管线'),
    (r'图框|图签|划线', '图框'),
    (r'(?i)^defpoints$', '非打印层'),
    (r'^00-JG|大样|详图', '详图'),
    (r'AXIS|轴', '轴网'),
    (r'面积|范围线|设计', '面积/设计辅助'),
]

# 空间初始化专用白名单：只留建筑本体 + 门 + 框（用户 2026-10-23 要求）
SPACE_KEEP = {
    '0', '_0', 'WALL', 'WALL-MOVE', 'CURTWALL', 'WALL ALC', '衬墙', '地墙',
    '可见线', '屋顶可见线', '干挂Stone',
    '人防剪力墙', '人防砌块墙', '砌筑人防墙', '0-人防',
    'COLUMN', 'COLU', 'P-006门', 'WINDOW',
    'STAIR', '1-楼梯', '开洞', '000_Kuang',
}

# 空间初始化必须保留房间名；与普通建筑图层不同，这里只放行 TEXT/MTEXT/ATTRIB，
# 不把该层里的多段线等非文字图元一起带回来。
SPACE_TEXT_KEEP = {'P-001标注'}

# ==========================================================================
# ---------- `--profile pure`：纯建筑（2026-10-27 示例项目智能化图实测固化）----------
# 绑定 XREF 后图层名变成 `<底图名>$0$<原层名>`（多层是 `$0$0$`）：
#   示例项目底图$0$A-STAIR  →  A-STAIR
# 规则一律按「原层名」匹配，换项目不用改；没有前缀的层名原样返回。
XREF_PREFIX_RE = re.compile(r'^(?:.*?\$\d+\$)+')


def base_layer(layer):
    """剥掉绑定 XREF 前缀，得到底图自己的层名。"""
    return XREF_PREFIX_RE.sub('', layer)


# 纯建筑口径下，文字层不是「一律删」：房间名 / 机房名 / 门窗编号要留。
PURE_TEXT_KEEP = {'PUB_TEXT', 'PUB_TEXT R', '建筑文字', 'WINDOW_TEXT'}

# 楼层名常常藏在弱电符号层里（实测 TEL_SYMB 有 7 条字高 788.6 的「X层智能化平面图」），
# 默认只放行这些层的文字；其他项目楼层名层不同，用 --keep-text-layers 追加。
PURE_TEXT_LAYERS_DEFAULT = {'TEL_SYMB'}

# 先判「一定不要」：楼梯 / 电梯 / 轴网 / 标注 / 家具洁具 / 弱电 —— 优先级高于保留规则，
# 否则 `A-STAIR` 会被「楼梯」保留规则抢走。
PURE_DROP_RULES = [
    (r'STAIR|楼梯|台阶|坡道|扶梯', '楼梯(纯建筑不要)'),
    (r'^EVTR$|^ELEV|电梯', '电梯'),
    (r'AXIS|轴网|轴号|^STRM$', '轴网/轴号'),
    (r'DIM|标注|标高|索引|尺寸', '标注'),
    (r'CABLETRAY|桥架|线槽', '桥架'),
    (r'LVTRY|LATRINE|洁具|卫浴|FIXTURE', '洁具'),
    (r'FURNITURE|家具|沙发', '家具'),
    (r'A-CAR|车位|停车', '车位'),
    (r'太阳能|集热器', '设备'),
    (r'装饰|装修|面砖|吊顶|天花', '装修'),
    (r'窗帘', '窗帘'),
    (r'^DOTE$|^DOTLN$', '无关辅助线'),
    (r'^字$', '非建筑文字'),
    (r'图框|图签|划线', '图框'),
    (r'EQUIP|WIRE|TEL_|插座|摄像机|监控|门禁|读卡|报警|对讲', '机电/弱电'),
    (r'^(0 辅助|辅助)', '辅助层'),
]

# 再判「要留」：建筑本体 + 房间轮廓。
PURE_KEEP_RULES = [
    (r'WALL|CURT|砖墙|砌块|砌体|加气块|混凝土|砼墙|隔墙|幕墙|栏板|压顶|墙体|预涂板', '墙体'),
    (r'WINDOW|窗|门$|^门|^DOOR_FIRE$', '门窗'),
    (r'COLUMN|COLU|柱', '柱'),
    (r'开洞|洞口|集水坑|挡烟垂壁|看线|轮廓|散水|排水沟', '轮廓/洞口'),
    (r'SURFACE|^DOTE1$|^ktjc$|分水线|^建筑$', '建筑辅助'),
    # 2026-10-29：以下三层是「纯建筑」必须保留的建筑表达（用户点名，旧 DXF 里都在）。
    # 之前 pure 白名单漏了它们 → 楼层框没了、可见线/干挂石材的外墙表达没了。
    (r'^000_Kuang$|^000_楼层标签$', '楼层框'),
    (r'^可见线$|^屋顶可见线$', '可见线(建筑轮廓)'),
    (r'干挂Stone', '干挂石材(外墙表达)'),
    # 2026-10-29：人防剪力墙 / 衬墙也是墙体，旧 DXF 里分别 840 / 59 个。
    # 白名单漏掉它们 = B4 层少 785 个墙实体（正是「建筑几何多删」的形态），故补进墙体规则。
    # 只补「墙体」，不动 WALL/WINDOW/COLUMN 的判定，也不引入任何替代图层。
    (r'剪力墙|衬墙', '墙体(人防/衬墙)'),
    # 2026-12-23 某医院某楼实测：外立面金属百叶（A-金属百叶 1,245 图元）是建筑表皮，原白名单漏掉。
    (r'金属百叶|百叶', '外立面百叶'),
]

# 文字内容过滤时，「随图层删除」的文字层还可以按内容捞回房间名/楼层名。
# 只认**层名自己声明是名字/文字**的层（房间名、房名、空间名、人防文字、P-001标注…），
# 避免把设备名称层（RAWEN设备名称）、图签层、审图层、地形层里的字一起捞回来。
# 实测（B4B1F10）：只有 `人防文字`(61→51) 与 `P-001标注`(2→1) 需要捞，其余层捞回来全是垃圾。
PURE_TEXT_RESCUE_HINT = r'房间|房名|空间名|文字|标注'

# 这些层「图形要删、块内文字要留」（实测 EVTR = 电梯，块里 DT01/DT02/DT03、医梯、污梯 必须留）。
# 命中后由 `extract_block_text()` 把文字搬到 `PURE_BLOCK_TEXT_OUT`，再整层删。
PURE_BLOCK_TEXT_RULES = [
    (r'^EVTR$|^ELEV|电梯', '电梯'),
]
PURE_BLOCK_TEXT_OUT = '000_电梯文字'

# ---------------------------------------------------------------------------
# pure 块感知守卫（2026-12-23 某医院西院区某楼给排水图实测新增）
# 源图常把一个「建筑块」插在杂层上：0 层墙柱/飘窗块、_0 层整层外立面幕墙窗百叶块 jytfg、
# XH 层地下三层人防平面块 gdgdgdfgdgd、000 层地下二层墙块、P-008造型 层 C2 窗块……
# 整层删会把这些建筑块一起删 → 出图「建筑缺失」，而 audit/计数全是绿的。
# 规则：对「整层判删除」的层逐个看它上面的 INSERT；块定义内直系图元中建筑层占主导的，
# 把这个 INSERT 搬到 RESCUE_BLOCK_LAYER 保留（原层其余杂物照删），并打印/登记。
# ---------------------------------------------------------------------------
RESCUE_BLOCK_LAYER = '000_建筑块'
RESCUE_BLOCK_MIN_ARCH = 2          # 至少 2 个建筑图元
RESCUE_BLOCK_MIN_SHARE = 0.45      # 占块内直系图元 >= 45%（gdgdgdfgdgd 人防平面 49%）
RESCUE_BLOCK_SMALL_SYMBOL = 12     # <=12 个图元的小符号块：只要 >=2 个建筑图元就保留（如 dd1111111 飘窗 2/6）
# 墙/柱填充（PUB_HATCH）本身按白名单仍删，但块评分时算建筑表达（很多柱/墙块带它）
RESCUE_BLOCK_EXTRA_ARCH = ('PUB_HATCH',)

# ==========================================================================
# ---------- `--profile device`：只保留设备（2026-10-27 起）----------
# 与 pure 相反：建筑全删，只留设备层 + 指定的设备块 + 指定的描述文字。
# 描述文字因设备类型而异（监控=IP、门禁=卡号、楼控=点位号…），
# 所以**不写死**，一律由 `--text-pattern` 传正则。
DEVICE_KEEP_RULES = [
    (r'EQUIP|设备|点位|终端|箱柜|机柜|摄像机|监控|探测|报警|读卡|门禁|面板|AP$', '设备层'),
]

# 设备层里的「非设备名」文字：安装高度、敷设说明、系统缩写。
# 这些不是设备类型，做簇归属时不能拿它们当锚点（否则一个「400」会把整片图形吸走）。
DEVICE_NAME_SKIP = ('', '400', 'UTP-MR/JDG20-SCE', 'UTP-MR/JDG20-SCE/WC',
                    'RIP', 'DT', 'WC', 'SCE')


def text_of(e):
    try:
        return str(e.dxf.text)
    except Exception:
        try:
            return str(e.text)
        except Exception:
            return ''


def _select_device_cluster_ids(entities, name_re, skip=DEVICE_NAME_SKIP, tol=0.0):
    """返回一个图层内按设备名筛出的实体 id，以及筛选统计。

    这个函数只计算选择结果，不删除或修改实体。这样 CLI 的兼容性筛选和
    ``select_device_entities`` 可以共用同一套簇判定，同时 helper 能返回原
    modelspace 实体，而不是副本。
    """
    from ezdxf import bbox as EZB

    ents = list(entities)
    geo = [e for e in ents if e.dxftype() not in TEXTLIKE]
    texts = [e for e in ents if e.dxftype() in TEXTLIKE]
    names = [t for t in texts if text_of(t).strip() not in skip]
    others = [t for t in texts if text_of(t).strip() in skip]

    # ---- 1. 并查集聚类 ----
    boxes = []
    for e in geo:
        try:
            b = EZB.extents([e], fast=True)
        except Exception:
            b = None
        boxes.append(None if b is None else (b.extmin.x - tol, b.extmin.y - tol,
                                             b.extmax.x + tol, b.extmax.y + tol))
    n = len(geo)
    par = list(range(n))

    def find(a):
        while par[a] != a:
            par[a] = par[par[a]]
            a = par[a]
        return a

    for i in range(n):
        if boxes[i] is None:
            continue
        ax0, ay0, ax1, ay1 = boxes[i]
        for j in range(i + 1, n):
            if boxes[j] is None:
                continue
            bx0, by0, bx1, by1 = boxes[j]
            if ax1 < bx0 or bx1 < ax0 or ay1 < by0 or by1 < ay0:
                continue
            ri, rj = find(i), find(j)
            if ri != rj:
                par[ri] = rj

    clusters = collections.defaultdict(list)
    for i in range(n):
        clusters[find(i)].append(i)

    def d2box(px, py, bb):
        dx = max(bb[0] - px, 0.0, px - bb[2])
        dy = max(bb[1] - py, 0.0, py - bb[3])
        return math.hypot(dx, dy)

    # 预计算每簇 bbox，避免后面反复算
    cl_list = []
    for idx in clusters.values():
        pts = [boxes[i] for i in idx if boxes[i]]
        if not pts:
            continue
        cl_list.append(([min(p[0] for p in pts), min(p[1] for p in pts),
                         max(p[2] for p in pts), max(p[3] for p in pts)], idx))

    # ---- 2. 每簇归属最近的设备名 ----
    # 设备名文字本身：只要命中正则就保留，**不因簇归属被删**（否则会出现「符号在、名字没了」）。
    kept_geo, kept_other = set(), set()
    kept_names = {id(t) for t in names if name_re.search(text_of(t).strip())}
    kept_cluster = []
    stat = collections.Counter()
    for bb, idx in cl_list:
        best = None
        for t in names:
            p = t.dxf.insert
            d = d2box(p.x, p.y, bb)
            if best is None or d < best[0]:
                best = (d, t)
        if best is None:
            stat['无设备名归属'] += len(idx)
            continue
        d, t = best
        nm = text_of(t).strip()
        if name_re.search(nm):
            for i in idx:
                kept_geo.add(id(geo[i]))
            kept_cluster.append(bb)
            stat['保留:' + nm] += len(idx)
        else:
            stat['删除:' + nm] += len(idx)

    # ---- 3. 非设备名文字（安装高度/敷设说明）跟着最近的保留簇走 ----
    for t in others:
        p = t.dxf.insert
        d = min((d2box(p.x, p.y, bb) for bb in kept_cluster), default=1e18)
        if d <= 800:
            kept_other.add(id(t))
        else:
            stat['删除辅助文字'] += 1

    return kept_geo | kept_names | kept_other, stat


def filter_device_clusters(msp, layer, name_re, skip=DEVICE_NAME_SKIP, tol=0.0, log=print):
    """在 `layer` 上按「几何连通簇 + 最近设备名」筛选，只留设备名匹配 `name_re` 的簇。

    为什么不能按图层整层留、也不能按半径圈：实测同一层里监控/门禁/巡更/对讲混在一起，
    设备名之间最近距离只有 557 mm，半径圈必然把邻居一起带进来；
    而每个设备符号是**独立连通的一组线**，按连通性天然分得开。

    ⚠️ `tol` 必须接近 0（默认 0）：实测把容差放到 50 mm 会把「枪式摄像机」和
    紧邻的「离线式巡更按钮」（两组图形只隔 14 mm）并成一簇，整簇归给摄像机 →
    巡更的方框留在图上、名字被删。tol=0 时 1529 个图元 → **103 簇**，
    摄像机 43+28+3+2 = 76 簇与 76 条摄像机设备名**一一对应**。

    返回 (删除实体数, 统计 dict)。
    """
    ents = [e for e in msp if e.dxf.layer == layer]
    kept, stat = _select_device_cluster_ids(ents, name_re, skip=skip, tol=tol)

    # ---- 4. 真正删 ----
    n_del = 0
    for e in ents:
        if id(e) in kept:
            continue
        msp.delete_entity(e)
        n_del += 1
    return n_del, stat


def select_device_entities(doc, layers, *, text_pattern='', block_pattern=''):
    """选择指定 modelspace 图层中的设备实体，并返回原始实体对象。

    ``text_pattern`` 选择设备名命中的连通簇，``block_pattern`` 选择块名命中的
    INSERT；两个条件是正向 **OR**。图层边界严格由 ``layers`` 给出：块名命中
    不能把其它图层的实体带进来。两个正则都为空时不做语义筛选，原样返回
    指定图层上的全部 modelspace 实体（包括所有图元类型）。本函数只读，不
    修改 ``doc`` 或其实体。
    """
    if isinstance(layers, str):
        layer_set = {layers}
    else:
        layer_set = set(layers or ())
    msp = doc.modelspace()
    if not text_pattern and not block_pattern:
        return [e for e in msp if e.dxf.layer in layer_set]

    by_layer = collections.defaultdict(list)
    for entity in msp:
        if entity.dxf.layer in layer_set:
            by_layer[entity.dxf.layer].append(entity)

    selected_ids = set()
    if text_pattern:
        text_re = re.compile(text_pattern)
        for entities in by_layer.values():
            kept, _ = _select_device_cluster_ids(entities, text_re)
            selected_ids.update(kept)

    if block_pattern:
        block_re = re.compile(block_pattern)
        for entities in by_layer.values():
            for entity in entities:
                if entity.dxftype() == 'INSERT' and block_re.search(entity.dxf.name):
                    selected_ids.add(id(entity))

    return [e for e in msp if id(e) in selected_ids]

# 这些图层上的 INSERT 是“一个符号 = 全部内部图元”的语义：
# 例如 COLUMN 柱块内部同时画在 0 / PUB_HATCH，P-006门 块内部多为 0。
# 炸这类块时，子实体必须统一继承块参照层；`0/_0` 容器块仍只继承 0 层。
INHERIT_BLOCK_LAYER = {'COLUMN', 'COLU', 'P-006门', 'WINDOW', 'STAIR', '1-楼梯'}

TEXTLIKE = ('TEXT', 'MTEXT', 'ATTRIB', 'ATTDEF')
DIMLIKE = ('DIMENSION', 'LEADER', 'MULTILEADER')
STD_LW = [0, 5, 9, 13, 15, 18, 20, 25, 30, 35, 40, 50, 53, 60, 70, 80,
          90, 100, 106, 120, 140, 158, 200, 211]


def nearest_lw(v):
    return min(STD_LW, key=lambda x: abs(x - v))


def split_list(s):
    return set(x.strip() for x in (s or '').split(',') if x.strip())


def first_rule(name, rules):
    for pat, reason in rules:
        if re.search(pat, name, re.I):
            return reason
    return ''


def is_arch_block_layer(layer):
    """块感知守卫评分：块内图元所在图层是否「建筑表达」。

    先判 pure 删除规则（楼梯/电梯/标注/家具/洁具/装修…）→ 不算；
    文字层（PUB_TEXT / WINDOW_TEXT …）不算——只有文字的块是注释块，不是建筑几何；
    再判建筑白名单 / RESCUE_BLOCK_EXTRA_ARCH（PUB_HATCH）→ 算。
    """
    b = base_layer(layer)
    if first_rule(b, PURE_DROP_RULES):
        return False
    if b in PURE_TEXT_KEEP:
        return False
    if '门窗号' in b:          # 门窗编号文字层（P-007门窗号…）不是建筑几何
        return False
    if first_rule(b, PURE_KEEP_RULES):
        return True
    return b in RESCUE_BLOCK_EXTRA_ARCH


def arch_block_score(block):
    """返回 (arch_n, total_n, arch_layers)：块定义内直系图元中建筑层个数 / 总个数。"""
    arch = 0
    total = 0
    arch_layers = set()
    for be in block:
        total += 1
        try:
            lay = be.dxf.layer
        except Exception:
            lay = ''
        if is_arch_block_layer(lay):
            arch += 1
            arch_layers.add(base_layer(lay))
    return arch, total, arch_layers


def block_rescue_ok(arch, total):
    """块感知守卫：这个块是否「建筑主导」。

    小符号块（<=12 图元，如 dd1111111 飘窗块 2/6）只要 >=2 个建筑图元就保留；
    大块要求 >=45% 图元落在建筑层（如 jytfg 100%、gdgdgdfgdgd 49%、百叶大块 100%）。
    """
    if total <= 0 or arch < RESCUE_BLOCK_MIN_ARCH:
        return False
    if total <= RESCUE_BLOCK_SMALL_SYMBOL:
        return True
    return arch / float(total) >= RESCUE_BLOCK_MIN_SHARE


def prune_empty_blocks(msp, doc, keep, text_layers=None):
    """删除块内已无保留层几何的 INSERT。

    `--explode` 只炸一层后，块里常还套着灯具/家具/填充块。只看 INSERT 自己的图层
    不够：例如可见线上的 `A$...` 块，块内 483 个实体全是 `P-002家具`。
    这里递归检查块定义，只有块内仍有 `keep` 图层实体时才保留该 INSERT。
    `0` / `_0` 是容器层，嵌套 INSERT 落在这两层时继续检查其块内容。
    """
    text_layers = set() if text_layers is None else set(text_layers)
    cache = {}
    unknown = set()

    def has_kept_geometry(block_name, active=None):
        if block_name in cache:
            return cache[block_name]
        active = set() if active is None else active
        if block_name in active:
            return True
        block = doc.blocks.get(block_name)
        if block is None:
            unknown.add(block_name)
            return True
        active.add(block_name)
        try:
            for ent in block:
                try:
                    layer = ent.dxf.get('layer', '')
                except Exception:
                    layer = ''
                if ent.dxftype() == 'INSERT':
                    if layer not in ('', '0', '_0') and layer not in keep:
                        continue
                    if has_kept_geometry(ent.dxf.name, active):
                        cache[block_name] = True
                        return True
                elif layer in keep or (layer in text_layers and ent.dxftype() in TEXTLIKE):
                    cache[block_name] = True
                    return True
            cache[block_name] = False
            return False
        finally:
            active.remove(block_name)

    removed = collections.Counter()
    for ent in list(msp):
        if ent.dxftype() != 'INSERT':
            continue
        if has_kept_geometry(ent.dxf.name):
            continue
        removed[ent.dxf.layer] += 1
        msp.delete_entity(ent)
    return removed, unknown


def fix_missing_appids(doc, log=print):
    """把「被 XDATA 引用但 APPID 表里没有」的 appid 补回表。

    2026-10-29 实测：`B4B1F10.dwg` 经 ODA 转 DXF 后，`_RKTEquipmentNameData`
    `_RKTEquipmentSizeData` 两个 appid 只在实体的 XDATA 里出现、APPID 表里没有。
    ezdxf 能读，但 ODA / AutoCAD 系解析器读到就抛 `Invalid RegApp` 并**中止整份文件**，
    表现为「图纸文件打开错误」（CAD 快速看图就是这么报的）。补表即可，不动任何几何。
    """
    try:
        names = {a.dxf.name for a in doc.appids}
    except Exception:
        return 0
    missing = set()
    for e in doc.entitydb.values():
        try:
            for appid in e.xdata.data.keys():
                if appid not in names:
                    missing.add(appid)
        except Exception:
            continue
    for appid in sorted(missing):
        try:
            doc.appids.new(appid)
        except Exception:
            pass
    if missing:
        log('修复 APPID 表: 补回 %d 个被 XDATA 引用但缺失的 appid —— %s'
            % (len(missing), '、'.join(sorted(missing))))
    return len(missing)


def main():
    ap = argparse.ArgumentParser(description='把施工图整理成纯建筑 DXF（去标注/图框/填充/机电）')
    ap.add_argument('dxf')
    ap.add_argument('out')
    ap.add_argument('--explode', '--burst', dest='explode', action='store_true',
                    help='分解 INSERT（对应 BU/BURST；属性值保留为文字）')
    ap.add_argument('--explode-depth', type=int, default=1,
                    help='分解层数（默认 1 = 与手工 BU 一致；>1 会连嵌套块一起炸，实体数暴涨）')
    ap.add_argument('--auto', dest='auto', action='store_true', default=None,
                    help='启用内置图层分类（默认开）')
    ap.add_argument('--no-auto', dest='auto', action='store_false',
                    help='不用内置规则，只用 --keep/--drop')
    ap.add_argument('--profile', default='arch', choices=['arch', 'space', 'pure', 'device'],
                    help='arch=通用建筑白名单（默认，未命中保留）；space=空间初始化白名单（只留墙/柱/门/窗/楼梯/框）；'
                         'pure=纯建筑（剥 XREF 前缀 + 白名单，未命中删除；去楼梯/电梯；'
                         '文字按内容过滤，只留房间名/楼层名/空间名，可用 --no-text-filter 关闭）；'
                         'device=只保留设备（未命中删除，配合 --block-pattern/--text-pattern）')
    ap.add_argument('--keep', default='', help='强制保留图层（逗号分隔，优先于一切规则）')
    ap.add_argument('--drop', default='', help='强制删除图层（逗号分隔，优先于一切规则）')
    ap.add_argument('--block-pattern', default='',
                    help='块名正则：命中的 INSERT 即使在待删图层也保留（device 模式用来圈设备块，'
                         '如 "摄像|监控|球机"）')
    ap.add_argument('--device-layers', default='',
                    help='device 模式：显式指定要整层保留的设备图层（逗号分隔）；'
                         '不传则按内置设备关键词 EQUIP/设备/摄像机/监控… 兜底')
    ap.add_argument('--device-text-pattern', default='',
                    help='device 模式：设备名正则。设备层内按「几何连通簇 + 最近设备名」筛选，'
                         '只保留设备名命中的簇（如 "摄像"）；不传则整层保留')
    ap.add_argument('--text-pattern', default='',
                    help='文字内容正则：命中的 TEXT/MTEXT/ATTRIB 即使在待删图层也保留，并移到 '
                         '--text-keep-layer（device 模式用来圈描述文字，如 IP 用 '
                         '"\\d{1,3}(\\.\\d{1,3}){3}"）')
    ap.add_argument('--text-keep-layer', default='000_设备文字',
                    help='--text-pattern 命中的文字落到哪个层（默认 000_设备文字）')
    ap.add_argument('--block-text-layers', default='',
                    help='这些图层「图形删、块内文字留」：把块内文字提取到 000_电梯文字 后整层删。'
                         'pure 模式默认已含 EVTR/电梯类层')
    ap.add_argument('--no-block-text', action='store_true',
                    help='pure 模式不自动提取电梯块内文字（整层直接删）')
    ap.add_argument('--no-block-rescue', action='store_true',
                    help='pure 模式关闭「块感知守卫」（默认开：待删层上的 INSERT 若块内容以建筑图元为主，'
                         '该 INSERT 会移到 000_建筑块 保留，避免 0/_0 等混合层整层删丢建筑）')
    ap.add_argument('--no-text-filter', action='store_true',
                    help='pure 模式关闭「文字内容过滤」，恢复旧行为（文字随图层整层留/整层删）')
    ap.add_argument('--text-report-csv', default='',
                    help='pure 模式：把每条文字的保留/删除原因、图层、坐标写成 CSV（可审）')
    ap.add_argument('--text-keep-extra', default='',
                    help='pure 模式：强制保留的文字关键词（逗号分隔，子串匹配，如 "RICU,污物暂存"）')
    ap.add_argument('--text-drop-extra', default='',
                    help='pure 模式：强制删除的文字关键词（逗号分隔，子串匹配）')
    ap.add_argument('--text-keep-code-prefix', default='LT,DT',
                    help='要保留的构件编号前缀（逗号分隔，默认 LT=楼梯 / DT=电梯）：'
                         '如 LT-01、DT-24 这类定位标签不算门窗型号，必须留')
    ap.add_argument('--text-rescue-layers', default='',
                    help='pure 模式：额外指定「按内容捞回文字」的图层（默认按层名自动识别 房间/文字/标注 类层）')
    ap.add_argument('--no-text-rescue', action='store_true',
                    help='pure 模式：不按内容捞回任何文字（文字随图层一起删）')
    ap.add_argument('--no-text', action='store_true', help='删除所有 TEXT/MTEXT/ATTRIB（含块内）')
    ap.add_argument('--no-dim', action='store_true', help='删除所有尺寸标注/引线')
    ap.add_argument('--no-hatch', action='store_true', help='删除所有填充（HATCH）')
    ap.add_argument('--keep-text-layers', default='',
                    help='这些图层只保留 TEXT/MTEXT/ATTRIB，其余图元照常按规则删；'
                         'space 模式默认已含 P-001标注')
    ap.add_argument('--big-text', type=float, default=0.0,
                    help='大于该字高(mm)的文字即使在待删图层也保留，并移到 000_楼层标签（0=关）')
    ap.add_argument('--mono', action='store_true', help='统一颜色为 7（黑白打印）')
    ap.add_argument('--lineweight', type=float, default=None,
                    help='强制实体线宽（mm，如 0.25；取最近的标准档）')
    ap.add_argument('--decompose-proxy', dest='decompose_proxy', action='store_true', default=None,
                    help='把带代理图形的天正对象炸成真实图元（默认：有图形就炸）')
    ap.add_argument('--no-decompose-proxy', dest='decompose_proxy', action='store_false',
                    help='不炸天正对象')
    ap.add_argument('--allow-invisible-proxy', action='store_true',
                    help='允许保留层上存在「没有代理图形」的天正对象（产物在普通 CAD 里看不到它们）')
    ap.add_argument('--no-auto-install-oda', action='store_true',
                    help='找不到 ODA 时不自动下载安装（只接受 DXF，或自行配置 ODA_CONVERTER）')
    ap.add_argument('--no-oda-check', action='store_true',
                    help='保存后只做 ezdxf audit，不执行 ODA DXF→DWG 回读校验')
    ap.add_argument('--force-oda-install', action='store_true',
                    help='即使已找到 ODA，也重新下载官方 MSI 并解包到当前用户目录')
    ap.add_argument('--extent', default='',
                    help='只保留这个窗口内的实体 x0,y0,x1,y1（多张平面+详图同处一张时可用来去掉图外详图）')
    ap.add_argument('--extent-mode', default='center', choices=['center', 'intersect'],
                    help='窗口归属口径：center=包围盒中心在窗口内（默认）；intersect=与窗口相交就留')
    ap.add_argument('--dry-run', action='store_true', help='只报告，不写文件')
    ap.add_argument('--dxf-version', default='AC1024',
                    help='输出 DXF 版本，默认 AC1024（2010）——CAD 快速看图等轻量工具读不了 2018 版 DXF，'
                         '会报「图纸文件打开错误」。要沿用源图版本传 AC1032，更老传 AC1015(2000)')
    ap.add_argument('--report-csv', default='', help='图层分类表写 CSV')
    a = ap.parse_args()

    try:
        import ezdxf
    except ImportError:
        from skillcore.environment import dependency_hint

        print(dependency_hint('ezdxf'))
        return 1

    if a.force_oda_install:
        try:
            print('ODA:', install_oda(force=True))
        except Exception as ex:
            print('[X] ODA 自动安装失败: %s' % ex)
            return 1
    if not a.dry_run:
        try:
            assert_distinct_paths([a.dxf], a.out)
        except UnsafeOutputError as ex:
            print('[X] ' + str(ex))
            return 1
    try:
        prepared = prepare_dxf_path(
            a.dxf,
            allow_dwg=True,
            auto_install_oda=not a.no_auto_install_oda,
        )
    except Exception as ex:
        print('[X] ' + str(ex))
        return 1
    src = str(prepared.path)
    if prepared.note:
        print('输入预处理: %s' % prepared.note)
    try:
        doc = ezdxf.readfile(src)
    except IOError as ex:
        print('[X] 读不了 %s: %s' % (a.dxf, ex))
        return 1
    except Exception as ex:
        print('[X] 解析失败（文件是否被加密或损坏？请先提供明文 DXF）: %s' % ex)
        return 1
    baseline_audit = doc.audit()
    if baseline_audit.errors:
        print('[X] 输入图 audit 有 %d 个无法修复错误：' % len(baseline_audit.errors))
        for item in baseline_audit.errors[:10]:
            print('    ' + str(getattr(item, 'message', item)))
        return 1
    baseline_fixes = tuple(
        str(getattr(item, 'message', item))
        for item in baseline_audit.fixes
    )
    if baseline_fixes:
        print('输入图固有 audit 修复 %d 项（仅用于输出对比）' % len(baseline_fixes))

    msp = doc.modelspace()

    # ---------- 1. 统计 INSERT（真正的分解放到按图层删除之后）----------
    # 先删图层再炸块：否则家具/管线的块会先炸成一堆实体落到 0 层，按图层就删不掉了。
    n_ins = sum(1 for e in msp if e.dxftype() == 'INSERT')

    # ---------- 2. 天正对象体检 ----------
    proxies = [e for e in msp if e.dxftype() == 'ACAD_PROXY_ENTITY']
    proxy_by_layer = collections.Counter(e.dxf.layer for e in proxies)
    invisible = collections.Counter(e.dxf.layer for e in proxies
                                    if not e.proxy_graphic or len(e.proxy_graphic) <= 8)
    visible = len(proxies) - sum(invisible.values())

    # ---------- 3. 图层分类 ----------
    cnt = collections.Counter(e.dxf.layer for e in msp)
    use_auto = a.auto if a.auto is not None else not (a.keep or a.drop)
    user_keep = split_list(a.keep)
    user_drop = split_list(a.drop)

    text_layers = split_list(a.keep_text_layers)
    if a.profile == 'space':
        text_layers |= SPACE_TEXT_KEEP
    if a.profile == 'pure':
        text_layers |= PURE_TEXT_LAYERS_DEFAULT
    text_layers -= user_drop

    # pure 的「块内文字要留」层（默认含电梯）；--no-block-text 关掉
    block_text_layers = split_list(a.block_text_layers)
    if a.profile == 'pure' and not a.no_block_text:
        block_text_layers |= {l for l in cnt if first_rule(base_layer(l), PURE_BLOCK_TEXT_RULES)}
    block_text_layers -= user_drop

    # device 模式：显式指定的设备层（传了就只留这些层，不再用关键词兜底）
    device_layers = split_list(a.device_layers)
    # 记录分类后真正按「设备语义」保留的 modelspace 图层。这里必须使用
    # 实际图层名，而不是仅保留命令行参数：绑定 XREF 的 `base_layer` 别名
    # 和内置 DEVICE_KEEP_RULES 回退层都要进入后续 --device-text-pattern 筛选。
    device_filter_layers = set()

    layers = sorted(cnt)
    keep, action_rows = set(), []
    for l in layers:
        b = base_layer(l)          # 剥掉绑定 XREF 前缀后的底图层名
        explicit_device_layer = (
            a.profile == 'device' and (l in device_layers or b in device_layers)
        )
        fallback_device_layer = (
            a.profile == 'device' and not device_layers
            and bool(first_rule(b, DEVICE_KEEP_RULES))
        )
        if l in user_keep:
            act, why = '保留', '人工指定'
        elif l in user_drop or b in user_drop:
            act, why = '删除', '人工指定'
        elif l in text_layers:
            act, why = '保留文字', '文字保留层(房间名/楼层名)'
        elif l in block_text_layers:
            act, why = '提取文字', '块内文字先提取再删层'
        elif a.profile == 'pure':
            if first_rule(b, PURE_DROP_RULES):
                act, why = '删除', '纯建筑:不要 %s' % first_rule(b, PURE_DROP_RULES)
            elif b in PURE_TEXT_KEEP:
                act, why = '保留', '纯建筑:建筑文字(%s)' % b
            elif first_rule(b, PURE_KEEP_RULES):
                act, why = '保留', '纯建筑:%s' % first_rule(b, PURE_KEEP_RULES)
            else:
                act, why = '删除', '纯建筑:白名单外'
        elif a.profile == 'device':
            if l in device_layers or b in device_layers:
                act, why = '保留', '设备:人工指定层'
            elif not device_layers and first_rule(b, DEVICE_KEEP_RULES):
                act, why = '保留', '设备:%s' % first_rule(b, DEVICE_KEEP_RULES)
            else:
                act, why = '删除', '设备:非设备层'
        elif a.profile == 'space':
            act, why = ('保留', '空间初始化白名单') if l in SPACE_KEEP else ('删除', '空间初始化白名单')
        elif use_auto and first_rule(l, KEEP_RULES):
            act, why = '保留', '建筑:%s' % first_rule(l, KEEP_RULES)
        elif use_auto and first_rule(l, DROP_RULES):
            act, why = '删除', first_rule(l, DROP_RULES)
        elif use_auto:
            act, why = '保留', '待定(未命中规则)'
        else:
            act, why = ('保留' if l in user_keep else '删除'), '未启用内置规则'
        # 只有「整层保留」进 keep；「保留文字」靠 purge_dropped 里的 TEXTLIKE 白名单放行，
        # 否则会把该层的多段线/填充也一起带回来（--keep-text-layers 的原语义）。
        if act == '保留':
            keep.add(l)
            if explicit_device_layer or fallback_device_layer:
                device_filter_layers.add(l)
        action_rows.append((l, cnt[l], proxy_by_layer.get(l, 0), invisible.get(l, 0), act, why))
    # 0/_0 是块内容容器，默认强制保留；但 --drop 文档口径是「优先于一切规则」，
    # 所以显式 --drop "0" / --drop "_0" 必须生效（实测有图纸把弱电设备/网点全画在 0 层）。
    # ⚠️ 绑定 XREF 后容器层会变成 `<底图名>$0$_0`，必须按「剥前缀后的层名」判断，
    # 否则强制保留会加进一个不存在的裸层名，容器层被当普通层删掉（实测丢 8 个实体）。
    # device 模式例外：0 层常是设备杂物层，不强制保留，只靠 --block-pattern/--text-pattern 捞。
    if a.profile != 'device':
        keep.update(l for l in layers
                    if base_layer(l) in ('0', '_0') and l not in user_drop)

    dropped = [r[0] for r in action_rows if r[4] == '删除']

    # ---------- 3a. pure：文字内容过滤的准备工作 ----------
    # 口径（用户 2026-10-29）：房间名 / 楼层名 / 必要的空间名留；门窗构件型号、尺寸单位、
    # 构造做法、标高、材料、耐火、图集、编号、百分比、轴线碎片、楼梯方向与医梯/污梯/手术梯删。
    # ★ 一律按**文字内容**判（text_rules.classify_text），不靠「整层留」或「整层删」：
    #   实测同一层 PUB_TEXT 里既有「合用前室」也有「900mm / -5.700 / 高内衬窗下墙（余同）」，
    #   而 WINDOW_TEXT 整层 1035 条全是 M0922 / ZM1322 / 1522 这类门窗型号。
    text_filter = (a.profile == 'pure') and not a.no_text_filter and not a.no_text
    text_keep_extra = [w.strip() for w in (a.text_keep_extra or '').split(',') if w.strip()]
    text_drop_extra = [w.strip() for w in (a.text_drop_extra or '').split(',') if w.strip()]
    text_keep_codes = tuple(w.strip() for w in (a.text_keep_code_prefix or '').split(',') if w.strip())
    text_log = []            # [图层, 类型, x, y, 字高, 动作, 原因, 文字]
    lost_names = 0           # 疑似空间名、但所在层不在文字层白名单 → 随层删除（要报给用户）
    rescue_layers = set()
    if text_filter and not a.no_text_rescue:
        # 只捞「层名自己声明是名字/文字」的层：人防文字、P-001标注、113——平面-房间名称…
        # 设备名称层 / 图签层 / 审图层 / 地形层里的字一律不捞（实测捞回来 1000+ 条垃圾）。
        rescue_layers = {l for l in layers
                         if l not in keep and l not in user_drop
                         and re.search(PURE_TEXT_RESCUE_HINT, base_layer(l))}
        rescue_layers |= (split_list(a.text_rescue_layers) & set(layers))
        rescue_layers -= user_drop

    # ---------- 3.1 pure 块感知守卫（2026-12-23 新增）----------
    # 待删层上的 INSERT：若块定义内直系图元以建筑层为主（arch_block_score / block_rescue_ok），
    # 把这个 INSERT 移到 RESCUE_BLOCK_LAYER 保留；原层其余实体照删。--no-block-rescue 可关。
    block_rescue_log = []   # [(原层, 块名, 个数, arch_n, total_n, 建筑层元组)]
    if a.profile == 'pure' and not a.no_block_rescue:
        score_cache = {}
        rescued_by_layer = collections.defaultdict(collections.Counter)
        for e in list(msp):
            if e.dxftype() != 'INSERT':
                continue
            lay = e.dxf.layer
            if (lay in keep or lay in text_layers or lay in rescue_layers
                    or lay in block_text_layers):
                continue
            nm = e.dxf.name
            if nm not in score_cache:
                blk = doc.blocks.get(nm)
                score_cache[nm] = arch_block_score(blk) if blk is not None else None
            st = score_cache[nm]
            if not st:
                continue
            arch, total, arch_layers = st
            if not block_rescue_ok(arch, total):
                continue
            if RESCUE_BLOCK_LAYER not in keep:
                keep.add(RESCUE_BLOCK_LAYER)
                if RESCUE_BLOCK_LAYER not in doc.layers:
                    try:
                        doc.layers.add(RESCUE_BLOCK_LAYER, color=7)
                    except Exception:
                        pass
            e.dxf.layer = RESCUE_BLOCK_LAYER
            rescued_by_layer[lay][nm] += 1
        if rescued_by_layer:
            for lay, cc in sorted(rescued_by_layer.items()):
                for nm, n in cc.most_common():
                    arch, total, arch_layers = score_cache[nm]
                    block_rescue_log.append(
                        (lay, nm, n, arch, total, tuple(sorted(arch_layers))))
            newrows = []
            for r in action_rows:
                l, n, np_, npi, act, why = r
                if l in rescued_by_layer:
                    detail = '、'.join('%s×%d' % kv for kv in rescued_by_layer[l].most_common(4))
                    why = why + '；块感知守卫保留 %d 个建筑块→%s（%s）' % (
                        sum(rescued_by_layer[l].values()), RESCUE_BLOCK_LAYER, detail)
                    r = (l, n, np_, npi, act, why)
                newrows.append(r)
            action_rows = newrows

    print('%s' % a.dxf)
    print('分解: %s（INSERT %d 个，清理后再分解）'
          % ('开' if a.explode else '关', n_ins))
    if proxies:
        print('天正对象: %d 个（有代理图形 %d / 无图形 %d）｜ 分布: %s'
              % (len(proxies), visible, sum(invisible.values()),
                 '、'.join('%s×%d' % kv for kv in proxy_by_layer.most_common(6))))
        if visible:
            print('  有代理图形的对象可以用 --decompose-proxy 炸成真实图元')
        if sum(invisible.values()):
            print('  ⚠️ 无图形的对象在普通 CAD 里**看不到形状**（原始天正图常见）——'
                  '要先在天正里「分解对象」再导出')
    print('保留 %d 层 / 删除 %d 层 ｜ 实体 %d 个 ｜ 内置规则: %s'
          % (len([r for r in action_rows if r[4].startswith('保留')]), len(dropped), len(msp),
             '开' if use_auto else '关'))
    if block_rescue_log:
        print('♻️ 块感知守卫: 待删层上发现建筑主导的块 → 已保留 %d 个 INSERT 到 %s'
              % (sum(x[2] for x in block_rescue_log), RESCUE_BLOCK_LAYER))
        for lay, nm, n, arch, total, arch_layers in block_rescue_log:
            print('    %s / %s ×%d（块内建筑图元 %d/%d：%s）'
                  % (lay, nm, n, arch, total, '、'.join(arch_layers[:5])))

    if a.report_csv:
        with open(a.report_csv, 'w', encoding='utf-8-sig', newline='') as fh:
            fh.write('图层,实体数,天正对象,无代理图形,处理,规则\n')
            for r in action_rows:
                fh.write(','.join('"%s"' % str(v).replace('"', '""') for v in r) + '\n')
        print('分类表: %s' % a.report_csv)

    # ---------- 3b. 「图形删、块内文字留」的层先提取文字（pure：EVTR 电梯）----------
    # 必须在 purge_dropped 之前：提取会把原层实体删光，并新增一个文字层。
    if block_text_layers:
        from explode_layer_text import extract_block_text
        n_txt = 0
        for lay in sorted(block_text_layers):
            if lay not in cnt:
                continue
            got, n_del = extract_block_text(doc, msp, lay, PURE_BLOCK_TEXT_OUT)
            n_txt += len(got)
            print('块内文字提取: %s → %s ｜ 提到 %d 条文字，删掉 %d 个实体'
                  % (lay, PURE_BLOCK_TEXT_OUT, len(got), n_del))
            if not got:
                print('  ⚠️ 该层一个文字都没提到，整层删掉会连标注一起没 —— 已登记，请核对')
        if n_txt:
            keep.add(PURE_BLOCK_TEXT_OUT)

    # ---------- 3c. device 模式：设备块 / 描述文字 的实体级白名单 ----------
    block_re = re.compile(a.block_pattern) if a.block_pattern else None
    text_re = re.compile(a.text_pattern) if a.text_pattern else None
    if text_re:
        keep.add(a.text_keep_layer)

    # 硬闸门：保留层上不能留「没有图形」的天正对象
    bad_keep = [(l, invisible[l]) for l in layers if l in keep and invisible.get(l)]
    if bad_keep and not a.allow_invisible_proxy:
        print('\n[X] 保留层上还有 %d 个天正对象没有代理图形，产物会缺这些建筑构件：'
              % sum(n for _, n in bad_keep))
        for l, n in sorted(bad_keep, key=lambda x: -x[1])[:12]:
            print('      %-18s %5d 个' % (l, n))
        print('    处理办法（二选一）：')
        print('      ① 回天正：全选 → BU(BURST) → 分解对象 → 另存/W 写块，再跑本脚本（推荐）')
        print('      ② 确认不要这些对象：加 --drop "<图层>"，或加 --allow-invisible-proxy 强行出图')
        print('    本次未写文件。')
        return 2

    # ---------- 4. 分解天正对象（有代理图形时） ----------
    proxy_ok = proxy_bad = 0
    if proxies and a.decompose_proxy is not False and visible:
        for e in [x for x in msp if x.dxftype() == 'ACAD_PROXY_ENTITY']:
            if not e.proxy_graphic or len(e.proxy_graphic) <= 8:
                continue
            try:
                e.explode()
                proxy_ok += 1
            except Exception:
                proxy_bad += 1
        if proxy_ok or proxy_bad:
            print('天正对象分解: 成功 %d，失败 %d' % (proxy_ok, proxy_bad))

    # ---------- 5. 先按图层删除 ----------
    LABEL_LAYER = '000_楼层标签'

    def _text_h(e):
        for k in ('height', 'char_height'):
            try:
                return float(e.dxf.get(k, 0) or 0)
            except Exception:
                continue
        return 0.0

    def _text_of(e):
        try:
            return str(e.dxf.text)
        except Exception:
            try:
                return str(e.text)
            except Exception:
                return ''

    def _log_text(e, act, why, layer=None):
        """逐条登记：图层 / 类型 / 坐标 / 字高 / 动作 / 原因 / 原文（不静默丢失）。"""
        try:
            p = e.dxf.insert
            x, y = round(float(p.x), 1), round(float(p.y), 1)
        except Exception:
            x = y = ''
        text_log.append([layer or e.dxf.layer, e.dxftype(), x, y,
                         _text_h(e), act, why, _text_of(e)])

    def purge_dropped():
        nonlocal lost_names
        c = collections.Counter()
        for e in list(msp):
            if e.dxftype() == 'WIPEOUT':
                c['WIPEOUT'] += 1
                msp.delete_entity(e)
                continue
            # ---- pure：文字按内容判，不按图层整层留/整层删 ----
            if text_filter and e.dxftype() in TEXTLIKE:
                lay = e.dxf.layer
                if lay in keep or lay in text_layers or lay in rescue_layers:
                    act, why = classify_text(_text_of(e), text_keep_extra, text_drop_extra, text_keep_codes)
                    if act == 'KEEP':
                        _log_text(e, '保留', why)
                        continue
                    _log_text(e, '删除', why)
                    c[lay] += 1
                    msp.delete_entity(e)
                    continue
                # 待删图层上的文字：先用字高救楼层号（与旧行为一致），再按内容判
                if a.big_text and _text_h(e) >= a.big_text:
                    e.dxf.layer = LABEL_LAYER
                    _log_text(e, '保留', '大字高救回→%s' % LABEL_LAYER)
                    continue
                act, why = classify_text(_text_of(e), text_keep_extra, text_drop_extra, text_keep_codes)
                if act == 'KEEP' and why.startswith('楼层') and not a.no_text_rescue:
                    if LABEL_LAYER not in doc.layers:
                        try:
                            doc.layers.add(LABEL_LAYER, color=7)
                        except Exception:
                            pass
                    e.dxf.layer = LABEL_LAYER
                    _log_text(e, '保留', '%s→%s' % (why, LABEL_LAYER))
                    continue
                if act == 'KEEP':
                    lost_names += 1
                    _log_text(e, '删除', '随图层删除(疑似空间名，层不在文字层)')
                else:
                    _log_text(e, '删除', '随图层删除')
                c[lay] += 1
                msp.delete_entity(e)
                continue
            if e.dxf.layer not in keep:
                if e.dxf.layer in text_layers and e.dxftype() in TEXTLIKE:
                    continue
                # 楼层号常和杂线同层（如 可见线），按字高救回来，避免整层删掉丢楼层名
                if a.big_text and e.dxftype() in TEXTLIKE and _text_h(e) >= a.big_text:
                    e.dxf.layer = LABEL_LAYER
                    continue
                # device 模式：块名命中的设备块保留（留在原层，不搬家）
                if block_re is not None and e.dxftype() == 'INSERT' and block_re.search(e.dxf.name):
                    continue
                # device 模式：内容命中的描述文字保留，并集中到 --text-keep-layer
                if text_re is not None and e.dxftype() in TEXTLIKE and text_re.search(_text_of(e)):
                    e.dxf.layer = a.text_keep_layer
                    continue
                c[e.dxf.layer] += 1
                msp.delete_entity(e)
        return c

    if a.no_text:
        text_on_keep = collections.Counter(e.dxf.layer for e in msp
                                           if e.dxf.layer in keep and e.dxftype() in TEXTLIKE)
        if text_on_keep:
            print('')
            print('⚠️ --no-text 会删掉这些保留层上的文字: %s'
                  % '、'.join('%s×%d' % kv for kv in text_on_keep.most_common()))

    del_by_layer = purge_dropped()

    # ---------- 5a. 清理完再分解保留的块（BU/BURST 一层）----------
    exp_ok = exp_bad = 0
    if a.explode:
        logging.getLogger('ezdxf').setLevel(logging.ERROR)   # 屏蔽 ACAD_PROXY_OBJECT 逐条警告
        for _ in range(max(1, a.explode_depth)):
            todo = [e for e in msp if e.dxftype() == 'INSERT']
            if not todo:
                break
            for e in todo:
                lay = e.dxf.layer
                try:
                    q = e.explode()
                    exp_ok += 1
                    # 0/_0 是容器块：只把无明确图层的子实体归到容器，保留 COLUMN 等真实图层。
                    # COLUMN / P-006门 / WINDOW 等是符号块：内部 0/PUB_HATCH 都属于该符号，
                    # 必须统一继承符号层，否则柱填充和门线会被误删。
                    try:
                        for ch in q:
                            if lay in INHERIT_BLOCK_LAYER or ch.dxf.layer == '0':
                                ch.dxf.layer = lay
                    except Exception:
                        pass
                except Exception:
                    exp_bad += 1
        del_by_layer += purge_dropped()      # 块内部落在被删图层上的实体也要清掉
        pruned_blocks, unknown_blocks = prune_empty_blocks(
            msp, doc, keep, text_layers=text_layers)
        rest_ins = sum(1 for e in msp if e.dxftype() == 'INSERT')
        print('分解结果: 成功 %d，失败 %d；清理无保留层内容的块 %d 个；'
              '仍剩 %d 个有效 INSERT（嵌套块，BU 只炸一层）'
              % (exp_ok, exp_bad, sum(pruned_blocks.values()), rest_ins))
        if pruned_blocks:
            print('  清掉嵌套空块: ' + '，'.join('%s×%d' % kv
                                               for kv in pruned_blocks.most_common()))
        if unknown_blocks:
            print('  ⚠️ 块定义缺失，已保留并登记: %s'
                  % '，'.join(sorted(unknown_blocks)[:20]))

    # ---------- 5a2. pure：块参照上的属性文字（门窗型号就挂在这里）----------
    # ATTRIB 不是 msp 的独立实体，遍历 msp 抓不到；不处理会在图上留 M1021 / GHSFM6030(5)。
    n_attr_del = 0
    if text_filter:
        for ins in [e for e in msp if e.dxftype() == 'INSERT']:
            for at in list(ins.attribs):
                act, why = classify_text(_text_of(at), text_keep_extra, text_drop_extra, text_keep_codes)
                _log_text(at, act == 'KEEP' and '保留' or '删除', '属性:' + why,
                          layer=ins.dxf.layer)
                if act != 'KEEP':
                    try:
                        ins.attribs.remove(at)
                        n_attr_del += 1
                    except Exception:
                        try:
                            ins.delete_attrib(at.dxf.tag)
                            n_attr_del += 1
                        except Exception:
                            pass
        if n_attr_del:
            print('文字过滤: 删除块属性 ATTRIB %d 条（门窗型号等）' % n_attr_del)

    del_text = del_dim = 0
    for e in list(msp):
        if a.no_text and e.dxftype() in TEXTLIKE:
            del_text += 1
            msp.delete_entity(e)
        elif a.no_dim and e.dxftype() in DIMLIKE:
            del_dim += 1
            msp.delete_entity(e)
        elif a.no_hatch and e.dxftype() == 'HATCH':
            msp.delete_entity(e)

    # ---------- 5b. 窗口裁剪 ----------
    ext_n = 0
    if a.extent:
        from ezdxf import bbox as EZB
        x0, y0, x1, y1 = [float(v) for v in a.extent.split(',')]
        win = (min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))
        unknown = 0
        for e in list(msp):
            b = EZB.extents([e], fast=True)
            if b is None:
                continue
            bb = (b.extmin.x, b.extmin.y, b.extmax.x, b.extmax.y)
            if not all(math.isfinite(v) for v in bb):
                # 天正对象没有代理图形 → 包围盒是 inf，窗口判不了；保留并登记，别静默删
                unknown += 1
                continue
            if a.extent_mode == 'center':
                keep_e = win[0] <= (bb[0] + bb[2]) / 2 <= win[2] and win[1] <= (bb[1] + bb[3]) / 2 <= win[3]
            else:
                keep_e = not (bb[2] < win[0] or bb[0] > win[2] or bb[3] < win[1] or bb[1] > win[3])
            if not keep_e:
                msp.delete_entity(e)
                ext_n += 1
        print('窗口裁剪: 删除窗口外实体 %d 个（%s）%s'
              % (ext_n, '中心' if a.extent_mode == 'center' else '相交',
                 '；%d 个天正对象看不出范围，已保留' % unknown if unknown else ''))

    # ---------- 5c. device 模式：按「连通簇 + 最近设备名」筛设备类型 ----------
    # 放在最后：前面所有删除/分解/裁剪都做完了，簇结构才是最终形态。
    if a.device_text_pattern:
        name_re = re.compile(a.device_text_pattern)
        present_layers = {e.dxf.layer for e in msp}
        for lay in sorted(device_filter_layers):
            if lay not in present_layers:
                continue
            n_del, stat = filter_device_clusters(msp, lay, name_re)
            print('\n设备簇筛选: 图层 %s ｜ 设备名正则 %r' % (lay, a.device_text_pattern))
            print('  删除 %d 个实体（非目标设备）' % n_del)
            for k, v in stat.most_common():
                print('    %-18s %d 个图元' % (k, v))

    # ---------- 6. 单色 / 线宽 ----------
    styled = 0
    lw = nearest_lw(int(round(a.lineweight * 100))) if a.lineweight is not None else None
    if a.mono or lw is not None:
        for e in msp:
            if a.mono:
                try:
                    e.dxf.color = 7
                except Exception:
                    pass
            if lw is not None:
                try:
                    e.dxf.lineweight = lw
                except Exception:
                    pass
            styled += 1

    # ---------- 7. 报告 ----------
    print('\n%-6s %-24s %7s %7s %8s  %s'
          % ('', '图层', '实体', '天正', '无图形', '处理 / 规则'))
    for l, n, np_, npi, act, why in action_rows:
        print('  %-24s %7d %7d %8d  %s / %s'
              % (l, n, np_, npi, act, why))
    if del_by_layer:
        print('\n按图层删除: %d 个实体（%d 层）'
              % (sum(del_by_layer.values()), len(del_by_layer)))
    if del_text or del_dim:
        print('按类型删除: 文字 %d / 标注 %d' % (del_text, del_dim))
    if styled:
        print('样式: %s%s（实体 %d 个）'
              % ('单色 7 ' if a.mono else '',
                 ('线宽 %.2fmm' % a.lineweight) if lw is not None else '', styled))

    # ---------- 7a. pure 文字过滤报告（逐条可审）----------
    if text_filter:
        n_keep = sum(1 for r in text_log if r[5] == '保留')
        n_drop = len(text_log) - n_keep
        print('\n文字内容过滤: 检查 %d 条 → 保留 %d / 删除 %d'
              % (len(text_log), n_keep, n_drop))
        by_reason = collections.Counter(r[6] for r in text_log if r[5] == '删除')
        for why, n in by_reason.most_common(14):
            print('  删除 %-26s %5d 条' % (why, n))
        by_keep = collections.Counter(r[6] for r in text_log if r[5] == '保留')
        for why, n in by_keep.most_common(6):
            print('  保留 %-26s %5d 条' % (why, n))
        if lost_names:
            print('  ⚠️ %d 条疑似空间名因所在层不在文字层白名单而随层删除 —— '
                  '见 CSV，需要时用 --text-rescue-layers 指定该层' % lost_names)
        # 可达块内部文字：块定义是共享的，不逐块删，但要报出来（不静默）
        seen_blk, stack, blk_txt = set(), [e.dxf.name for e in msp if e.dxftype() == 'INSERT'], 0
        while stack:
            nm = stack.pop()
            if nm in seen_blk:
                continue
            seen_blk.add(nm)
            blk = doc.blocks.get(nm)
            if blk is None:
                continue
            for be in blk:
                if be.dxftype() == 'INSERT':
                    stack.append(be.dxf.name)
                elif be.dxftype() in TEXTLIKE:
                    blk_txt += 1
        if blk_txt:
            print('  可达块内另有 %d 条文字（块定义共享，未逐块删；要清就加 --explode）'
                  % blk_txt)
        if a.text_report_csv:
            with open(a.text_report_csv, 'w', encoding='utf-8-sig', newline='') as fh:
                fh.write('图层,类型,x,y,字高,动作,原因,文字\n')
                for r in text_log:
                    fh.write(','.join('"%s"' % str(v).replace('"', '""') for v in r) + '\n')
            print('文字登记表: %s' % a.text_report_csv)
    elif a.text_report_csv or a.text_keep_extra or a.text_drop_extra or a.text_rescue_layers:
        print('提示: 文字内容过滤只在 --profile pure 生效（当前 profile=%s），'
              '相关参数已忽略' % a.profile)

    left = collections.Counter(e.dxftype() for e in msp)
    print('\n清理后: 实体 %d 个 ｜ 类型 %s'
          % (len(msp), ', '.join('%s=%d' % kv for kv in left.most_common(6))))
    left_layers = collections.Counter(e.dxf.layer for e in msp)
    print('保留图层明细: %s'
          % '，'.join('%s=%d' % kv for kv in sorted(left_layers.items(),
                                                   key=lambda kv: (-kv[1], kv[0]))))
    if left.get('ACAD_PROXY_ENTITY'):
        print('注意: 还有 %d 个天正对象未分解（无代理图形 → 普通 CAD 看不到）'
              % left['ACAD_PROXY_ENTITY'])

    if a.dry_run:
        print('\n--dry-run：未写文件。')
        return 0

    os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)
    # 保存前修表：XDATA 引用了不存在的 appid 会让 ODA / CAD 直接拒绝整份文件
    fix_missing_appids(doc, log=print)
    if a.dxf_version:
        try:
            doc.dxfversion = a.dxf_version
            print('输出 DXF 版本: %s（源图 %s）' % (a.dxf_version, 'AC1032/AC1024…'))
        except Exception as ex:
            print('[X] --dxf-version %s 不支持: %s' % (a.dxf_version, ex))
            return 1
    post_audit = doc.audit()
    if post_audit.errors:
        print('[X] 保存前 audit 发现 %d 个错误：' % len(post_audit.errors))
        for item in post_audit.errors[:10]:
            print('    ' + str(getattr(item, 'message', item)))
        return 1
    if post_audit.fixes:
        print('保存前清理结构修复 %d 项（不影响可见几何）' % len(post_audit.fixes))
    try:
        with atomic_target(a.out) as temp_output:
            doc.saveas(temp_output)
            report = validate_dxf(
                temp_output,
                baseline_fixes=baseline_fixes,
                oda_check=not a.no_oda_check,
                auto_install_oda=not a.no_auto_install_oda,
            )
            if not report_ok(report):
                print('\n[X] 产物校验失败：')
                for item in report.errors:
                    print('    ' + item)
                for item in report.new_fixes:
                    print('    audit fix: ' + item)
                raise RuntimeError('clean_plan output validation failed')
    except RuntimeError as ex:
        print('[X] 未写最终文件：%s' % ex)
        return 1
    print('\n输出: %s  (%.1f MB)'
          % (a.out, os.path.getsize(a.out) / 1024.0 / 1024.0))
    return 0


def _configure_stdout():
    """Use UTF-8 for the CLI without changing streams when imported by tests."""
    stream = getattr(sys.stdout, 'buffer', None)
    if stream is not None:
        sys.stdout = io.TextIOWrapper(stream, encoding='utf-8', errors='replace')


if __name__ == '__main__':
    _configure_stdout()
    sys.exit(main())
