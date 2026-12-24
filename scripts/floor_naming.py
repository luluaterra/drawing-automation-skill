# -*- coding: utf-8 -*-
"""楼层命名规则 —— 单一来源（供 `snap_frames.py` / `verify_panel_floor.py` 共用）。

规则由用户 2026-09-28 定：

| 情况 | 图上怎么写 | 命名 |
|---|---|---|
| 单层 | `一层建筑设备管理平面图` | `1F` |
| 地下 | `地下一层…` | `B1`（不带 F） |
| 连续公用层 | `五~十一层…` | `5-11F` |
| 不连续共用层 | 4 层和 10 层共用 | `4F10F` |
| 机房层 | `机房层…` | `MACHINE` 占位（调用方按「最大数字层 + 1」定名） |

要点：**前面不留 0**（`01`→`1F`）；机房层的「最大数字层」只能按**真正有平面图**的框算，
否则会被残留编号带偏（病房楼曾算成 `13F`，实际 `12F`）。

本模块只做纯字符串处理：不读文件、不依赖第三方库。
"""
import re

# 图名（面板标题）常见后缀，用来把「机房层建筑设备管理平面图」压成「机房层」
TITLE_SUFFIX = ('建筑设备管理平面图', '设备管理平面图', '建筑设备平面图',
                '机电平面图', '建筑平面图', '设备平面图', '平面图', '详图', '大样图')

# 机房层占位符：数值要等看完全部框才能定（= 最大数字层 + 1）
MACHINE = '@MACHINE@'

# ★★ 房间编号正则 —— **单一来源**。
#    以前这个正则被 7 个脚本各抄一份、且都写成 `B[12]`，于是
#    `B30057`（地下三层）/ `M00001`（夹层）会**静默丢弃**、且事后查不出来。
#    对照：参考「设备点位视觉审查」skill 的实测，别的项目房号含 `B1/B2/B3` + 夹层 `M0`。
#    其它编号体系不要改这里，用各脚本的 `--num-re` 覆盖。
NUM_PATTERN = r'^(?:[BM][0-9]\d{4}|\d{6})$'
NUM_RE = re.compile(NUM_PATTERN)

_CN_D = {'一': 1, '二': 2, '三': 3, '四': 4, '五': 5,
         '六': 6, '七': 7, '八': 8, '九': 9}
_CN = dict((k, str(v)) for k, v in _CN_D.items())


def floor_label(prefix):
    """编号前缀 → 楼层名。

    - `B1`→`B1`、`M0`→`M0`（地下/夹层：带 F 反而错，故不加）
    - `01`→`1F`、`12`→`12F`（**前面不留 0**）
    - `-1`/`-1F`→`-1F`（负号楼层，不拼成 `-1FF`）
    """
    p = (prefix or '').strip()
    if not p:
        return ''
    if re.match(r'^[BbMm]\d+$', p):
        return p.upper()
    if p.isdigit():
        return str(int(p)) + 'F'
    m = re.match(r'^(-?\d+)\s*[Ff]?$', p)
    if m:
        return m.group(1) + 'F'
    return p + 'F'


def short_title(t):
    """从图名里取楼层短名（去掉「…平面图」这类后缀）；取不到返回空串。"""
    s = (t or '').strip()
    if not s:
        return ''
    for suf in TITLE_SUFFIX:
        if s.endswith(suf):
            s = s[:-len(suf)]
            break
    return s.strip(' -_　')


def _cn_to_int(t):
    """`十一`→11、`二十`→20、`三`→3；认不出返回 None。"""
    if not t:
        return None
    if t in _CN_D:
        return _CN_D[t]
    if t == '十':
        return 10
    if t.startswith('十'):
        return 10 + _CN_D.get(t[1:2], 0) if len(t) > 1 else 10
    if '十' in t:
        a, _, b = t.partition('十')
        hi = _CN_D.get(a)
        if hi is None:
            return None
        return hi * 10 + (_CN_D.get(b, 0) if b else 0)
    return None


