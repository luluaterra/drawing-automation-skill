# -*- coding: utf-8 -*-
"""纯建筑文字内容分类：判断一条 TEXT/MTEXT/ATTRIB 是「房间名/楼层名」还是「该删的杂字」。

为什么按内容判、不按图层判（2026-10-29 用户口径）：
  同一张图里，房间名和标高/型号/做法说明**混在同一层**（实测 `PUB_TEXT` 1139 条里
  既有「合用前室」「三人病房」，也有 `900mm`、`-5.700`、`坑底标高`、`高内衬窗下墙（余同）」；
  而 `WINDOW_TEXT` 1035 条全是 `M0922` / `ZM1322` / `1522` 这类门窗型号。
  按图层「整层留」会把型号留在图上，按图层「整层删」会把房间名一起删掉。
  → 一律按**文字内容**判定；图层只用来登记来源，不参与取舍。

口径（用户 2026-10-29 明确）：
  保留：房间名 / 楼层名 / 正向规则命中的空间名（配电室、机房、库房、前室、护士站、卫生间…）
  删除：门窗构件型号、尺寸单位、构造做法、标高、材料、耐火、图集、编号、百分比、
        轴线碎片、楼梯方向、医梯/污梯/手术梯等非房间标签、其他说明性文字

规则是**通用内容规则**，不是本项目词表：
  - 数字/符号/单位/比例/图集号/型号这类靠**字符构成**判，换项目不用改；
   - 构造做法/材料/防火/标高这类靠**中文关键词**判，词表集中在本文件，可追加；
   - 空间名必须命中明确的空间词尾或医疗短码，不再把「任意短中文」默认当房间名；
  - 项目专属词一律走 `--text-keep-extra` / `--text-drop-extra` 传参，不写进代码。
"""
import re

# ---------------------------------------------------------------- 楼层名
# 十层平面图 / 地下一层平面图 / 机房层建筑设备管理平面图 / -1F / 10F / 5~11层平面图
FLOOR_NAME_RE = re.compile(
    r'^[\-－—]?\s*(?:地下|地上|负|B)?\s*'
    r'[一二三四五六七八九十百零〇\d]{1,4}\s*'
    r'(?:[~～\-－至]\s*[一二三四五六七八九十百零〇\d]{1,4}\s*)?'
    r'(?:层|F|f)\s*'
    r'(?:平面图|建筑平面图|智能化平面图|平面布置图|设备管理平面图)?\s*$')

# 带专业名/比例后缀的楼层图名：七层给排水平面图 1:100 / 机房层给排水、消防平面图 1:100 /
# 屋面太阳能布置平面图 1:100。先于「比例」删除规则保留，原文不改写（比例不删）。
_FLOOR_NUM = r'[一二三四五六七八九十百零〇\d]{1,4}'
FLOOR_TITLE_RE = re.compile(
    r'^\s*(?:'
    r'(?:地下|地上|负|B)?\s*' + _FLOOR_NUM +
    r'(?:\s*[、,，和及~～\-－至]?\s*' + _FLOOR_NUM + r')*\s*层'
    r'|机房层|屋面|屋顶'
    r').*(?:平面图|平面布置图)'
    r'(?:\s*1\s*[:：]\s*\d+)?\s*$')

