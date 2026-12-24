# -*- coding: utf-8 -*-
"""用「内容几何投票」求两张 DXF 的平移量 Δ（最可靠的配准法）。

原理：把两图的实体拆成「线段」，按 (dx,dy) 建索引；同向同长的线段两两配对，
     投票偏移量，取众数 = 真实 Δ。

用法：
  python vote_delta_by_content.py <A.dxf> <B.dxf> [选项]

常用选项：
  --window x0,y0,x1,y1   只看 B 图这个窗口内的线段（推荐：先框住一层/一块面板）
  --panels "x0,x1;x0,x1;..."  ★ 逐面板分别投票（强烈推荐）——
                         每块面板的冠军 Δ 不同 = 两图平面图排列不同，必须按面板处理
  --exclude-layer 面积线   ★ 排除「框/图框」图层（可多次）。**不排除会把票全投给 (0,0)！**
  --exclude-prefix 2021年  排除外部参照图层（可多次）
  --exclude-b-layer 面积线  只从 B 图索引里排除（一般同 --exclude-layer 即可）
  --top 5                每个面板打印前 N 个候选
  --type LINE,LWPOLYLINE 限定实体类型（默认全用）

输出：每个面板的 Δ 候选 + 票数。取票数最高的，再用「唯一文字」交叉验证。
"""
import argparse
import collections
import io
import json
import math
import sys

import ezdxf
from skillcore.input import prepare_dxf_path
from skillcore.paths import UnsafeOutputError, assert_distinct_paths, atomic_target
from skillcore.registration import register_translation

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')


