# -*- coding: utf-8 -*-
"""把某个图层上「块参照里的文字」提出来单独保留，其余图形全部删掉。

场景：`EVTR`（电梯）这类图层上全是 INSERT，块里既有轿厢图形（LWPOLYLINE）
又有必须留的标注文字（`DT01/DT02/DT03`、`医梯`、`污梯`）。
整层保留会带进不要的图形，整层删除会丢掉文字 —— 用本脚本只把文字搬出来。

做法：对目标层的每个 INSERT 调 `virtual_entities()` 拿到**已按插入点/比例/旋转变换过**的
文字副本（TEXT / MTEXT / ATTRIB→TEXT），改到 `--out-layer` 层写回模型空间；
然后把目标层上的所有实体删掉。**只搬文字，不改字高/内容/位置。**

`clean_plan.py --profile pure` 会 import 这里的 `extract_block_text()`，
所以本文件的函数签名被别处依赖，改参数要一起改。

用法:
  python scripts/explode_layer_text.py <in.dxf> <out.dxf> <layer> [--out-layer 名]

示例:
  python scripts/explode_layer_text.py 中间.dxf 最终.dxf "示例项目底图$0$EVTR" \
      --out-layer "000_电梯文字"

退出码: 0 正常；2 目标层没有实体；3 目标层上一个文字都没提到（防静默丢）
"""
import io
import sys
import tempfile
from pathlib import Path

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')

import argparse
import logging

import ezdxf
from skillcore.input import prepare_dxf_path
from skillcore.output import finalize_dxf
from skillcore.paths import UnsafeOutputError, assert_distinct_paths
from skillcore.validation import audit_fixes, report_ok

logging.getLogger('ezdxf').setLevel(logging.ERROR)

TEXTLIKE = ('TEXT', 'MTEXT', 'ATTRIB', 'ATTDEF')


def text_of(e):
    """取实体文字内容（TEXT/ATTRIB 用 .text，MTEXT 用 .text，ATTDEF 用 .text）。"""
    try:
        return str(e.dxf.text)
    except Exception:
        try:
            return str(e.text)
        except Exception:
            return ''


def extract_block_text(doc, msp, layer, out_layer, log=print, delete=True):
    """把 `layer` 上块参照内的文字搬到 `out_layer`；delete=True 时把该层实体全删。

    返回 (got, n_deleted)。got 是 [(类型, 内容, 来源块名), ...]。
    **不写文件**，由调用方决定何时保存。
    """
    targets = [e for e in msp if e.dxf.layer == layer]
    if not targets:
        log('[!] 图层 %s 上没有实体，跳过。' % layer)
        return [], 0

    inserts = [e for e in targets if e.dxftype() == 'INSERT']
    plain_text = [e for e in targets if e.dxftype() in TEXTLIKE]

    if out_layer not in doc.layers:
        doc.layers.add(out_layer, color=7)

    got = []
    for ins in inserts:
        blk = ins.dxf.name
        try:
            virt = list(ins.virtual_entities())
        except Exception as ex:
            log('  [!] 块 %s 提取失败: %s' % (blk, ex))
            continue
        for v in virt:
            if v.dxftype() in TEXTLIKE:
                v.dxf.layer = out_layer
                msp.add_entity(v)
                got.append((v.dxftype(), text_of(v)[:40], blk))
        # ATTRIB 单独兜一遍（virtual_entities 不一定带出来）
        for at in getattr(ins, 'attribs', []):
            h = 2.5
            try:
                h = at.dxf.get('height', 2.5) or 2.5
            except Exception:
                pass
            t = msp.add_text(at.dxf.text, dxfattribs={'height': h})
            t.dxf.layer = out_layer
            t.dxf.insert = at.dxf.insert
            try:
                t.dxf.rotation = at.dxf.rotation
            except Exception:
                pass
            got.append(('ATTRIB', str(at.dxf.text)[:40], blk))

    # 目标层上本来就是散文字（不在块里）的：直接改层保住，不搬
    for e in plain_text:
        e.dxf.layer = out_layer
        got.append((e.dxftype(), text_of(e)[:40], '(散文字)'))

    n_del = 0
    if delete:
        for e in list(msp):
            if e.dxf.layer == layer:
                msp.delete_entity(e)
                n_del += 1
    return got, n_del


