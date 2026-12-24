# -*- coding: utf-8 -*-
"""口径 B：把「设备版」自有图层的实体，注入「整理好的图纸」（跨图合并）。

用法：
  python merge_device_into_target.py <设备版.dxf> <目标图.dxf> <输出.dxf>
         [--exclude-prefix 2021年] [--only LAYER1,LAYER2] [--keep-xref]

默认行为：
  * 自动算「设备版独有图层」（用 ezdxf 解析两侧 modelspace 的 layer 集合相减，不做文本比对）
  * 排除 `<外部参照名>$0$<图层>` 形式的外来底图层（用 --exclude-prefix 指定外参名前缀，
    或 --keep-xref 保留）
  * 只新增实体 + 其依赖的块/图层/样式/线型；目标图原有内容一字不动
  * 保存后自动跑全套自检：逐层「产物 == 原值 + 注入值」、audit、DIMENSION 几何块、关键层计数

修掉 ezdxf Importer 的三处局限（详见 skill `自动化处理图纸skill` 口径 B 一节）：
  ① Dimension.copy() 会 discard("geometry") → DIMENSION 单独导入后按序回填几何块
  ② 块定义内部引用的 STYLE/LTYPE/DIMSTYLE 不会自动补齐 → 扫全 entitydb 后 import_table
  ③ import_table 的表名必须是复数（layers/linetypes/styles/dimstyles）
"""
import argparse
import collections
import io
import json
import os
from pathlib import Path
import re
import sys
import time

import ezdxf
from ezdxf.addons import Importer
from ezdxf.tools.handle import HandleGenerator
from skillcore.handles import max_dxf_handle
from skillcore.input import prepare_dxf_path
from skillcore.overlay import (audit_annotations, audit_labels, finite_values,
                               group_entities, load_floor_plan)
from skillcore.paths import UnsafeOutputError, assert_distinct_paths, atomic_target
from skillcore.print_manifest import file_info
from skillcore.validation import audit_fixes, report_ok, validate_dxf

SPECIAL = {'', 'BYLAYER', 'BYBLOCK'}
BOUND_XREF_RE = re.compile(r'^.+\$\d+\$.+$')


def log(*a):
    print(*a, flush=True)


def t():
    return time.strftime('%H:%M:%S')


def is_bound_xref_layer(layer: str) -> bool:
    return bool(BOUND_XREF_RE.match(layer or ''))


def translate_block(doc, block_name: str, dx: float, dy: float) -> int:
    block = doc.blocks.get(block_name)
    if block is None:
        return 0
    moved = 0
    for entity in block:
        entity.translate(dx, dy, 0)
        moved += 1
    return moved


def layer_count_errors(base, injected, actual, limit: int = 20) -> list[str]:
    errors: list[str] = []
    for layer in sorted(set(base) | set(injected) | set(actual)):
        expected = base.get(layer, 0) + injected.get(layer, 0)
        if actual.get(layer, 0) != expected:
            errors.append(
                f"{layer}: 原{base.get(layer, 0)} + 注入{injected.get(layer, 0)}"
                f" = 应{expected}, 实{actual.get(layer, 0)}"
            )
        if len(errors) >= limit:
            break
    return errors


def import_batch(src, tgt, entities, dx, dy):
    """Import a selected floor with separate dimension blocks for its offset."""
    importer = Importer(src, tgt)
    dimensions = [entity for entity in entities if entity.dxftype() == 'DIMENSION']
    others = [entity for entity in entities if entity.dxftype() != 'DIMENSION']
    pairs = []
    for selected in (others, dimensions):
        start = len(tgt.modelspace())
        importer.import_entities(selected, tgt.modelspace())
        imported = list(tgt.modelspace())[start:]
        if len(imported) != len(selected):
            raise ValueError('导入实体数量变化，拒绝静默丢失')
        pairs.extend(zip(selected, imported))
    geometry_blocks = {}
    for source, target in pairs:
        if dx or dy:
            target.translate(dx, dy, 0)
        if source.dxftype() != 'DIMENSION':
            continue
        geometry = source.dxf.get('geometry')
        if not geometry:
            raise ValueError(f'DIMENSION #{source.dxf.handle} 缺少几何块')
        if geometry not in geometry_blocks:
            imported_name = importer.import_block(geometry, rename=True)
            if dx or dy:
                translate_block(tgt, imported_name, dx, dy)
            geometry_blocks[geometry] = imported_name
        target.dxf.geometry = geometry_blocks[geometry]
    importer.finalize()
    return pairs


