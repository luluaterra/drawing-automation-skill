# -*- coding: utf-8 -*-
"""三合一注入：把「轮廓框」+「房间编号」两层实体一次性注入设备版 DXF。

文本级注入，除新增图层定义与实体、改写 $HANDSEED 外，目标文件其余字节原样写回。

用法（按分组给参数，可重复 --group）：
  inject3in1.py --dst <设备版dxf> --out <产物dxf> \
    --group "src=<源dxf>|layer=<源层>|type=LWPOLYLINE|color=4|minw=100000|minh=80000|dstlayer=000_WK|dstcolor=4|dx=0|dy=0" \
    --group "src=<源dxf>|layer=A-ROOF|type=TEXT|re=^[A-Za-z]{0,4}\\d{5,8}$|dstlayer=000_位置编号|dstcolor=7|dx=0|dy=0"

--group 支持的键：
  src / layer / type / color / minw / minh / maxw / maxh / re / bbox / dedup / dx / dy /
  dstlayer / dstcolor /
  wl=<csv>      白名单 (文本,x,y)：按坐标精确挑文字，自动去重（房间名走这条）
  wlpoly=<csv>  ★ 轮廓窗口列表（每行 x0,y0,x1,y1）：只保留**包围盒完整落在某个窗口内**的实体。
                用于「同一图层混装图纸图框与楼层轮廓」时，按挑好的轮廓框精确取多段线。
  vals=<txt>    ★ 文本值白名单（一行一个）：只保留组码 1 命中白名单的 TEXT/MTEXT。
                用于「图上多出、平台里没有」的编号要剔掉。
  type=RECT     ★ 不提取实体，改为由 `src`（CSV，每行 x0,y0,x1,y1）**直接造矩形框**。
                用于「框不是源图里的实体，而是算出来的矩形」（源图同一图层混装图纸图框与
                楼层轮廓时，最终框 = 轮廓联合 bbox ∪ 该层编号 bbox，源图里没有对应实体）。
  type=NEWTEXT  ★ 不提取实体，改为由 `names`（CSV，即 extract_roomname.py 的输出）**直接造房间名文字**。
                每行按 (房名x, 房名y)（空则退回 (编号x, 编号y)）造一条 TEXT，
                字体/字高从 `src` 的 `layer` 层借一个 TEXT 当模板 —— 用于
                「房名以平台权威空间列表为准」：平台名在源图里没有对应文字实体，只能造。
                配合 `extract_roomname.py --space-csv/--space-b64 --building <楼栋>` 使用。

★ 正则里含 `|` 时必须写成 `\\|`（`--group` 用 `|` 分隔键值对），例如：
  --group "src=x.dxf|layer=标注12|type=TEXT|re=^(?:[BM][0-9][0-9]{4}\\|[0-9]{6})$|dstlayer=000_位置编号"
"""
import csv, io, os, re, sys, collections
from skillcore.handles import max_dxf_handle
from skillcore.input import prepare_dxf_path
from skillcore.paths import UnsafeOutputError, assert_distinct_paths, atomic_target
from skillcore.validation import audit_fixes, report_ok, validate_dxf

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')

X_CODES = (b"10", b"11", b"12")
Y_CODES = (b"20", b"21", b"22")


def dec(b):
    for enc in ("utf-8", "gbk", "latin-1"):
        try:
            return b.decode(enc)
        except UnicodeDecodeError:
            continue
    return b.decode("latin-1", errors="replace")


def _fmt(v):
    s = "%.6f" % v
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    if s in ("", "-0"):
        s = "0"
    return s


# ---------------------------------------------------------------- 提取
def pairs(blk):
    """把实体原始文本块拆成 [(code, value), ...]。
    块以组码行开头，因此偶数下标是组码、奇数下标是值 —— 不能直接按字符串找组码，
    否则会把「值恰好等于 1/62」的行误当成组码（本脚本踩过这个坑）。"""
    lines = blk.split(b"\r\n")
    out = []
    for i in range(0, len(lines) - 1, 2):
        out.append((lines[i].strip(), lines[i + 1]))
    return out