def segs(e):
    """把实体拆成线段集合 [(p1, p2)]，端点取整、无序归一。"""
    t = e.dxftype()
    d = e.dxf
    out = []
    try:
        if t == 'LINE':
            a, b = d.start, d.end
            out.append((a.x, a.y, b.x, b.y))
        elif t == 'LWPOLYLINE':
            pts = [(p[0], p[1]) for p in e.get_points('xy')]
            if getattr(d, 'closed', 0) and pts:
                pts = pts + [pts[0]]
            for i in range(len(pts) - 1):
                out.append((pts[i][0], pts[i][1], pts[i + 1][0], pts[i + 1][1]))
        elif t == 'POLYLINE':
            pts = [(v.dxf.location.x, v.dxf.location.y) for v in e.vertices]
            if getattr(d, 'closed', 0) and pts:
                pts = pts + [pts[0]]
            for i in range(len(pts) - 1):
                out.append((pts[i][0], pts[i][1], pts[i + 1][0], pts[i + 1][1]))
        elif t in ('ARC', 'CIRCLE'):
            c, r = d.center, d.radius
            if t == 'CIRCLE':
                a0, a1 = 0.0, 2 * math.pi
            else:
                a0 = math.radians(d.start_angle or 0.0)
                a1 = math.radians(d.end_angle or 360.0)
                if a1 <= a0:
                    a1 += 2 * math.pi
            n = 16
            pts = [(c.x + r * math.cos(a0 + (a1 - a0) * i / n),
                    c.y + r * math.sin(a0 + (a1 - a0) * i / n)) for i in range(n + 1)]
            for i in range(n):
                out.append((pts[i][0], pts[i][1], pts[i + 1][0], pts[i + 1][1]))
    except Exception:
        return []
    res = []
    for a, b, c, e2 in out:
        p = (round(a), round(b))
        q = (round(c), round(e2))
        res.append((p, q) if p <= q else (q, p))
    return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('a')
    ap.add_argument('b')
    ap.add_argument('--window', default='', help='x0,y0,x1,y1：只索引 B 图该窗口内的线段')
    ap.add_argument('--panels', default='', help='"x0,x1;x0,x1;..."：逐面板分别投票')
    ap.add_argument('--exclude-layer', action='append', default=[],
                    help='排除的图层（可多次）。★ 一定要排除框/图框图层，否则票全给 (0,0)')
    ap.add_argument('--exclude-b-layer', action='append', default=[],
                    help='只从 B 图索引排除的图层（可多次）')
    ap.add_argument('--exclude-prefix', action='append', default=[],
                    help='排除图层名前缀，如外部参照 2021年（可多次）')
    ap.add_argument('--type', default='', help='限定实体类型，逗号分隔；默认全部')
    ap.add_argument('--top', type=int, default=5)
    ap.add_argument('--floor-plan', default='',
                    help='按 JSON floors 配置逐层做内容几何注册')
    ap.add_argument('--json-report', default='',
                    help='楼层注册模式的 enriched JSON 输出路径')
    args = ap.parse_args()
    if args.floor_plan and args.json_report:
        try:
            assert_distinct_paths([args.a, args.b, args.floor_plan], args.json_report)
        except UnsafeOutputError as exc:
            print('[X] %s' % exc, file=sys.stderr)
            return 2
    args.a = str(prepare_dxf_path(args.a).path)
    args.b = str(prepare_dxf_path(args.b).path)

    excl = set(args.exclude_layer)
    excl_b = set(args.exclude_b_layer) | excl
    pre = tuple(args.exclude_prefix)
    types = {s for s in args.type.split(',') if s}

    def keep(e, exclset):
        ly = e.dxf.layer
        if ly in exclset:
            return False
        if pre and ly.startswith(pre):
            return False
        if types and e.dxftype() not in types:
            return False
        return True

    print('读取 A = %s' % args.a, flush=True)
    da = ezdxf.readfile(args.a)
    print('读取 B = %s' % args.b, flush=True)
    db = ezdxf.readfile(args.b)

    if args.floor_plan:
        if args.window or args.panels or args.exclude_layer or args.exclude_b_layer or args.exclude_prefix or args.type:
            print('[X] --floor-plan 与 --window/--panels/--exclude-* / --type 不可组合，楼层配置请用 source_bbox、target_bbox、layers', file=sys.stderr)
            return 2
        with open(args.floor_plan, 'r', encoding='utf-8') as fh:
            config = json.load(fh)
        if not isinstance(config, dict):
            print('[X] --floor-plan JSON 根节点必须是对象', file=sys.stderr)
            return 2
        floors = config.get('floors')
        if not isinstance(floors, list):
            print('[X] --floor-plan JSON 必须包含 floors 数组', file=sys.stderr)
            return 2
        failed = False
        for floor in floors:
            if not isinstance(floor, dict):
                print('[X] floors 项必须是对象', file=sys.stderr)
                return 2
            try:
                layers = floor.get('layers')
                if (not isinstance(layers, list) or not layers
                        or any(not isinstance(layer, str) or not layer.strip() for layer in layers)):
                    raise ValueError('每层 layers 必须填写已确认的建筑图层名称数组，避免图框参与配准')
                registration = register_translation(
                    da,
                    db,
                    floor['source_bbox'],
                    floor['target_bbox'],
                    layers=layers,
                    tolerance=float(floor.get('tolerance', 1.0)),
                    min_matches=int(floor.get('min_matches', 3)),
                )
            except (KeyError, TypeError, ValueError) as exc:
                print('[X] 楼层配置无效: %s' % exc, file=sys.stderr)
                return 2
            floor['offset'] = registration['offset']
            floor['registration'] = registration
            name = floor.get('floor', '<未命名>')
            print('楼层 %s: status=%s matches=%d runner_up=%d offset=%s' % (
                name,
                registration['status'],
                registration['matches'],
                registration['runner_up_matches'],
                registration['offset'],
            ), flush=True)
            if registration['status'] != 'ok':
                failed = True
        if args.json_report:
            with atomic_target(args.json_report) as report_path:
                with open(report_path, 'w', encoding='utf-8') as fh:
                    json.dump(config, fh, ensure_ascii=False, indent=2)
                    fh.write('\n')
        else:
            print('提示：未提供 --json-report，未写 enriched JSON。', flush=True)
        return 1 if failed else 0

    ms_a = [e for e in da.modelspace() if keep(e, excl)]
    ms_b = [e for e in db.modelspace() if keep(e, excl_b)]
    print('A 参与实体 %d / B 参与实体 %d' % (len(ms_a), len(ms_b)), flush=True)

    win = None
    if args.window:
        win = [float(v) for v in args.window.split(',')]

    idx = collections.defaultdict(list)
    for e in ms_b:
        for (p, q) in segs(e):
            if win and not (win[0] <= p[0] <= win[2] and win[1] <= p[1] <= win[3]
                            and win[0] <= q[0] <= win[2] and win[1] <= q[1] <= win[3]):
                continue
            idx[(q[0] - p[0], q[1] - p[1])].append(p)
    print('B 图索引：%d 个方向键 / %d 条线段' % (len(idx), sum(len(v) for v in idx.values())), flush=True)

    panels = []
    if args.panels:
        for part in args.panels.split(';'):
            x0, x1 = (float(v) for v in part.split(','))
            panels.append((x0, x1, 'x[%.0f,%.0f]' % (x0, x1)))
    else:
        panels.append((None, None, '全部'))

    print('\n===== Δ 投票（B 图坐标 − A 图坐标）=====')
    for x0, x1, nm in panels:
        votes = collections.Counter()
        nseg = 0
        for e in ms_a:
            for (p, q) in segs(e):
                if x0 is not None and not (x0 <= p[0] <= x1):
                    continue
                nseg += 1
                for tp in idx.get((q[0] - p[0], q[1] - p[1]), ()):
                    votes[(tp[0] - p[0], tp[1] - p[1])] += 1
        tot = sum(votes.values())
        print('\n  [%s] 参与线段 %d，配对命中 %d' % (nm, nseg, tot))
        for (dx, dy), c in votes.most_common(args.top):
            print('      Δ=(%+9d, %+8d)  票 %6d  (%.1f%%)' % (dx, dy, c, 100.0 * c / tot if tot else 0))
        if tot and votes.most_common(1)[0][1] < 50:
            print('      ⚠️ 冠军票数 < 50，证据弱：换窗口 / 确认是否排除了框图层 / 该面板可能没有自有建筑')

    print('\n提示：取冠军 Δ 后，务必用「唯一文字（图名类）」交叉验证：\n'
          '   A 图某条唯一文字坐标 + Δ 应 ≈ B 图同一条文字坐标。')


if __name__ == '__main__':
    sys.exit(main())
