# -*- coding: utf-8 -*-
"""检测并按当前用户安装 ODA File Converter。

不写 Program Files、不弹 UAC：优先使用 skill 内置的 ODA Windows MSI，
缺包时下载官方 MSI；校验 Authenticode 签名后，用 `msiexec /a` 解包到
用户目录。解包后的 `ODAFileConverter.exe` 可直接供 clean_plan.py 做 DWG -> DXF。

用法：
  python scripts/setup_oda.py --check
  python scripts/setup_oda.py
  python scripts/setup_oda.py --force
"""
import argparse
import datetime
import glob
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path


OFFICIAL_URL = (
    'https://www.opendesign.com/guestfiles/get?'
    'filename=ODAFileConverter_QT6_vc16_amd64dll.msi'
)
INSTALL_HOME_ENV = 'DXF_SKILL_ODA_HOME'
SKILL_DIR_NAME = '自动化处理图纸skill'
LEGACY_SKILL_DIR_NAME = 'dxf-three-in-one-floorplan'
PROJECT_ROOT = Path(__file__).resolve().parent.parent
BUNDLED_ODA_DIR = PROJECT_ROOT / 'vendor' / 'oda'
BUNDLED_MANIFEST = 'installer.json'


def default_install_root():
    override = os.environ.get(INSTALL_HOME_ENV)
    if override:
        return Path(override).expanduser()
    base = os.environ.get('LOCALAPPDATA')
    if base:
        return Path(base) / SKILL_DIR_NAME / 'tools'
    return Path.home() / ('.' + SKILL_DIR_NAME) / 'tools'


def legacy_install_roots():
    """旧 skill 名时代的缓存目录，只用于继续找到已安装的 ODA。"""
    base = os.environ.get('LOCALAPPDATA')
    if base:
        yield Path(base) / LEGACY_SKILL_DIR_NAME / 'tools'
    yield Path.home() / ('.' + LEGACY_SKILL_DIR_NAME) / 'tools'


def _sha256_file(path):
    h = hashlib.sha256()
    total = 0
    with open(path, 'rb') as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
            total += len(chunk)
    return total, h.hexdigest()


def find_bundled_installer():
    """返回 (MSI 路径, 清单)；skill 未内置安装包时返回 None。"""
    manifest_path = BUNDLED_ODA_DIR / BUNDLED_MANIFEST
    if not manifest_path.is_file():
        return None
    try:
        meta = json.loads(manifest_path.read_text(encoding='utf-8'))
    except Exception as ex:
        raise RuntimeError('内置 ODA 安装包清单无法读取: %s' % ex)
    filename = meta.get('filename')
    if not filename or Path(filename).name != filename:
        raise RuntimeError('内置 ODA 安装包清单的 filename 无效')
    msi = BUNDLED_ODA_DIR / filename
    if not msi.is_file():
        raise RuntimeError('内置 ODA 安装包缺失: %s' % msi)
    expected_size = meta.get('size_bytes')
    expected_sha = str(meta.get('sha256', '')).lower()
    actual_size, actual_sha = _sha256_file(msi)
    if expected_size != actual_size or expected_sha != actual_sha:
        raise RuntimeError(
            '内置 ODA 安装包校验失败: size=%s/%s sha256=%s/%s'
            % (actual_size, expected_size, actual_sha, expected_sha))
    return msi, meta


def _found(path):
    p = Path(path)
    return str(p) if p.is_file() else None


def find_oda(install_root=None):
    """返回可用 ODAFileConverter.exe；找不到返回 None。"""
    env_path = os.environ.get('ODA_CONVERTER')
    if env_path and _found(env_path):
        return _found(env_path)

    roots = []
    if install_root:
        roots.append(Path(install_root).expanduser())
    else:
        roots.append(default_install_root())
        for legacy in legacy_install_roots():
            if legacy not in roots:
                roots.append(legacy)
        roots.append(Path(__file__).resolve().parent.parent / '.tools')
        roots.append(Path.cwd() / '.tools')
    for root in roots:
        if not root.is_dir():
            continue
        found = sorted(root.rglob('ODAFileConverter.exe'),
                       key=lambda p: p.stat().st_mtime, reverse=True)
        if found:
            return str(found[0])

    for base in (r'C:\Program Files\ODA', r'C:\Program Files (x86)\ODA'):
        found = sorted(glob.glob(os.path.join(
            base, 'ODAFileConverter*', 'ODAFileConverter.exe')), reverse=True)
        if found:
            return found[0]
    return shutil.which('ODAFileConverter')


def _powershell_exe():
    system_ps = Path(os.environ.get('SystemRoot', r'C:\Windows')) / (
        r'System32\WindowsPowerShell\v1.0\powershell.exe')
    if system_ps.is_file():
        return str(system_ps)
    return shutil.which('powershell') or shutil.which('pwsh')