def main():
    ap = argparse.ArgumentParser(description='把图层上块参照内的文字提出来单独保留')
    ap.add_argument('dxf')
    ap.add_argument('out')
    ap.add_argument('layer', help='要处理的原图层（处理完该层实体全删）')
    ap.add_argument('--out-layer', default='000_块内文字', help='文字落到哪个层（默认 000_块内文字）')
    ap.add_argument('--keep-geometry', action='store_true',
                    help='只提取文字，不删除原图层实体（默认删除）')
    ap.add_argument('--dry-run', action='store_true', help='只报告，不写文件')
    ap.add_argument('--no-oda-check', action='store_true', help='跳过 ODA DXF→DWG 回读校验')
    a = ap.parse_args()

    try:
        assert_distinct_paths([a.dxf], a.out)
    except UnsafeOutputError as exc:
        print(f'[X] {exc}')
        return 1

    prepared = prepare_dxf_path(a.dxf)
    doc = ezdxf.readfile(prepared.path)
    baseline_fixes = audit_fixes(prepared.path)
    msp = doc.modelspace()

    n_targets = sum(1 for e in msp if e.dxf.layer == a.layer)
    if not n_targets:
        print('[!] 图层 %s 上没有实体，什么都没做。' % a.layer)
        return 2

    if a.keep_geometry:
        print('%s' % a.dxf)
        print('目标层: %s ｜ 实体 %d 个（只搬文字，保留原图形）' % (a.layer, n_targets))
        got, _ = extract_block_text(doc, msp, a.layer, a.out_layer, delete=False)
        print('提取到文字 %d 条 → 层 %s' % (len(got), a.out_layer))
        for ty, txt, blk in got[:40]:
            print('   %-6s %-24s ← %s' % (ty, txt, blk))
        if not got:
            print('[X] 目标层上一个文字都没提到 —— 不写文件。')
            return 3
        if a.dry_run:
            print('--dry-run：未写文件。')
            return 0
        output_parent = Path(a.out).expanduser().resolve(strict=False).parent
        output_parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix='explode_layer_text_', dir=output_parent) as td:
            staged = Path(td) / 'output.dxf'
            doc.saveas(staged)
            report = finalize_dxf(
                staged,
                a.out,
                baseline_fixes=baseline_fixes,
                oda_check=not a.no_oda_check,
            )
        if not report_ok(report):
            print('[X] 产物校验失败：')
            for item in report.errors:
                print('    ' + item)
            return 1
        print('输出: %s' % a.out)
        return 0

    print('%s' % a.dxf)
    print('目标层: %s ｜ 实体 %d 个' % (a.layer, n_targets))
    got, n_del = extract_block_text(doc, msp, a.layer, a.out_layer)
    print('提取到文字 %d 条 → 层 %s' % (len(got), a.out_layer))
    for ty, txt, blk in got[:40]:
        print('   %-6s %-24s ← %s' % (ty, txt, blk))
    if len(got) > 40:
        print('   ...（共 %d 条）' % len(got))

    if not got:
        print('[X] 目标层上一个文字都没提到 —— 不写文件，避免「层删了文字也没了」。')
        return 3

    print('删除原层 %s 上 %d 个实体（图形已丢，文字已搬到 %s）' % (a.layer, n_del, a.out_layer))

    if a.dry_run:
        print('--dry-run：未写文件。')
        return 0

    output_parent = Path(a.out).expanduser().resolve(strict=False).parent
    output_parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='explode_layer_text_', dir=output_parent) as td:
        staged = Path(td) / 'output.dxf'
        doc.saveas(staged)
        report = finalize_dxf(
            staged,
            a.out,
            baseline_fixes=baseline_fixes,
            oda_check=not a.no_oda_check,
        )
    if not report_ok(report):
        print('[X] 产物校验失败：')
        for item in report.errors:
            print('    ' + item)
        return 1
    print('输出: %s' % a.out)
    return 0


if __name__ == '__main__':
    sys.exit(main())
