"""Floor selection and annotation audit for device overlays."""
from __future__ import annotations

import collections
import json
import math
from pathlib import Path
import re

from ezdxf import bbox
from ezdxf.math import OCSTransform, TransformError

from skillcore.text import mtext_plain


_ANNOTATION_TYPES = {'TEXT', 'MTEXT', 'ATTRIB', 'LEADER', 'MULTILEADER'}


def floor_key(value):
    value = str(value).strip().upper()
    match = re.fullmatch(r'(?:F(\d+)|(\d+)F?)', value)
    if match:
        return str(int(match.group(1) or match.group(2)))
    return value.rstrip('F')


def finite_values(values, count, name):
    if not isinstance(values, (list, tuple)) or len(values) != count:
        raise ValueError(f'{name} 必须包含 {count} 个数值')
    result = [float(value) for value in values]
    if not all(math.isfinite(value) for value in result):
        raise ValueError(f'{name} 含非有限数值')
    return result


def load_floor_plan(path):
    data = json.loads(Path(path).read_text(encoding='utf-8-sig'))
    floors = data.get('floors')
    if not isinstance(floors, list) or not floors:
        raise ValueError('楼层配置需要非空 floors 数组')
    result = []
    for item in floors:
        entry = dict(item)
        floor = entry.get('floor', '')
        if not str(floor).strip():
            raise ValueError('每组必须指定 floor')
        entry['source_bbox'] = finite_values(entry.get('source_bbox'), 4, 'source_bbox')
        entry['target_bbox'] = finite_values(entry.get('target_bbox'), 4, 'target_bbox')
        entry['offset'] = finite_values(entry.get('offset'), 2, 'offset')
        for field in ('source_bbox', 'target_bbox'):
            x0, y0, x1, y1 = entry[field]
            if x0 >= x1 or y0 >= y1:
                raise ValueError(f'{field} 需要 x0 < x1、y0 < y1')
        if 'registration' in entry and entry['registration'].get('status') != 'ok':
            raise ValueError(f'{floor} 几何配准尚未通过')
        entry.setdefault('target_layer', f'设备_{floor}')
        entry.setdefault('visible', True)
        if not isinstance(entry['visible'], bool):
            raise ValueError('visible 必须是布尔值')
        if not isinstance(entry['target_layer'], str) or not entry['target_layer'].strip():
            raise ValueError('target_layer 必须是非空字符串')
        if any(floor_key(floor) == floor_key(previous['floor']) for previous in result):
            raise ValueError(f'楼层重复配置 {floor}')
        for previous in result:
            a, b = entry['source_bbox'], previous['source_bbox']
            if max(a[0], b[0]) < min(a[2], b[2]) and max(a[1], b[1]) < min(a[3], b[3]):
                raise ValueError(f'源窗口重叠 {floor} / {previous["floor"]}')
            previous_layers = {previous['target_layer'].casefold(),
                               (previous['target_layer'] + '_箱号待核').casefold()}
            current_layers = {entry['target_layer'].casefold(),
                              (entry['target_layer'] + '_箱号待核').casefold()}
            if previous_layers & current_layers:
                raise ValueError('不同楼层的 target_layer 及箱号待核图层不得重名（不区分大小写）')
        result.append(entry)
    return result


def in_box(point, bounds):
    return bounds[0] <= point[0] <= bounds[2] and bounds[1] <= point[1] <= bounds[3]


def entity_point(entity):
    kind = entity.dxftype()
    if kind in ('INSERT', 'TEXT', 'MTEXT', 'ATTRIB'):
        point = entity.dxf.insert
        return point.x, point.y
    if kind == 'DIMENSION':
        point = entity.dxf.defpoint
        return point.x, point.y
    bounds = bbox.extents([entity], fast=True)
    if not bounds.has_data:
        raise ValueError(f'不能确定实体范围 {kind} #{entity.dxf.handle}')
    return bounds.center.x, bounds.center.y


def group_entities(entities, floors):
    grouped = [[] for _ in floors]
    outside = []
    for entity in entities:
        point = entity_point(entity)
        hits = [index for index, floor in enumerate(floors)
                if in_box(point, floor['source_bbox'])]
        if len(hits) > 1:
            raise ValueError(f'实体 #{entity.dxf.handle} 同时落入多个源窗口')
        if hits:
            grouped[hits[0]].append(entity)
        else:
            outside.append({'source_handle': entity.dxf.handle,
                            'type': entity.dxftype(), 'point': list(point)})
    return grouped, outside


def label_text(entity):
    if entity.dxftype() == 'MTEXT':
        return mtext_plain(entity.text, ' ').strip()
    return entity.dxf.get('text', '').strip()


