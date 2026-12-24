# -*- coding: utf-8 -*-
"""HATCH 边界路径自交检测与清洗。

2026-12-24 某医院某楼实测：`一层柱` / `2层墙柱` / `三层墙柱` /
`四层墙柱` / `五层墙柱` 五个块的 SOLID HATCH，除正常柱截面小环外，各混入
一条 240~302 点、横跨整层的异常边界路径（flags=33，自交 100+ 次）。
fast 的偶奇扫描线和 full 的 ezdxf Path 都会把它填成盖住房间的灰色斜楔。

只处理 SOLID HATCH：当同一 HATCH 内某条边界路径的点数 ≥50、外接矩形尺寸
≥ 同 HATCH 其他路径中位数的 20 倍，且自交 ≥4 处时才丢弃；正常大外边界、
小柱截面和图案填充不会被误伤。
"""
from __future__ import annotations

import statistics


def _cross(origin, a, b):
    return ((a[0] - origin[0]) * (b[1] - origin[1])
            - (a[1] - origin[1]) * (b[0] - origin[0]))


def _on_segment(a, b, point, eps=1e-7):
    return (min(a[0], b[0]) - eps <= point[0] <= max(a[0], b[0]) + eps
            and min(a[1], b[1]) - eps <= point[1] <= max(a[1], b[1]) + eps)


def segments_intersect(a, b, c, d):
    """两条线段是否相交（含端点落在另一条线段上的情况）。"""
    d1 = _cross(a, b, c)
    d2 = _cross(a, b, d)
    d3 = _cross(c, d, a)
    d4 = _cross(c, d, b)
    if ((d1 > 0 and d2 < 0) or (d1 < 0 and d2 > 0)) and (
        (d3 > 0 and d4 < 0) or (d3 < 0 and d4 > 0)
    ):
        return True
    eps = 1e-9
    if abs(d1) <= eps and _on_segment(a, b, c):
        return True
    if abs(d2) <= eps and _on_segment(a, b, d):
        return True
    if abs(d3) <= eps and _on_segment(c, d, a):
        return True
    if abs(d4) <= eps and _on_segment(c, d, b):
        return True
    return False


def loop_self_intersections(points, limit=1):
    """返回闭合折线的自交对数；达到 limit 提前退出（默认只判有没有）。"""
    pts = [(float(point[0]), float(point[1])) for point in points]
    if len(pts) >= 2 and abs(pts[0][0] - pts[-1][0]) < 1e-9 and abs(
        pts[0][1] - pts[-1][1]
    ) < 1e-9:
        pts.pop()
    if len(pts) < 4:
        return 0

    segments = []
    total = len(pts)
    for index in range(total):
        start = pts[index]
        end = pts[(index + 1) % total]
        if abs(start[0] - end[0]) < 1e-9 and abs(start[1] - end[1]) < 1e-9:
            continue
        segments.append((
            start, end,
            min(start[0], end[0]), min(start[1], end[1]),
            max(start[0], end[0]), max(start[1], end[1]),
        ))
    count = len(segments)
    if count < 4:
        return 0

    hits = 0
    for left in range(count):
        a, b, ax0, ay0, ax1, ay1 = segments[left]
        for right in range(left + 2, count):
            if left == 0 and right == count - 1:
                continue
            c, d, bx0, by0, bx1, by1 = segments[right]
            if ax1 < bx0 or bx1 < ax0 or ay1 < by0 or by1 < ay0:
                continue
            if segments_intersect(a, b, c, d):
                hits += 1
                if hits >= limit:
                    return hits
    return hits


def loop_bbox(points):
    xs = [float(point[0]) for point in points]
    ys = [float(point[1]) for point in points]
    if not xs:
        return None
    return (min(xs), min(ys), max(xs), max(ys))


def filter_self_intersecting_loops(loops):
    """返回 (保留环, 丢弃记录)；丢弃记录含 point_count / bbox / self_intersections。"""
    if len(loops) < 3:
        return list(loops), []
    lengths = []
    bboxes = []
    for loop in loops:
        bbox = loop_bbox(loop)
        bboxes.append(bbox)
        lengths.append(max(bbox[2] - bbox[0], bbox[3] - bbox[1]) if bbox else 0.0)
    median = statistics.median(lengths)
    if median <= 0:
        return list(loops), []
    kept = []
    dropped = []
    for loop, bbox, length in zip(loops, bboxes, lengths):
        if len(loop) >= 50 and length >= median * 20.0:
            hits = loop_self_intersections(loop, limit=4)
            if hits >= 4:
                dropped.append({
                    "point_count": len(loop),
                    "bbox": bbox,
                    "self_intersections": hits,
                })
                continue
        kept.append(loop)
    return kept, dropped


def _boundary_path_info(boundary_path):
    """快速取边界路径的粗略 bbox 与顶点数（不展开弧/凸度，用于离群预筛）。"""
    points = []
    count = 0
    if hasattr(boundary_path, "vertices"):
        for vertex in boundary_path.vertices:
            points.append((float(vertex[0]), float(vertex[1])))
            count += 1
    else:
        for edge in boundary_path.edges:
            count += 2
            for attr in ("start", "end", "center"):
                value = getattr(edge, attr, None)
                if value is not None:
                    points.append((float(value[0]), float(value[1])))
    if not points:
        return None, count
    bbox = loop_bbox(points)
    return bbox, count


def sanitize_doc_hatches(doc, flatten_distance=1.0):
    """就地移除 ezdxf 文档中 HATCH 的自交边界路径；返回修复记录。

    同时覆盖 modelspace 与块定义，供 full 渲染器在 Frontend 绘制前调用。
    """
    from ezdxf.path import from_hatch

    records = []
    for block in doc.blocks:
        for hatch in list(block):
            if (hatch.dxftype() != "HATCH" or not hatch.dxf.solid_fill
                    or len(hatch.paths) < 3):
                continue
            infos = [_boundary_path_info(path) for path in hatch.paths]
            if any(bbox is None for bbox, _ in infos):
                continue
            lengths = [
                max(bbox[2] - bbox[0], bbox[3] - bbox[1])
                for bbox, _ in infos
            ]
            median = statistics.median(lengths)
            if median <= 0:
                continue
            candidates = [
                index for index, ((_, count), length) in enumerate(zip(infos, lengths))
                if count >= 50 and length >= median * 20.0
            ]
            if not candidates:
                continue
            try:
                ez_paths = list(from_hatch(hatch))
            except Exception:
                continue
            if len(ez_paths) != len(hatch.paths):
                continue
            remove = []
            paths = list(hatch.paths)
            for index in candidates:
                boundary_path = paths[index]
                ez_path = ez_paths[index]
                try:
                    points = [(point.x, point.y) for point in ez_path.flattening(
                        flatten_distance, segments=12
                    )]
                except Exception:
                    continue
                hits = loop_self_intersections(points, limit=4)
                if hits >= 4:
                    remove.append(boundary_path)
                    records.append({
                        "block": block.name,
                        "layer": hatch.dxf.layer,
                        "pattern": hatch.dxf.get("pattern_name", ""),
                        "point_count": len(points),
                        "bbox": loop_bbox(points),
                        "self_intersections": hits,
                    })
            for boundary_path in remove:
                hatch.paths.paths.remove(boundary_path)
    return records