def _signature_info(path):
    ps = _powershell_exe()
    if not ps:
        raise RuntimeError('找不到 PowerShell，无法验证 MSI 数字签名')
    escaped = str(path).replace("'", "''")
    script = (
        "$s=Get-AuthenticodeSignature -LiteralPath '%s';"
        "[pscustomobject]@{status=$s.Status.ToString();"
        "subject=if($s.SignerCertificate){$s.SignerCertificate.Subject}else{''}}"
        "|ConvertTo-Json -Compress" % escaped
    )
    env = os.environ.copy()
    env['PSModulePath'] = str(
        Path(os.environ.get('SystemRoot', r'C:\Windows')) /
        r'System32\WindowsPowerShell\v1.0\Modules')
    r = subprocess.run([ps, '-NoProfile', '-Command', script],
                       capture_output=True, text=True, timeout=60, env=env)
    if r.returncode != 0:
        raise RuntimeError('Authenticode 校验失败: %s' % r.stderr.strip()[:300])
    try:
        return json.loads(r.stdout.strip())
    except Exception as ex:
        raise RuntimeError('读取 Authenticode 结果失败: %s' % ex)


def _download(url, out):
    req = urllib.request.Request(url, headers={
        'User-Agent': 'Mozilla/5.0',
        'Referer': 'https://www.opendesign.com/guestfiles/oda_file_converter',
    })
    h = hashlib.sha256()
    total = 0
    with urllib.request.urlopen(req, timeout=300) as src, open(out, 'wb') as dst:
        while True:
            chunk = src.read(1024 * 1024)
            if not chunk:
                break
            dst.write(chunk)
            h.update(chunk)
            total += len(chunk)
            mb = total / 1024.0 / 1024.0
            if int(mb / 5) != int((total - len(chunk)) / 1024.0 / 1024.0 / 5):
                print('  下载 %.0f MB' % mb, flush=True)
    return total, h.hexdigest()


def install_oda(install_root=None, force=False):
    """使用内置包（缺包时下载）、验签并解包 ODA File Converter。"""
    if os.name != 'nt':
        raise RuntimeError('ODA File Converter 自动安装当前只支持 Windows')
    existing = find_oda(install_root)
    if existing and not force:
        return existing

    root = Path(install_root).expanduser() if install_root else default_install_root()
    root.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix='oda_install_', dir=str(root)))
    msi = work / 'ODAFileConverter.msi'
    stage = work / 'stage'
    stage.mkdir()
    try:
        bundled = find_bundled_installer()
        if bundled:
            bundled_msi, bundled_meta = bundled
            shutil.copy2(bundled_msi, msi)
            size, sha = _sha256_file(msi)
            source_type = 'bundled'
            bundled_rel = str(bundled_msi.relative_to(PROJECT_ROOT)).replace(os.sep, '/')
            print('使用 skill 内置 ODA %s 安装包: %s'
                  % (bundled_meta.get('version', ''), bundled_rel), flush=True)
        else:
            print('skill 未内置 ODA 安装包，从 ODA 官方站点下载 ...', flush=True)
            size, sha = _download(OFFICIAL_URL, msi)
            source_type = 'download'
            bundled_rel = None
        with open(msi, 'rb') as fh:
            if fh.read(8) != b'\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1':
                raise RuntimeError('ODA 安装文件不是 Windows MSI')
        sig = _signature_info(msi)
        subject = sig.get('subject', '')
        if sig.get('status') != 'Valid' or 'OPEN DESIGN ALLIANCE' not in subject.upper():
            raise RuntimeError('MSI 数字签名无效或签发者不符: %s / %s'
                               % (sig.get('status'), subject))
        print('验签通过: %s' % subject, flush=True)

        msi_exe = shutil.which('msiexec') or 'msiexec.exe'
        flags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
        r = subprocess.run(
            [msi_exe, '/a', str(msi), '/qn', 'TARGETDIR=%s' % stage],
            capture_output=True, timeout=600, creationflags=flags)
        if r.returncode != 0:
            raise RuntimeError('msiexec 解包失败，退出码 %s' % r.returncode)
        found = sorted(stage.rglob('ODAFileConverter.exe'))
        if not found:
            raise RuntimeError('解包完成但没找到 ODAFileConverter.exe')

        stamp = datetime.datetime.now().strftime('%Y%m%d_%H%M%S')
        final_dir = root / ('ODAFileConverter_' + stamp)
        shutil.move(str(stage), str(final_dir))
        exe = sorted(final_dir.rglob('ODAFileConverter.exe'))[0]
        meta = {
            'source_url': OFFICIAL_URL,
            'source_type': source_type,
            'bundled_installer': bundled_rel,
            'downloaded_at': datetime.datetime.now().isoformat(timespec='seconds'),
            'msi_bytes': size,
            'msi_sha256': sha,
            'authenticode_status': sig.get('status'),
            'authenticode_subject': subject,
            'executable': str(exe),
        }
        (final_dir / 'install.json').write_text(
            json.dumps(meta, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        print('已按当前用户解包: %s' % exe, flush=True)
        return str(exe)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def main():
    ap = argparse.ArgumentParser(description='检查/自动安装 ODA File Converter')
    ap.add_argument('--check', action='store_true', help='只检查，不安装')
    ap.add_argument('--force', action='store_true',
                    help='即使已找到也重新解包；优先用内置 MSI，缺包时下载')
    ap.add_argument('--install-dir',
                    help='用户级安装目录；也可用环境变量 %s' % INSTALL_HOME_ENV)
    a = ap.parse_args()
    path = find_oda(a.install_dir)
    if path and not a.force:
        print(path)
        return 0
    if a.check:
        print('[X] 未找到 ODAFileConverter')
        return 1
    try:
        path = install_oda(a.install_dir, force=a.force)
    except Exception as ex:
        print('[X] 自动安装失败: %s' % ex)
        return 1
    print(path)
    return 0


if __name__ == '__main__':
    sys.exit(main())