# ---------------------------------------------------------------- 删除规则
# 顺序即优先级；命中的第一条就是登记原因。每条都是「内容特征」，与图层无关。
TEXT_DROP_RULES = [
    # 1 百分比 / 千分比（含 AutoCAD 转义残片 `1%%%`）
    (r'[%％‰]', '百分比'),
    # 2 标高 / 净高 / 距地（板顶、板底、坑底、地坪、完成面都算）
    (r'标高|板顶|板底|坑底|地坪|完成面|净高|距地', '标高/净高'),
    # 3 比例 1:20 / 1:150 / i=1:12
    (r'\d+\s*[:：]\s*\d+', '比例'),
    (r'^\s*[iI]\s*=', '坡度'),
    # 4 尺寸带单位：900mm / 280mm / 8.00m / 2500(h) / 3.00h(
    (r'\d+(?:\.\d+)?\s*(?:mm|cm|dm|MM|CM|DM|㎜|㎝|毫米|厘米|米|m|M|h|H)'
     r'(?![A-Za-z\u4e00-\u9fff])', '尺寸带单位'),
    (r'\(\s*[hH]\s*\)', '尺寸带单位'),
    # 5 图集 / 规范号：07J902-2 / 15J403-1 / L13J8 / L12SJ907
    (r'\b\d{2}[A-Z]{1,3}\d{2,4}(?:-\d+)?\b', '图集/规范号'),
    (r'^[A-Z]{1,3}\d{2}[A-Z]{1,4}\d{1,3}$', '图集/规范号'),
    # 6 纯数值 / 纯符号碎片：( 76.50 ) -5.700 × , ★ 5-5
    (r'^\s*[\-－—\+\.\d\s\(\)（）\[\]【】,，:：;；/\\×xX*★☆~～|_=]+\s*$', '数值/符号碎片'),
    # 7 全 ASCII 的构件 / 设备编号：M0922 ZM1322 DT-01 PD1 FM PY SF QC2413 HHFM1522(5)
    (r'^[A-Za-z0-9\-－\(\)（）\*★\.\s/]{2,18}$', '构件/设备编号(ASCII)'),
    # 8 面积说明（放在构造关键词之前，登记原因才准确）
    (r'面积', '面积说明'),
    # 9 构造做法 / 材料 / 防火 / 附属构件（中文关键词）
    (r'保温|墙板|窗下墙|内衬|砌块墙|加气|混凝土|抹灰|涂料|面砖|石材|卷帘|防火|耐火|'
     r'栏杆|栏板|扶手|防撞|盖板|篦|大样|做法|余同|均为|架空|支护|封堵|迁移|示意图|'
     r'尺寸|宽度|坡度|坡道|吊装|风口|医气|油烟|补风|边缘线|通往|本层|本建筑|'
     r'墙体|围墙|门槛|缓降|救生|百叶|定制柜|餐台|微波炉|直饮水|樘门|平移|减速挡|'
     r'设备带|起点|窗$', '构造/做法/说明'),
    # 10 楼梯 / 电梯 / 方向标签（不是房间名）
    (r'^(?:医梯|污梯|客梯|货梯|消防梯|手术梯|担架梯|病床梯|自动扶梯|楼梯|电梯|'
     r'台阶|漫坡|上|下|步|上行|下行)$', '楼梯/电梯标签'),
    # 11 科室床位说明 / 算式与统计（如「原设计64+补16=80」）
    (r'护理单元|共\s*\d+\s*床|\d+\s*间\s*[，,]?\s*共', '科室/床位说明'),
    (r'[=＝]', '算式/统计'),
    # 12 明确是说明句而不是名称
    (r'后续沟通|后续确定|平时不|不利用|土建转换', '说明性文字'),
    # 13 以标点开头（断句残片）
    (r'^[，,、；;：:。\.]', '断句残片'),
    # 14 单字碎片 / 空 / 纯标点
    (r'^[\u4e00-\u9fff]$', '单字碎片'),
    (r'^[\s\W_]*$', '空/纯标点'),
    # 15 泛称（不是具体房间名）
    (r'^(?:设备|排烟|送风|新风|回风)$', '系统/泛称'),
]

# 中文名的最大长度：超过这个长度基本是说明句，不是房间名（房间名极少超过 14 字）
NAME_MAX_LEN = 20

MEDICAL_SPACE_CODES = frozenset({
    'ICU', 'NICU', 'CCU', 'RICU', 'PICU', 'MRI', 'CT', 'DR', 'OR',
    'DSA', 'ER', 'VIP',
})

# 只有明确像空间名的文本才进入纯建筑结果；避免“任意短中文”把强电、
# 绿化、构件标签等全部带回来。
SPACE_HINT_RE = re.compile(
    r'(?:室|房|厅|站|间|库|卫|厕|廊|道|井|坑|沟|池|街|院|'
    r'前室|机房|办公|值班|治疗|抢救|监护|更衣|淋浴|餐厅|厨房|'
    r'配餐|备餐|加工|仓储|暂存|区|中心)$'
)