def block_bbox(blk):
    """返回 (minx,miny,maxx,maxy)，从原始文本块中取 10/20 数值对（按出现顺序配对）。"""
    xs, ys = [], []
    for c, v in pairs(blk):
        if c in (b"10", b"11"):
            try:
                xs.append(float(v))
            except Exception:
                pass
        elif c in (b"20", b"21"):
            try:
                ys.append(float(v))
            except Exception:
                pass
    if not xs or not ys:
        return None
    return min(xs), min(ys), max(xs), max(ys)


def first_point(blk):
    """返回实体「首个 10/20 点」（TEXT 是插入点，LWPOLYLINE 是首顶点），用于窗口归属判定。"""
    x = y = None
    for c, v in pairs(blk):
        if c == b"10" and x is None:
            try:
                x = float(v)
            except Exception:
                pass
        elif c == b"20" and y is None:
            try:
                y = float(v)
            except Exception:
                pass
        if x is not None and y is not None:
            return (x, y)
    return None


def extract(path, layer, etype=None, color=None, minw=0.0, minh=0.0, valre=None, wl=None,
            maxw=0.0, maxh=0.0, bbox=None, wlpoly=None, vals=None):
    """从 ENTITIES 段提取符合条件的实体原始文本块（bytes）。
    wl：白名单 set{(文本, x, y)}；非 None 时只保留命中的实体（用于按坐标精确挑文字，且自动去重）。
    maxw/maxh：尺寸上限（0=不限）。
    bbox：(x0,y0,x1,y1)，按实体「首个 10/20 点」是否落在窗口内筛选（用于把源图按面板/楼层段拆分）。
    wlpoly：窗口列表 [(x0,y0,x1,y1), ...]；只保留**包围盒完整落在某个窗口内**的实体
            （用于「同一图层混装图框与轮廓」时，按挑好的轮廓框精确取多段线）。
    vals：文本值白名单 set{str}；只保留组码 1（去掉首尾空白）命中白名单的 TEXT/MTEXT
          （用于「图上多出、平台里没有」的编号要剔掉）。"""
    out = []
    cur = []
    cur_type = None
    hit = False
    section = None
    pending = False
    with open(path, "rb") as fh:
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
            val = vl.rstrip(b"\r\n")
            if code == 0:
                if cur and hit:
                    out.append(b"".join(cur))
                cur = [cl, vl]
                cur_type = dec(val)
                hit = False
                if cur_type == "SECTION":
                    pending = True
                elif cur_type == "ENDSEC":
                    section = None
                continue
            if pending:
                if code == 2:
                    section = dec(val)
                    pending = False
                cur = []
                continue
            if not cur:
                continue
            cur.append(cl)
            cur.append(vl)
            if code == 8 and dec(val) == layer:
                if section != "ENTITIES":
                    continue
                if etype and cur_type != etype:
                    continue
                hit = True
    if cur and hit:
        out.append(b"".join(cur))

    # 二次筛选
    # ★ 闭环：记录「图层内候选总数」与每个过滤条件的排除数，
    #   注入时打印出来 —— 否则正则写窄（如只认 B[12]）会**静默漏掉整层编号**。
    n_in = len(out)
    drop = collections.Counter()
    res = []
    seen = set()
    for blk in out:
        kv = pairs(blk)
        if color is not None:
            c = None
            for k, v in kv:
                if k == b"62":
                    try:
                        c = int(v)
                    except Exception:
                        pass
                    break
            if c != color:
                drop['索引色不符'] += 1
                continue
        bb = None
        if minw or minh or maxw or maxh or wlpoly:
            bb = block_bbox(blk)
            if not bb:
                drop['无包围盒(10/20)'] += 1
                continue
        if minw or minh or maxw or maxh:
            w = bb[2] - bb[0]
            h = bb[3] - bb[1]
            if w < minw or h < minh:
                drop['小于尺寸下限'] += 1
                continue
            if (maxw and w > maxw) or (maxh and h > maxh):
                drop['超过尺寸上限'] += 1
                continue
        if wlpoly:
            ok = False
            for (wx0, wy0, wx1, wy1) in wlpoly:
                if (bb[0] >= wx0 - 1 and bb[1] >= wy0 - 1
                        and bb[2] <= wx1 + 1 and bb[3] <= wy1 + 1):
                    ok = True
                    break
            if not ok:
                drop['未落在轮廓窗口内'] += 1
                continue
        if bbox is not None:
            p = first_point(blk)
            if p is None:
                drop['无首点'] += 1
                continue
            if not (bbox[0] <= p[0] <= bbox[2] and bbox[1] <= p[1] <= bbox[3]):
                drop['落在 bbox 窗口外'] += 1
                continue
        if valre or vals is not None:
            v = None
            for k, vv in kv:
                if k == b"1":
                    v = dec(vv)
                    break
            if v is None:
                drop['无组码 1(文本)'] += 1
                continue
            v = v.strip()
            if valre and not valre.match(v):
                drop['★正则不符(编号格式)'] += 1
                continue
            if vals is not None and v not in vals:
                drop['不在文本白名单'] += 1
                continue
        if wl is not None:
            v = xx = yy = None
            for k, vv in kv:
                if k == b"1" and v is None:
                    v = dec(vv)
                elif k == b"10" and xx is None:
                    try:
                        xx = float(vv)
                    except Exception:
                        pass
                elif k == b"20" and yy is None:
                    try:
                        yy = float(vv)
                    except Exception:
                        pass
            if v is None or xx is None or yy is None:
                continue
            key = (v.strip(), round(xx, 3), round(yy, 3))
            if key not in wl or key in seen:
                drop['白名单未命中或重复'] += 1
                continue
            seen.add(key)
        res.append(blk)
    return res, {'n_in': n_in, 'kept': len(res), 'drop': drop}


