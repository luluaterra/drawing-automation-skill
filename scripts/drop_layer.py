# -*- coding: utf-8 -*-
"""删除 DXF 中指定图层在 ENTITIES 段内的全部实体，其余字节原样写回。
用法: drop_layer.py <in.dxf> <out.dxf> <layer1> [layer2 ...]
"""
import sys, io
from skillcore.input import prepare_dxf_path
from skillcore.paths import UnsafeOutputError, assert_distinct_paths, atomic_target
from skillcore.validation import audit_fixes, report_ok, validate_dxf

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')

src_arg, dst = sys.argv[1], sys.argv[2]
try:
    assert_distinct_paths([src_arg], dst)
except UnsafeOutputError as exc:
    print(f'[X] {exc}')
    sys.exit(1)
src = str(prepare_dxf_path(src_arg).path)
baseline_fixes = audit_fixes(src)
drops = set(a.encode('utf-8') for a in sys.argv[3:])
sec = None
pend = False
buf = []
skip = False
n_skip = 0
n_keep = 0


def flush(fo):
    global n_skip, n_keep
    if not buf:
        return
    if skip:
        n_skip += 1
    else:
        n_keep += 1
        for line in buf:
            fo.write(line)


try:
    with atomic_target(dst) as temp_output:
        with open(src, 'rb') as fi, open(temp_output, 'wb') as fo:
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
                    fo.write(cl); fo.write(vl); continue
                val = vl.rstrip(b'\r\n')
                if code == 0:
                    flush(fo)
                    buf = [cl, vl]
                    skip = False
                    if val == b'SECTION':
                        pend = True
                    elif val == b'ENDSEC':
                        sec = None
                    continue
                if pend and code == 2:
                    sec = val.decode('latin-1')
                    pend = False
                    buf.append(cl); buf.append(vl)
                    continue
                buf.append(cl); buf.append(vl)
                if sec == 'ENTITIES' and code == 8 and val in drops:
                    skip = True
            flush(fo)
        report = validate_dxf(
            temp_output,
            baseline_fixes=baseline_fixes,
            oda_check='--no-oda-check' not in sys.argv,
        )
        if not report_ok(report):
            print('[X] 产物校验失败：')
            for item in report.errors:
                print('    ' + item)
            raise RuntimeError('drop_layer output validation failed')
except RuntimeError as exc:
    print(f'[X] 未写最终文件：{exc}')
    sys.exit(1)

print(f'输入 {src}')
print(f'输出 {dst}  (跳过实体 {n_skip} 个, 保留实体 {n_keep} 个)')