_CJK = re.compile(r'[\u4e00-\u9fff]')


def normalize(text):
    """清掉换行、控制符和 AutoCAD 的 `^M^J` 残片，便于比对。"""
    s = (text or '')
    s = s.replace('\r', '').replace('\n', '')
    s = ''.join(ch for ch in s if ord(ch) >= 0x20)
    s = s.strip()
    s = re.sub(r'(?:(?:\^M)?\^J|\^M|\^)+$', '', s).strip()
    return s.strip()


# 构件编号白名单：`LT-01`（楼梯）、`DT-03`（电梯）这类是图上要留的定位标签，
# 不属于「门窗型号/设备编号」。用户 2026-10-29 明确：LT、DT 必须保留。
# 前缀走参数（`--text-keep-code-prefix`），换项目改参数，不改代码。
CODE_PREFIX_DEFAULT = ('LT', 'DT')
_CODE_RE = re.compile(r'^(?P<pre>[A-Za-z]{1,4})\s*[-－_]?\s*(?P<num>\d{1,3})\s*(?P<suf>[A-Za-z]?)$')


def is_kept_code(s, prefixes):
    """`LT-01` / `DT3` / `LT 05A` 这类「前缀 + 编号」是否在保留前缀里。"""
    m = _CODE_RE.match(s)
    if not m:
        return ''
    pre = m.group('pre').upper()
    for p in prefixes:
        if pre == (p or '').strip().upper():
            return pre
    return ''


def classify_text(text, keep_extra=(), drop_extra=(), keep_codes=CODE_PREFIX_DEFAULT):
    """返回 (action, reason)；action ∈ {'KEEP','DROP'}。

    keep_extra / drop_extra：项目专属词（子串匹配），优先级最高。
    keep_codes：要保留的构件编号前缀（默认 LT 楼梯 / DT 电梯）。
    """
    s = normalize(text)
    if not s:
        return 'DROP', '空文字'
    for w in drop_extra:
        if w and w in s:
            return 'DROP', '人工指定删除(%s)' % w
    for w in keep_extra:
        if w and w in s:
            return 'KEEP', '人工指定保留(%s)' % w
    if FLOOR_NAME_RE.match(s):
        return 'KEEP', '楼层名'
    if FLOOR_TITLE_RE.match(s):
        return 'KEEP', '楼层图名'
    code = is_kept_code(s, keep_codes)
    if code:
        return 'KEEP', '构件编号(%s)' % code
    compact = re.sub(r'[\s\-_/]', '', s).upper()
    if compact in MEDICAL_SPACE_CODES:
        return 'KEEP', '医疗空间短码(%s)' % compact
    upper_text = s.upper()
    if any(
        re.search(r'(?<![A-Z])%s(?![A-Z])' % re.escape(code), upper_text)
        for code in MEDICAL_SPACE_CODES
    ):
        if _CJK.search(s):
            return 'KEEP', '医疗空间短码'
    for pat, why in TEXT_DROP_RULES:
        if re.search(pat, s):
            return 'DROP', why
    if not _CJK.search(s):
        return 'DROP', '非中文且非楼层名'
    if len(s) > NAME_MAX_LEN:
        return 'DROP', '过长说明句'
    if re.match(r'^(?:中间|时间|间距|空间|期间|之间)$', s):
        return 'DROP', '非空间泛称'
    spatial = s.strip()
    if len(spatial) >= 2 and (
        (spatial.startswith('(') and spatial.endswith(')'))
        or (spatial.startswith('（') and spatial.endswith('）'))
    ):
        spatial = spatial[1:-1].strip()
    else:
        spatial = re.sub(r'[\(（][^\)）]*[\)）]\s*$', '', spatial).strip()
    if SPACE_HINT_RE.search(spatial):
        return 'KEEP', '空间名'
    return 'DROP', '未命中空间名规则'