# ---------------------------------------------------------------- 预扫描目标图
def prescan(path):
    info = {"handseed": None, "plotstyle": None, "owner": None,
            "layer_owner": None, "layers": set()}
    section = None
    pending_sec = False
    in_layer = False
    cur_type = None
    seen_handseed = False
    with open(path, "rb") as fh:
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
            val = dec(vl.rstrip(b"\r\n"))

            if seen_handseed and code == 5 and info["handseed"] is None:
                info["handseed"] = val.strip()
                seen_handseed = False
            if code == 9 and val == "$HANDSEED":
                seen_handseed = True

            if code == 0:
                if val == "SECTION":
                    pending_sec = True
                elif val == "ENDSEC":
                    section = None
                elif val == "LAYER" and section == "TABLES":
                    in_layer = True
                elif val == "ENDTAB":
                    in_layer = False
                else:
                    in_layer = False
                cur_type = val
                continue
            if pending_sec:
                if code == 2:
                    section = val
                    pending_sec = False
                continue
            if in_layer:
                if code == 2:
                    info["layers"].add(val)
                if code == 390 and info["plotstyle"] is None:
                    info["plotstyle"] = val.strip()
                if code == 330 and info["layer_owner"] is None:
                    info["layer_owner"] = val.strip()
            if code == 330 and section == "ENTITIES" and info["owner"] is None:
                info["owner"] = val.strip()
    return info