def ensure_layer(tgt, name, visible):
    if name in tgt.layers:
        if tgt.layers.get(name).is_off() == visible:
            raise ValueError(f'目标图已有图层 {name}，显示状态与配置不符')
        return
    layer = tgt.layers.new(name)
    if not visible:
        layer.off()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('src', help='设备版 DXF（提供实体）')
    ap.add_argument('dst', help='目标图 DXF（整理好的图纸）')
    ap.add_argument('out', help='输出 DXF')
    ap.add_argument('--exclude-prefix', default='',
                    help='额外排除的图层前缀（逗号分隔）；bound-XREF 已默认按结构排除')
    ap.add_argument('--keep-xref', action='store_true', help='连 XREF 层一起注入（默认排除）')
    ap.add_argument('--only', default='', help='只注入这些图层（逗号分隔）；给了就忽略自动差集')
    ap.add_argument('--offset', default='0,0',
                    help='★ 注入后平移量 "DX,DY"（设备版坐标 → 目标图坐标）。'
                         '默认 0,0。**两图面板框重合不代表坐标系重合**，必须先用几何投票法核实，'
                         '否则整套设备会整体错位（连廊踩过：真实 Δ=(+414015,-16890)，用 0 则错位 414 米）')
    ap.add_argument('--floor-plan', help='逐楼层源/目标窗口、偏移、图层与可见性的 JSON 配置')
    ap.add_argument('--device-text-pattern', default='', help='按设备名筛选图形簇的正则')
    ap.add_argument('--block-pattern', default='', help='保留块名命中的设备块')
    ap.add_argument('--label-re', default='', help='箱号正则，第一个捕获组为原标号声明楼层')
    ap.add_argument('--label-floor-map', default='', help='箱号楼层映射，如 D1=B1,1=F1')
    ap.add_argument('--report-json', help='实体映射、冲突、越框、原始记录保护报告')
    ap.add_argument('--no-oda-check', action='store_true',
                    help='保存后只做 audit/计数校验，不执行 ODA 回读')
    args = ap.parse_args()

    try:
        DX, DY = finite_values([float(v) for v in args.offset.split(',')], 2, 'offset')
        floors = load_floor_plan(args.floor_plan) if args.floor_plan else None
        if floors and any(s == '--offset' or s.startswith('--offset=') for s in sys.argv[1:]):
            raise ValueError('--floor-plan 与 --offset 不得同时指定')
        label_re = re.compile(args.label_re) if args.label_re else None
        if label_re and (label_re.groups < 1 or not floors):
            raise ValueError('--label-re 需要捕获楼层，且需要 --floor-plan')
        floor_map = {}
        for item in filter(None, args.label_floor_map.split(',')):
            key, separator, value = item.partition('=')
            if not separator or not key or not value:
                raise ValueError('--label-floor-map 需要 键=楼层')
            floor_map[key] = value
        protected = [args.src, args.dst] + ([args.floor_plan] if args.floor_plan else [])
        assert_distinct_paths(protected, args.out)
        report_path = args.report_json
        if floors and not report_path:
            report_path = str(Path(args.out).with_suffix('.overlay.json'))
        if report_path:
            assert_distinct_paths(protected + [args.out], report_path)
    except (UnsafeOutputError, ValueError, OSError) as exc:
        print(f"[X] {exc}")
        return 1

    # ★ 防呆：--offset 是默认值时**显著警告**。
    # 连廊实测：两图 `面积线` 面板框逐位相同，但框里的平面图整体挪了 2 格，
    # 真实 Δ=(+414015,-16890)。静默按 0 处理 = 整套设备错位 414 米 + 错 2 层。
    explicit_offset = any(s == '--offset' or s.startswith('--offset=') for s in sys.argv[1:])
    if not floors and not (DX or DY):
        print('=' * 78)
        print('⚠️  本次按 --offset %s 注入（%s）。' % (args.offset,
              '你显式指定了' if explicit_offset else '用的是默认值，你没指定'))
        print('    「面板框/图框逐位相同」**不能**证明坐标系相同 —— 两图可能是同一批图纸的')
        print('    不同版本：框没动、框里的平面图整体挪了位（连廊实测错位 414 米 + 错 2 层）。')
        print('    开工前必须先用内容几何投票核实：')
        print('      python scripts/vote_delta_by_content.py <设备版.dxf> <目标图.dxf> \\')
        print('          --panels "x0,x1;x0,x1" --exclude-layer <框图层>')
        print('    再用唯一文字（图名类）交叉验证；注入后必须跑：')
        print('      python scripts/verify_panel_floor.py <产物.dxf> --frame-layer <框图层> \\')
        print('          --label-re "<设备标签正则含捕获组>" --label-floor-map "<映射>"')
        print('=' * 78)

    excl = tuple(s for s in args.exclude_prefix.split(',') if s)

    t0 = time.time()
    source_path = prepare_dxf_path(args.src, allow_dwg=True).path
    target_path = prepare_dxf_path(args.dst, allow_dwg=True).path
    src = ezdxf.readfile(source_path)
    log('[%s] 设备版读取 %.1fs  块定义=%d 图层=%d  modelspace=%d'
        % (t(), time.time() - t0, len(src.blocks), len(src.layers), len(src.modelspace())))
    t0 = time.time()
    tgt = ezdxf.readfile(target_path)
    # Allocate above all raw handles, including records that ezdxf may not expose.
    highest_handle = max(max_dxf_handle(target_path),
                         max((int(key, 16) for key in tgt.entitydb), default=0))
    tgt.entitydb.handles = HandleGenerator(format(highest_handle + 1, 'X'))
    log('[%s] 目标图读取 %.1fs  块定义=%d 图层=%d  modelspace=%d'
        % (t(), time.time() - t0, len(tgt.blocks), len(tgt.layers), len(tgt.modelspace())))

    cs = collections.Counter(e.dxf.layer for e in src.modelspace())
    ct = collections.Counter(e.dxf.layer for e in tgt.modelspace())

    if args.only:
        wanted = {s for s in args.only.split(',') if s}
        missing = wanted - set(cs)
        if missing:
            log('  ! --only 里这些图层在设备版 modelspace 中无实体：%s' % sorted(missing))
        wanted &= set(cs)
    else:
        s_only = sorted(set(cs) - set(ct))
        xref_out = [nm for nm in s_only if is_bound_xref_layer(nm)]
        if args.keep_xref:
            wanted = set(s_only)
            xref_out = []
        else:
            wanted = {
                nm for nm in s_only
                if not is_bound_xref_layer(nm) and not nm.startswith(excl)
            }
            if excl:
                xref_out.extend(
                    nm for nm in s_only
                    if nm.startswith(excl) and nm not in xref_out
                )
        log('设备版独有图层 %d 个：注入 %d 个 / 排除 %d 个（%d 实体）'
            % (len(s_only), len(wanted), len(xref_out), sum(cs[n] for n in xref_out)))
        if xref_out:
            log('  排除 bound-XREF 图层: %s'
                % '、'.join('%s(%d)' % (name, cs[name]) for name in xref_out[:20]))

    base = dict(ct)   # 目标图逐层原值，合并后用来核对

    ents = [e for e in src.modelspace() if e.dxf.layer in wanted]
    if args.device_text_pattern or args.block_pattern:
        from clean_plan import select_device_entities
        ents = select_device_entities(src, wanted, text_pattern=args.device_text_pattern,
                                      block_pattern=args.block_pattern)
        log('设备类型筛选后 %d 个实体' % len(ents))
    overlay_report = {'source': str(args.src), 'target': str(args.dst),
                      'output': str(args.out), 'conflicts': [], 'annotations': [],
                      'entities': [], 'floors': [], 'outside_source_windows': []}
    try:
        if floors:
            grouped, outside = group_entities(ents, floors)
            overlay_report['outside_source_windows'] = outside
            if not any(grouped):
                raise ValueError('所有源窗口均未选中设备，检查图层和窗口')
        else:
            grouped = [ents]
        imported_entities = []
        for index, selected in enumerate(grouped):
            floor = floors[index] if floors else None
            dx, dy = floor['offset'] if floor else (DX, DY)
            if floor:
                ensure_layer(tgt, floor['target_layer'], floor['visible'])
            pairs = import_batch(src, tgt, selected, dx, dy)
            if floor:
                for _, imported in pairs:
                    imported.dxf.layer = floor['target_layer']
                    if imported.dxftype() == 'INSERT':
                        for attribute in imported.attribs:
                            attribute.dxf.layer = floor['target_layer']
                conflicts = audit_labels(pairs, floor, label_re, floor_map)
                for conflict in conflicts:
                    ensure_layer(tgt, conflict['review_layer'], floor['visible'])
                overlay_report['conflicts'].extend(conflicts)
                overlay_report['annotations'].extend(audit_annotations(pairs, floor))
                overlay_report['floors'].append({**floor, 'imported_entities': len(pairs)})
            for original, imported in pairs:
                imported_entities.append(imported)
                overlay_report['entities'].append({
                    'source_handle': original.dxf.handle, 'target_handle': imported.dxf.handle,
                    'floor': floor['floor'] if floor else '', 'layer': imported.dxf.layer,
                    'type': imported.dxftype(), 'offset': [dx, dy]})
        inject_cnt = collections.Counter(entity.dxf.layer for entity in imported_entities)
        log('导入 %d 个实体，源窗口外 %d 个，箱号待核 %d 条，标注待核 %d 条'
            % (len(imported_entities), len(overlay_report['outside_source_windows']),
               len(overlay_report['conflicts']), len(overlay_report['annotations'])))
    except (ValueError, ezdxf.DXFError) as exc:
        log('[X] 未写最终文件：%s' % exc)
        return 1
    imp = Importer(src, tgt)

    # ② 补齐被引用但缺失的表项（必须扫全 entitydb，否则漏 ATTRIB 的样式）
    def collect(container, acc):
        for e in container:
            d = e.dxf
            for attr, key in (('style', 'style'), ('dimstyle', 'dimstyle'), ('linetype', 'linetype')):
                try:
                    v = d.get(attr, None)
                except Exception:
                    continue
                if v and v not in SPECIAL:
                    acc[key].add(v)

    acc = {'style': set(), 'dimstyle': set(), 'linetype': set()}
    collect(list(tgt.entitydb.values()), acc)

    # ③ 表名必须复数
    for key, tname, table in (('style', 'styles', tgt.styles),
                              ('dimstyle', 'dimstyles', tgt.dimstyles),
                              ('linetype', 'linetypes', tgt.linetypes)):
        have = {x.dxf.name for x in table}
        miss = sorted(acc[key] - have)
        ok = 0
        for nm in miss:
            try:
                imp.import_table(tname, nm)
                ok += 1
            except Exception as ex:
                log('   ! %s 导入失败 %s: %s' % (tname, nm, ex))
        log('  %-9s 引用 %4d / 缺 %3d / 补上 %3d' % (tname, len(acc[key]), len(miss), ok))

    lay_have = {l.dxf.name for l in tgt.layers}
    lay_miss = sorted({e.dxf.layer for e in tgt.modelspace()} - lay_have)
    for nm in lay_miss:
        try:
            imp.import_table('layers', nm)
        except Exception:
            pass
    imp.finalize()
    log('  图层：使用 %d 个 / 缺 %d 个 / 补后共 %d 个'
        % (len({e.dxf.layer for e in tgt.modelspace()}), len(lay_miss), len(tgt.layers)))

    bad = [e for e in tgt.modelspace()
           if e.dxftype() == 'DIMENSION' and e.dxf.get('geometry', '*') not in tgt.blocks]
    log('  保存前 无效维度 %d 个' % len(bad))

    t0 = time.time()
    baseline_fixes = audit_fixes(target_path) if os.path.isfile(target_path) else ()

    try:
        with atomic_target(args.out) as staged:
            tgt.saveas(staged)
            from skillcore.raw_dxf import preserve_target_records
            overlay_report['preservation'] = preserve_target_records(target_path, staged)
            overlay_report['preservation']['output_path'] = str(Path(args.out).resolve())
            report = validate_dxf(
                staged,
                baseline_fixes=baseline_fixes,
                oda_check=not args.no_oda_check,
            )
            d2 = ezdxf.readfile(staged)
            c2 = collections.Counter()
            for e in d2.modelspace():
                if e.dxftype() == 'DIMENSION':
                    g = e.dxf.all_existing_dxf_attribs().get('geometry')
                    c2['有几何块' if (g and g in d2.blocks) else '无/缺几何块'] += 1
            cnew = collections.Counter(e.dxf.layer for e in d2.modelspace())
            count_errors = layer_count_errors(base, inject_cnt, cnew)
            if not report_ok(report) or c2.get('无/缺几何块') or count_errors:
                log('\n[X] 口径 B 产物自检失败：')
                for item in report.errors:
                    log('   E ' + item)
                for item in report.new_fixes:
                    log('   F ' + item)
                for item in count_errors:
                    log('   C ' + item)
                if c2.get('无/缺几何块'):
                    log('   D DIMENSION 缺几何块: %d' % c2['无/缺几何块'])
                raise RuntimeError('merge output validation failed')
            if report_path:
                overlay_report['status'] = (
                    'review' if overlay_report['conflicts'] or overlay_report['annotations']
                    else 'ok')
                overlay_report['inputs'] = {
                    'source': file_info(source_path), 'target': file_info(target_path)}
                overlay_report['output_sha256'] = file_info(staged)['sha256']
                with atomic_target(report_path) as report_stage:
                    report_stage.write_text(json.dumps(overlay_report, ensure_ascii=False,
                                                       indent=2), encoding='utf-8')
    except (RuntimeError, ValueError, OSError) as exc:
        log('[X] 未写最终文件：%s' % exc)
        return 1

    log('[%s] 写出 %s (%.1f MB) 用时 %.1fs'
        % (t(), args.out, os.path.getsize(args.out) / 1048576.0, time.time() - t0))
    log('\n================ 自检 ================')
    log('audit: errors=0 fixes=0（新增）')
    log('产物 modelspace=%d 图层=%d 块定义=%d' % (sum(cnew.values()), len(cnew), len(d2.blocks)))
    log('DIMENSION: %s' % dict(c2))
    log('全部 %d 个图层：产物实体数 == 目标图原值 + 注入值' % len(set(cnew) | set(base)))

    log('\n注入图层明细：')
    for nm in sorted(inject_cnt, key=lambda k: -inject_cnt[k]):
        log('  %6d  %s' % (inject_cnt[nm], nm))
    log('  合计 %d' % sum(inject_cnt.values()))
    return 0


if __name__ == '__main__':
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')
    sys.exit(main())