def title_to_floor(title):
    """图名 → 楼层名；机房层返回 `MACHINE` 占位符，认不出返回空串。

    实测修过的四个坑（2026-09-30）：
      ① `B1层平面图` 曾被数字扫描吃掉 `B`，错成 `1F` → 现在**先认 B/M 前缀**
         （这条还会**制造同名碰撞**：两个真实框都叫 `1F`，后者覆盖前者）
      ② `地下一层、二层平面图` 曾只保留 `B1`、丢 `B2` → 现在逐个收集、非连续用并列写法
      ③ `屋顶层 / 屋面 / 夹层 / 标准层` 不含数字 → 返回空串，由调用方回落编号前缀并**告警**
         （**不编造**：夹层不等于 M0、标准层不等于任何具体层）
      ④ 连续用 `~/-/至/到` → `5-11F`；枚举用 `、/,/和` → `4F10F`（用户 2026-09-28 定）
    """
    s = short_title(title)
    if not s:
        return ''
    if '机房' in s:
        return MACHINE
    # ① 显式前缀优先：B1层 / M0 / b2 层
    m = re.search(r'([BbMm])\s*(\d+)\s*(?:层|楼|[Ff])?', s)
    if m:
        return m.group(1).upper() + m.group(2)
    # ② 地下：可能是单层，也可能多图共用（地下一层、二层）
    if '地下' in s:
        seg = s[s.index('地下'):]
        got = []
        for g in re.findall(r'[一二三四五六七八九十]+|\d+', seg):
            n = int(g) if g.isdigit() else _cn_to_int(g)
            if n:
                lab = 'B%d' % n
                if lab not in got:
                    got.append(lab)
        if not got:
            return ''
        if len(got) == 1:
            return got[0]
        if re.search(r'[~～\-—]|至|到', seg):
            return '%s-%s' % (got[0], got[-1])
        return ''.join(got)
    # ③ 地上：汉字数字 → 阿拉伯数字
    s2 = re.sub(r'[一二三四五六七八九十]+',
                lambda mm: str(_cn_to_int(mm.group(0)) or mm.group(0)), s)
    nums = sorted(set(int(x) for x in re.findall(r'\d+', s2)))
    if not nums:
        return ''
    if len(nums) == 1:
        return '%dF' % nums[0]
    if re.search(r'[~～\-—]|至|到', s2):
        return '%d-%dF' % (nums[0], nums[-1])
    return ''.join('%dF' % n for n in nums)


def norm_floor(s):
    """归一化楼层写法，用来判两个写法是不是同一层（去掉「不一致」告警噪声）：
    `一层`/`1F`→`1`；`地下一层`/`B1F`→`B1`；`五~十一层`→`5-11`。
    """
    t = (s or '').strip()
    if not t:
        return ''
    t = t.replace('十一', '11').replace('十', '10')
    t = ''.join(_CN.get(ch, ch) for ch in t)
    t = t.replace('~', '-').replace('～', '-').replace('—', '-')
    t = t.rstrip('Ff层')
    if t.startswith('地下'):
        t = 'B' + t[2:]
    return t.strip(' -')


def floor_members(label):
    """Expand a normalized single/shared floor label into canonical members."""
    text = str(label or '').strip().upper()
    text = text.replace('～', '-').replace('~', '-').replace('—', '-')
    leading = re.fullmatch(r'F(\d+)', text)
    if leading:
        return {str(int(leading.group(1)))}
    interval = re.fullmatch(r'([BM]?)(\d+)[F层]?\s*-\s*([BM]?)(\d+)[F层]?', text)
    if interval:
        prefix, start, end_prefix, end = interval.groups()
        end_prefix = end_prefix or prefix
        if prefix != end_prefix or int(start) > int(end) or int(end) - int(start) > 200:
            return set()
        return {prefix + str(number) for number in range(int(start), int(end) + 1)}
    if re.fullmatch(r'(?:[BM]?\d+F?)+', text):
        return {prefix + str(int(number))
                for prefix, number in re.findall(r'([BM]?)(\d+)F?', text)}
    normalized = norm_floor(text)
    return {normalized} if normalized else set()


def resolve_machine(labels):
    """把一批楼层名（含 `MACHINE` 占位符）解析成最终命名。

    `MACHINE` 的项按「其余项里最大数字层 + 1」替换；返回新列表。
    """
    mx = 0
    for lab in labels:
        if lab and lab != MACHINE:
            for n in re.findall(r'\d+', lab):
                mx = max(mx, int(n))
    return [('%dF' % (mx + 1)) if lab == MACHINE else lab for lab in labels]