def prescan_styles(path):
    """读目标图 STYLE 表：返回 (全部样式名, 固定字高≠0 的样式名)。
    ★ 固定字高（STYLE 记录里 40≠0）会让实体自己的字高失效 —— 跨图注入文字时必须处理，
    否则实体字高 420 会被样式里的 3.5 顶掉，文字小到看不见。"""
    all_s, fixed = set(), set()
    section = None
    pending_sec = False
    in_style = False
    rec = None
    with open(path, "rb") as fh:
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
            val = vl.rstrip(b"\r\n")
            if code == 0:
                if rec and in_style and rec.get(2) is not None:
                    all_s.add(rec[2])
                    try:
                        if float(rec.get(40, b"0") or 0) != 0.0:
                            fixed.add(rec[2])
                    except ValueError:
                        pass
                rec = {}
                if val == b"SECTION":
                    pending_sec = True
                elif val == b"ENDSEC":
                    section = None
                elif val == b"STYLE" and section == "TABLES":
                    in_style = True
                else:
                    in_style = False
                continue
            if pending_sec:
                if code == 2:
                    section = dec(val)
                    pending_sec = False
                continue
            if in_style:
                if code in (2, 40):
                    rec[code] = val
    if rec and in_style and rec.get(2) is not None:
        all_s.add(rec[2])
        try:
            if float(rec.get(40, b"0") or 0) != 0.0:
                fixed.add(rec[2])
        except ValueError:
            pass
    return all_s, fixed


# ---------------------------------------------------------------- 改写实体
def rehandle(blk, new_handle, layer, color, owner, dx=0.0, dy=0.0,
             fixed_styles=None, fallback=None):
    """改写 5(handle)/330(owner)/8(layer)/62(color)，并按 dx/dy 平移坐标组码。
    严格按「组码/值」成对遍历（偶数下标=组码），避免把值误当组码。
    fixed_styles/fallback：若实体是 TEXT/MTEXT 且引用的文字样式在目标图里是「固定字高」，
    改引用 fallback 样式（否则实体字高失效、文字看不见）。"""
    lines = blk.split(b"\r\n")
    while lines and lines[-1] == b"":
        lines.pop()
    etype = lines[1] if len(lines) > 1 else b""
    has_color = any(lines[i].strip() == b"62" for i in range(0, len(lines) - 1, 2))
    fix_style = (fixed_styles and fallback and etype in (b"TEXT", b"MTEXT", b"ATTRIB"))
    out = []
    for i in range(0, len(lines) - 1, 2):
        c = lines[i].strip()
        v = lines[i + 1]
        if c == b"5":
            out += [b"  5", new_handle.encode()]
        elif c == b"330":
            out += [b"330", owner.encode()]
        elif c == b"8":
            out += [b"  8", layer.encode("utf-8")]
            if not has_color:
                out += [b" 62", str(color).encode()]
        elif c == b"62":
            out += [b" 62", str(color).encode()]
        elif c == b"420":
            # 真彩色会盖掉 62 的索引色；丢掉它，让新图层色生效（否则编号可能淡到看不见）
            continue
        elif c == b"7" and fix_style and v in fixed_styles:
            out += [lines[i], fallback]
        elif (dx or dy) and (c in X_CODES or c in Y_CODES):
            try:
                out += [lines[i], _fmt(float(v) + (dx if c in X_CODES else dy)).encode()]
            except ValueError:
                out += [lines[i], v]
        else:
            out += [lines[i], v]
    return b"\r\n".join(out) + b"\r\n"


def build_layer_block(handle, name, color, plotstyle, owner):
    return (
        b"  0\r\nLAYER\r\n"
        b"  5\r\n" + handle.encode() + b"\r\n"
        b"330\r\n" + owner.encode() + b"\r\n"
        b"100\r\nAcDbSymbolTableRecord\r\n"
        b"100\r\nAcDbLayerTableRecord\r\n"
        b"  2\r\n" + name.encode("utf-8") + b"\r\n"
        b" 70\r\n     0\r\n"
        b" 62\r\n" + str(color).encode() + b"\r\n"
        b"  6\r\nContinuous\r\n"
        b"370\r\n    -3\r\n"
        b"390\r\n" + plotstyle.encode() + b"\r\n"
    )