def _annotation_pairs(source, target, parent_matrix=None, block_path=()):
    """Walk matching block contents without modifying shared definitions.

    Attached attributes already use their INSERT's parent coordinates. Block
    contents use the INSERT matrix, followed by any enclosing INSERT matrices.
    """
    kind = source.dxftype()
    if kind != target.dxftype():
        raise ValueError('导入标注类型发生变化')
    if kind in _ANNOTATION_TYPES:
        if kind in ('TEXT', 'MTEXT', 'ATTRIB') and label_text(source) != label_text(target):
            raise ValueError('导入标注文字发生变化')
        yield source, target, parent_matrix
        return
    if kind != 'INSERT':
        return
    source_block, target_block = source.block(), target.block()
    if source_block is None or target_block is None:
        raise ValueError('标注审查遇到缺失块定义')
    block_key = source_block.block_record_handle
    if block_key in block_path:
        raise ValueError(f'标注审查遇到循环块引用 {source.dxf.name}')
    path = (*block_path, block_key)
    source_refs = list(source.multi_insert()) if source.mcount > 1 else [source]
    target_refs = list(target.multi_insert()) if target.mcount > 1 else [target]
    if len(source_refs) != len(target_refs):
        raise ValueError('导入阵列块数量发生变化')
    selected_types = _ANNOTATION_TYPES | {'INSERT'}
    source_children = [entity for entity in source_block if entity.dxftype() in selected_types]
    target_children = [entity for entity in target_block if entity.dxftype() in selected_types]
    if len(source_children) != len(target_children):
        raise ValueError('导入块内标注数量发生变化')
    for source_ref, target_ref in zip(source_refs, target_refs):
        if len(source_ref.attribs) != len(target_ref.attribs):
            raise ValueError('导入块属性数量发生变化')
        for source_attr, target_attr in zip(source_ref.attribs, target_ref.attribs):
            yield from _annotation_pairs(source_attr, target_attr, parent_matrix, path)
        matrix = target_ref.matrix44()
        if parent_matrix is not None:
            matrix = matrix @ parent_matrix
        for source_child, target_child in zip(source_children, target_children):
            yield from _annotation_pairs(source_child, target_child, matrix, path)


def _original_handle(entity):
    if entity.dxf.handle is not None:
        return entity.dxf.handle
    original = entity.origin_of_copy
    return (original if original is not None else entity).dxf.handle


def audit_labels(pairs, floor, label_re, floor_map):
    """Return every conflicting label, retaining original text and handles."""
    if not label_re:
        return []
    labels = []
    for original, imported in pairs:
        for source, target, _matrix in _annotation_pairs(original, imported):
            if source.dxftype() not in ('TEXT', 'MTEXT', 'ATTRIB'):
                continue
            text = label_text(source)
            match = label_re.search(text)
            if match:
                declared = floor_map.get(match.group(1), match.group(1))
                labels.append((original, imported, source, target, text, declared))
    counts = collections.Counter(item[4] for item in labels)
    conflicts = []
    for original, imported, source, target, text, declared in labels:
        reasons = []
        if counts[text] > 1:
            reasons.append('同层箱号重复')
        if floor_key(declared) != floor_key(floor['floor']):
            reasons.append('箱号声明楼层与所在楼层不符')
        if reasons:
            review_layer = floor['target_layer'] + '_箱号待核'
            imported.dxf.layer = review_layer
            conflicts.append({'floor': floor['floor'], 'text': text,
                              'declared_floor': declared,
                              'source_handle': original.dxf.handle,
                              'target_handle': imported.dxf.handle,
                              'source_annotation_handle': _original_handle(source),
                              'target_annotation_handle': _original_handle(target),
                              'review_layer': review_layer, 'reasons': reasons})
    return conflicts


def audit_annotations(pairs, floor):
    issues = []
    for source, target in pairs:
        for source_annotation, annotation, matrix in _annotation_pairs(source, target):
            if annotation.dxf.get('invisible', 0):
                continue
            if annotation.dxftype() == 'ATTRIB' and annotation.dxf.get('flags', 0) & 1:
                continue
            entry = {'floor': floor['floor'], 'source_handle': source.dxf.handle,
                     'target_handle': target.dxf.handle, 'type': annotation.dxftype(),
                     'source_annotation_handle': _original_handle(source_annotation),
                     'target_annotation_handle': _original_handle(annotation)}
            if matrix is not None:
                if (annotation.dxftype() in ('TEXT', 'MTEXT', 'ATTRIB') and
                        not OCSTransform(annotation.dxf.extrusion, matrix).scale_uniform):
                    issues.append({**entry, 'reason': '块内文字非等比缩放，范围需要人工复核'})
                    continue
                try:
                    annotation = annotation.copy().transform(matrix)
                except (NotImplementedError, TransformError) as exc:
                    issues.append({**entry, 'reason': f'标注变换无法计算，需要人工复核：{exc}'})
                    continue
            bounds = bbox.extents([annotation], fast=True)
            frame = floor['target_bbox']
            if not bounds.has_data:
                issues.append({**entry, 'reason': '标注范围无法计算，需要人工复核'})
            elif not (in_box(bounds.extmin, frame) and in_box(bounds.extmax, frame)):
                issues.append({**entry, 'reason': '标注越出目标楼层框',
                               'bbox': [bounds.extmin.x, bounds.extmin.y,
                                        bounds.extmax.x, bounds.extmax.y]})
    return issues