def build_rect_block(x0, y0, x1, y1):
    """造一个「闭合矩形 LWPOLYLINE」实体块（handle/layer/color 先留占位，交给 rehandle 改写）。
    ★ 用于「框不是源图里的实体、而是算出来的矩形」—— 例如源图同一图层混装图纸图框与楼层轮廓时，
      最终框只能由「轮廓联合 bbox ∪ 该层编号 bbox」算出来，源图里没有对应实体可提取。"""
    pts = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
    b = [b"  0", b"LWPOLYLINE", b"  5", b"0", b"330", b"0",
         b"100", b"AcDbEntity", b"  8", b"0", b" 62", b"0",
         b"100", b"AcDbPolyline", b" 90", str(len(pts)).encode(),
         b" 70", b"     1", b" 43", b"0.0"]
    for (x, y) in pts:
        b += [b" 10", _fmt(x).encode(), b" 20", _fmt(y).encode()]
    return b"\r\n".join(b) + b"\r\n"


def build_text_block_from(tmpl, text, x, y):
    """按模板 TEXT 块造一个新 TEXT：位置 (x,y)、内容 text，字体/字高沿用模板。

    ★ 用于「房名以平台权威表为准」：平台名在源图里没有对应文字实体，只能造。
    ★ 丢掉 handle/owner/色/对齐相关组码：
      - 5/330/62/420 交给 rehandle 重写（真彩色 420 必须丢，否则盖掉图层索引色）；
      - 11/21/31（第二对齐点）与 72/73（对齐方式）丢掉 → 强制左对齐基线、落点就是 10/20，
        否则模板若是居中/右对齐文字，只改 10/20 会画到别处。
    ★ 中文按 UTF-8 编码：目标图是 AC1032（2018 版），DXF 里中文就是 UTF-8 字节（已实测）。
    """
    lines = tmpl.split(b"\r\n")
    while lines and lines[-1] == b"":
        lines.pop()
    DROP = {b"5", b"330", b"62", b"420", b"11", b"21", b"31", b"72", b"73"}
    out = []
    for i in range(0, len(lines) - 1, 2):
        c, v = lines[i].strip(), lines[i + 1]
        if c == b"0":
            out += [lines[i], b"TEXT"]
        elif c in DROP:
            continue
        elif c == b"10":
            out += [lines[i], _fmt(x).encode()]
        elif c == b"20":
            out += [lines[i], _fmt(y).encode()]
        elif c == b"1":
            out += [lines[i], text.encode("utf-8")]
        else:
            out += [lines[i], v]
    return b"\r\n".join(out) + b"\r\n"


def split_spec(sp):
    """把一条 --group 规格按 `|` 拆成 key=value 片段。
    ★ 正则里常含 `|`（如 `re=^(?:[BM][0-9]\\d{4}|\\d{6})$`）—— 直接 str.split('|') 会把它拆断、
    导致 re.compile 报 "missing ), unterminated subpattern"。这里支持用 `\\|` 转义，
    拆完再把 `\\|` 还原成 `|`。"""
    parts = []
    buf = []
    i = 0
    while i < len(sp):
        ch = sp[i]
        if ch == "\\" and i + 1 < len(sp) and sp[i + 1] == "|":
            buf.append("|")
            i += 2
            continue
        if ch == "|":
            parts.append("".join(buf))
            buf = []
            i += 1
            continue
        buf.append(ch)
        i += 1
    parts.append("".join(buf))
    return parts


def main():
    argv = sys.argv[1:]
    dst_arg = argv[argv.index("--dst") + 1]
    out = argv[argv.index("--out") + 1]
    try:
        assert_distinct_paths([dst_arg], out)
    except UnsafeOutputError as exc:
        print("[X] %s" % exc)
        return 1
    dst = str(prepare_dxf_path(dst_arg).path)
    baseline_fixes = audit_fixes(dst)
    specs = [argv[i + 1] for i, a in enumerate(argv) if a == "--group"]

    fallback = argv[argv.index("--style-fallback") + 1] if "--style-fallback" in argv else None

    info = prescan(dst)
    print("目标图 $HANDSEED=%s owner=%s plotstyle=%s layer_owner=%s 图层数=%d"
          % (info["handseed"], info["owner"], info["plotstyle"],
             info["layer_owner"], len(info["layers"])))

    # 样式集合均为 bytes（DXF 原文）
    all_styles, fixed_styles = prescan_styles(dst)
    fallback_b = fallback.encode("utf-8") if fallback else None
    if fallback_b is None:
        for cand in ("宋体", "黑体", "Standard"):
            cb = cand.encode("utf-8")
            if cb in all_styles and cb not in fixed_styles:
                fallback_b = cb
                break
    if fixed_styles:
        print("  目标图「固定字高≠0」的文字样式 %d 个：%s"
              % (len(fixed_styles), [dec(s) for s in sorted(fixed_styles)][:8]))
        print("  → 引用这些样式的文字改引用 [%s]（固定字高 0，实体字高才生效）"
              % (dec(fallback_b) if fallback_b else "（未找到可用样式！）"))
        if not fallback_b:
            print("[X] 目标图没有可用于替换的固定字高 0 样式；为避免文字不可见，未写文件。")
            return 2
    hs = max(int(info["handseed"], 16) if info["handseed"] else 0, max_dxf_handle(dst))
    plotstyle = info["plotstyle"] or "0"
    owner = info["owner"] or "1F"
    layer_owner = info["layer_owner"] or "2"

    # 解析分组
    groups = []
    for sp in specs:
        d = {}
        for kv in split_spec(sp):
            if "=" not in kv:
                continue
            k, v = kv.split("=", 1)
            d[k.strip()] = v.strip()
        d.setdefault("type", "LWPOLYLINE")
        d.setdefault("dstcolor", "7")
        d.setdefault("dx", "0")
        d.setdefault("dy", "0")
        if d["type"] == "RECT":
            # ★ 直接由 CSV 造矩形（每行 x0,y0,x1,y1）—— 源图里没有对应实体时用
            rects = []
            with open(d["src"], "r", encoding="utf-8-sig", newline="") as cf:
                for row in csv.reader(cf):
                    if len(row) < 4:
                        continue
                    try:
                        rects.append(tuple(float(x) for x in row[:4]))
                    except ValueError:
                        continue
            print("  RECT 源 %s → %d 个矩形 → 目标层[%s] 色[%s]"
                  % (os.path.basename(d["src"]), len(rects), d["dstlayer"], d["dstcolor"]))
            d["blocks"] = [build_rect_block(*r) for r in rects]
            groups.append(d)
            continue
        if d.get("type") == "NEWTEXT":
            # ★ 由 CSV 直接造房间名文字（「房名以平台权威表为准」时用）：
            #   模板从 src 的该层借一个 TEXT —— 继承字体与字高，保证与原图房间名一致。
            d["_src_path"] = str(prepare_dxf_path(d["src"]).path)
            tmpl_blocks, _st2 = extract(d["_src_path"], d["layer"], "TEXT")
            if not tmpl_blocks:
                sys.exit("NEWTEXT 需要 src 的 [%s] 层里有 TEXT 当模板，实际 0 条" % d["layer"])
            tmpl = tmpl_blocks[0]
            items = []
            with open(d["names"], "r", encoding="utf-8-sig", newline="") as cf:
                rd = csv.reader(cf)
                next(rd, None)
                for row in rd:
                    if len(row) < 4 or not row[3].strip():
                        continue
                    try:
                        nx = float(row[6]) if len(row) > 6 and row[6].strip() else float(row[1])
                        ny = float(row[7]) if len(row) > 7 and row[7].strip() else float(row[2])
                    except (ValueError, IndexError):
                        continue
                    items.append((row[3].strip(), nx, ny))
            print("  NEWTEXT 模板取自 %s[%s]，由 %s 造 %d 条文字 → 目标层[%s] 色[%s]"
                  % (os.path.basename(d["src"]), d["layer"], os.path.basename(d["names"]),
                     len(items), d["dstlayer"], d["dstcolor"]))
            d["blocks"] = [build_text_block_from(tmpl, t, x, y) for t, x, y in items]
            groups.append(d)
            continue
        wl = None
        if d.get("wl"):
            wl = set()
            with open(d["wl"], "r", encoding="utf-8-sig", newline="") as cf:
                rd = csv.reader(cf)
                next(rd, None)
                for row in rd:
                    if len(row) >= 8 and row[3].strip():
                        try:
                            wl.add((row[3].strip(), round(float(row[6]), 3), round(float(row[7]), 3)))
                        except ValueError:
                            pass
            print("  白名单 %d 个 (文本,x,y) 来自 %s" % (len(wl), os.path.basename(d["wl"])))
        wlpoly = None
        if d.get("wlpoly"):
            wlpoly = []
            with open(d["wlpoly"], "r", encoding="utf-8-sig", newline="") as cf:
                for row in csv.reader(cf):
                    if len(row) < 4:
                        continue
                    try:
                        wlpoly.append(tuple(float(x) for x in row[:4]))
                    except ValueError:
                        continue
            print("  轮廓窗口 %d 个来自 %s" % (len(wlpoly), os.path.basename(d["wlpoly"])))
        vals = None
        if d.get("vals"):
            vals = set()
            with open(d["vals"], "r", encoding="utf-8-sig") as vf:
                for line in vf:
                    s = line.strip()
                    if s:
                        vals.add(s)
            print("  文本值白名单 %d 个来自 %s" % (len(vals), os.path.basename(d["vals"])))
        d["blocks"], _st = extract(
            d.setdefault("_src_path", str(prepare_dxf_path(d["src"]).path)),
            d["layer"], d.get("type"),
            int(d["color"]) if d.get("color") else None,
            float(d.get("minw", 0)), float(d.get("minh", 0)),
            re.compile(d["re"]) if d.get("re") else None, wl,
            float(d.get("maxw", 0)), float(d.get("maxh", 0)),
            tuple(float(x) for x in d["bbox"].split(",")) if d.get("bbox") else None,
            wlpoly, vals)
        print("  源[%s] 层[%s] 类型[%s] → 【闭环】该图层候选 %d → 命中 %d → 排除 %d → 目标层[%s] 色[%s] 平移(%s,%s)"
              % (os.path.basename(d["src"]), d["layer"], d["type"],
                 _st['n_in'], _st['kept'], _st['n_in'] - _st['kept'],
                 d["dstlayer"], d["dstcolor"], d["dx"], d["dy"]))
        if _st['n_in'] != _st['kept'] and _st['drop']:
            print("      排除明细: %s" % "、".join("%s %d" % (k, v) for k, v in _st['drop'].most_common()))
        if d.get("dedup"):
            uniq = []
            seen2 = set()
            for blk in d["blocks"]:
                bb = block_bbox(blk)
                p = first_point(blk)
                k = (None if p is None else (round(p[0]), round(p[1])),
                     None if bb is None else (round(bb[0]), round(bb[1]), round(bb[2]), round(bb[3])))
                if k in seen2:
                    continue
                seen2.add(k)
                uniq.append(blk)
            print("    dedup：%d → %d" % (len(d["blocks"]), len(uniq)))
            d["blocks"] = uniq
        groups.append(d)

    protected_inputs = [dst_arg]
    for group in groups:
        for key in ("src", "names", "wl", "wlpoly", "vals"):
            value = group.get(key)
            if value:
                protected_inputs.append(value)
    try:
        assert_distinct_paths(protected_inputs, out)
    except UnsafeOutputError as exc:
        print("[X] %s" % exc)
        return 1

    if not any(g["blocks"] for g in groups):
        sys.exit("所有分组都没提取到实体，终止")

    # 分配 handle
    layer_defs = []
    ent_text = []
    built = set()
    for g in groups:
        if not g["blocks"]:
            continue
        if g["dstlayer"] in info["layers"] or g["dstlayer"] in built:
            print("  目标图已存在图层 [%s]，跳过建层" % g["dstlayer"])
        else:
            built.add(g["dstlayer"])
            hs += 1
            layer_defs.append(build_layer_block(format(hs, "X"), g["dstlayer"],
                                                int(g["dstcolor"]), plotstyle, layer_owner))
        dx, dy = float(g["dx"]), float(g["dy"])
        for blk in g["blocks"]:
            hs += 1
            ent_text.append(rehandle(blk, format(hs, "X"), g["dstlayer"],
                                     int(g["dstcolor"]), owner, dx, dy,
                                     fixed_styles, fallback_b))
    new_handseed = format(hs + 1, "X")
    layer_text = b"".join(layer_defs)
    ent_blob = b"".join(ent_text)
    print("  新建图层 %d 个，注入实体 %d 个，新 $HANDSEED=%s"
          % (len(layer_defs), len(ent_text), new_handseed))

    section = None
    pending_sec = False
    in_layer_tbl = False
    inserted_layer = False
    inserted_ent = False
    seen_handseed = False

    if "--dry-run" in argv:
        print("  --dry-run：不写文件，只报提取/建层结果")
        return 0

    try:
        with atomic_target(out) as temp_out:
            with open(dst, "rb") as fi, open(temp_out, "wb") as fo:
                while True:
                    cl = fi.readline()
                    if not cl:
                        break
                    vl = fi.readline()
                    if not vl:
                        break
                    try:
                        code = int(cl.strip())
                    except ValueError:
                        fo.write(cl)
                        fo.write(vl)
                        continue
                    val = vl.rstrip(b"\r\n")
                    sval = dec(val)

                    if seen_handseed and code == 5:
                        fo.write(cl)
                        fo.write(new_handseed.encode() + b"\r\n")
                        seen_handseed = False
                        continue

                    if code == 0:
                        if sval == "ENDTAB" and in_layer_tbl and not inserted_layer:
                            fo.write(layer_text)
                            inserted_layer = True
                        elif sval == "ENDSEC" and section == "ENTITIES" and not inserted_ent:
                            fo.write(ent_blob)
                            inserted_ent = True

                        if sval == "SECTION":
                            pending_sec = True
                        elif sval == "ENDSEC":
                            section = None
                        elif sval == "LAYER" and section == "TABLES":
                            in_layer_tbl = True
                        elif sval == "ENDTAB":
                            in_layer_tbl = False
                        else:
                            in_layer_tbl = False
                    elif pending_sec:
                        if code == 2:
                            section = sval
                            pending_sec = False

                    if code == 9 and sval == "$HANDSEED":
                        seen_handseed = True

                    fo.write(cl)
                    fo.write(vl)

            report = validate_dxf(
                temp_out,
                baseline_fixes=baseline_fixes,
                oda_check="--no-oda-check" not in argv,
            )
            if not report_ok(report):
                print("[X] 注入产物校验失败：")
                for item in report.errors:
                    print("    " + item)
                for item in report.new_fixes:
                    print("    audit fix: " + item)
                raise RuntimeError("injected DXF validation failed")
    except RuntimeError:
        print("[X] 未写最终文件：%s" % out)
        return 1

    print("插入图层定义=%s 插入实体=%s" % (inserted_layer, inserted_ent))
    print("输出: %s (%s B)" % (out, format(os.path.getsize(out), ",")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
