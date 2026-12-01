"""In-place update: download, verify, replace the install, restart.

Two install shapes must be handled:

* single file - the launcher extracted the payload to %LOCALAPPDATA% and exits,
  so the running app only has to replace the outer EXE; nothing is locked.
* portable folder - the app runs from that folder and its runtime DLLs are
  locked, so a detached helper waits for the process to exit and then copies
  the new files over the old ones (user data is never touched).

Nothing here runs on import; the UI calls it explicitly.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path

from app_version import VERSION
from software_update import download_release

MARKER = '.payload-sha256'
LAUNCHER_ENV = 'E7_ADVISOR_LAUNCHER_EXE'
PAYLOAD_ROOT = 'E7GearAdvisor'


def install_dir():
    return Path(__file__).resolve().parent


def install_mode():
    """'single' (packed EXE), 'portable' (folder) or 'source' (dev checkout)."""
    root = install_dir()
    if (root / MARKER).is_file():
        return 'single'
    if (root / 'runtime' / 'pythonw.exe').is_file() and (root / 'pc_app.py').is_file():
        return 'portable'
    return 'source'


def launcher_exe():
    """Outer EXE of the packed build, when the launcher told us where it is."""
    value = os.environ.get(LAUNCHER_ENV)
    if value and Path(value).is_file():
        return Path(value)
    return None


def restart_command():
    """How to start the freshly updated app from its install directory."""
    root = install_dir()
    for name in ('装备强化计算器.exe', 'E7GearAdvisor.exe'):
        candidate = root / name
        if candidate.is_file():
            return [str(candidate)]
    python = root / 'runtime' / 'pythonw.exe'
    if python.is_file():
        return [str(python), str(root / 'pc_app.py')]
    return [sys.executable, str(root / 'pc_app.py')]


def should_prompt(release, config):
    """One dialog per new version; '稍后' remembers the tag it was declined on."""
    if not release or not release.get('newer') or not release.get('asset'):
        return False
    return str(config.get('skipped_version') or '') != str(release.get('tag') or '')


def remember(config, **values):
    config = dict(config)
    config.update(values)
    return config


def choose_asset(release, mode):
    """Pick the artifact that matches how this copy is installed.

    A packed EXE must be replaced by the new EXE; the portable folder by the
    Windows ZIP. Using the ZIP on a packed install asked robocopy to overwrite
    an .exe path, which failed after the app had already exited.
    """
    assets = list((release or {}).get('assets') or [])
    installed = (release or {}).get('asset')
    if installed and all(a.get('name') != installed.get('name') for a in assets):
        assets.insert(0, installed)
    wanted = ('E7GearAdvisor.exe',) if mode == 'single' else ('E7GearAdvisor-Windows.zip',)
    for name in wanted:
        hit = next((a for a in assets if str(a.get('name')) == name), None)
        if hit:
            return hit
    return None


def plan(release):
    """What applying this release would do, without touching anything."""
    mode = install_mode()
    if mode == 'source':
        return {'mode': mode, 'supported': False,
                'reason': '当前是从源码目录运行，自动覆盖需要正式安装包。'}
    asset = choose_asset(release, mode)
    if asset is None:
        return {'mode': mode, 'supported': False,
                'reason': '该 Release 没有适用于当前安装方式的文件（单文件版需要 EXE，文件夹版需要 Windows ZIP）。'}
    kind = 'exe' if str(asset.get('name')).lower().endswith('.exe') else 'zip'
    if mode == 'single':
        target = launcher_exe()
        if target is None:
            return {'mode': mode, 'supported': False,
                    'reason': '检测不到启动器位置（旧版安装包）。请手动下载新版 EXE 覆盖一次，之后可自动更新。'}
        return {'mode': mode, 'supported': True, 'kind': kind, 'asset': asset, 'target': str(target)}
    return {'mode': mode, 'supported': True, 'kind': kind, 'asset': asset, 'target': str(install_dir())}


def stage(release, directory, progress=lambda done, total: None, asset=None):
    """Download + verify the right artifact, then unpack it when it is a ZIP."""
    chosen = asset or plan(release).get('asset') or (release or {}).get('asset')
    if chosen is None:
        raise RuntimeError('该 Release 没有适用于当前安装方式的文件')
    path = Path(download_release(dict(release, asset=chosen), directory, progress))
    if path.suffix.lower() != '.zip':
        return {'kind': 'exe', 'path': path}
    scratch = Path(directory) / (path.stem + '-unpacked')
    if scratch.exists():
        shutil.rmtree(scratch, ignore_errors=True)
    with zipfile.ZipFile(path) as archive:
        root = PAYLOAD_ROOT + '/'
        names = archive.namelist()
        if not any(name.startswith(root) for name in names):
            root = ''
        if root + 'app/pc_app.py' in names:
            root += 'app/'
            names = [name for name in names if name.startswith(root)]
        for name in names:
            relative = name[len(root):] if root and name.startswith(root) else name
            if not relative or relative.endswith('/'):
                continue
            destination = (scratch / relative).resolve()
            if scratch.resolve() not in destination.parents:
                raise ValueError('更新包包含无效路径')
            destination.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(name) as source, destination.open('wb') as output:
                shutil.copyfileobj(source, output)
    if not (scratch / 'pc_app.py').is_file():
        raise ValueError('更新包内容不完整（缺少 pc_app.py）')
    return {'kind': 'zip', 'path': scratch}


def helper_log():
    """Where the detached swap helper records what it did."""
    return Path(os.environ.get('LOCALAPPDATA') or tempfile.gettempdir()) / 'E7GearAdvisor' / 'update.log'


def _bat_value(value):
    """Quote-sensitive value for a batch ``set`` line."""
    return str(value).replace('%', '%%')


def _exe_helper_source(target, new, log, process_id, run_id):
    """A standalone Python helper for the single-file install.

    PowerShell with DETACHED_PROCESS exits before running the script on some
    machines, and Start-Process can hang. The bundled Python runtime is already
    present and survives the parent (CREATE_NO_WINDOW, no job object), so the
    EXE swap is done in Python: wait for the app PID, replace, restart, roll back.
    """
    return f'''import ctypes, os, shutil, subprocess, time

TARGET = {str(target)!r}
NEW = {str(new)!r}
LOG = {str(log)!r}
PID = {int(process_id)}
RUN = {str(run_id)!r}


def log(text):
    try:
        with open(LOG, 'a', encoding='utf-8') as stream:
            stream.write(time.strftime('%Y-%m-%d %H:%M:%S') + '  ' + text + '\\n')
    except OSError:
        pass


def wait_for(pid):
    kernel = ctypes.windll.kernel32
    kernel.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
    kernel.OpenProcess.restype = ctypes.c_void_p
    kernel.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    handle = kernel.OpenProcess(0x00100000, False, pid)
    if not handle:
        return
    try:
        kernel.WaitForSingleObject(handle, 120000)
    finally:
        kernel.CloseHandle(handle)


try:
    os.makedirs(os.path.dirname(LOG), exist_ok=True)
except OSError:
    pass
log('==== update helper started ' + RUN + ' ====')
wait_for(PID)
time.sleep(0.4)
log('app exited')

old = TARGET + '.old'
try:
    if os.path.exists(old):
        os.remove(old)
    shutil.move(TARGET, old)
    try:
        shutil.move(NEW, TARGET)
    except Exception:
        shutil.move(old, TARGET)
        raise
    log('exe replaced')
except Exception as error:
    log('replace failed: ' + repr(error))
    try:
        if os.path.exists(old) and not os.path.exists(TARGET):
            shutil.move(old, TARGET)
            log('rolled back to the old exe')
    except Exception as rollback:
        log('rollback failed: ' + repr(rollback))

try:
    subprocess.Popen([TARGET], cwd=os.path.dirname(TARGET) or None, close_fds=True,
                     creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    log('restarted')
except Exception as error:
    log('restart failed: ' + repr(error))
    try:
        if os.path.exists(old):
            subprocess.Popen([old], cwd=os.path.dirname(old) or None, close_fds=True,
                             creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            log('started old exe')
    except Exception as fallback:
        log('old start failed: ' + repr(fallback))

time.sleep(2)
for path in (old, NEW):
    try:
        os.remove(path)
    except OSError:
        pass
try:
    os.remove(__file__)
except OSError:
    pass
'''


def write_exe_helper(script, target, new, process_id, run_id=''):
    script.write_text(_exe_helper_source(target, new, helper_log(), process_id, run_id), 'utf8')


def _folder_helper_text(target, source, restart, process_id, run_id):
    """Batch helper for a portable folder: wait, robocopy, start.

    cmd.exe has no execution-policy or detached-process problems, and
    robocopy already runs outside the process whose runtime files it replaces.
    """
    log = helper_log()
    start = 'start "" ' + subprocess.list2cmdline([str(item) for item in restart])
    start = start.replace('%', '%%')
    return '\r\n'.join([
        '@echo off',
        'setlocal EnableExtensions',
        'set "LOG=' + _bat_value(log) + '"',
        'set "TARGET=' + _bat_value(target) + '"',
        'set "SOURCE=' + _bat_value(source) + '"',
        'echo %DATE% %TIME%  helper started ' + run_id + '>>"%LOG%"',
        'set /a tries=0',
        ':wait',
        'tasklist /FI "PID eq ' + str(int(process_id)) + '" /NH 2>nul | find /I "' + str(int(process_id)) + '" >nul',
        'if errorlevel 1 goto swap',
        'set /a tries+=1',
        'if %tries% GEQ 300 goto swap',
        'ping -n 2 127.0.0.1 >nul',
        'goto wait',
        ':swap',
        'robocopy "%SOURCE%" "%TARGET%" /E /IS /XD "%TARGET%\\userdata" /R:1 /W:1 /NFL /NDL /NJH /NJS >>"%LOG%" 2>&1',
        'echo robocopy exit %ERRORLEVEL%>>"%LOG%"',
        start + '>>"%LOG%" 2>&1',
        'echo restarted>>"%LOG%"',
        'rmdir /S /Q "%SOURCE%" 2>nul',
        'del /F /Q "%~f0" 2>nul',
        '',
    ])


def write_folder_helper(script, target, source, restart, process_id, run_id=''):
    text = _folder_helper_text(target, source, restart, process_id, run_id)
    try:
        script.write_text(text, encoding='mbcs', newline='')
    except UnicodeEncodeError:
        script.write_text('@chcp 65001>nul\r\n' + text, encoding='utf8', newline='')


def write_helper(script, payload, process_id, restart, extra_cleanup=(), run_id=''):
    """Write the helper for the install shape; ``extra_cleanup`` is unused."""
    if payload['kind'] == 'exe':
        write_exe_helper(script, payload['target'], payload['new'], process_id, run_id)
    else:
        write_folder_helper(script, payload['target'], payload['source'], restart, process_id, run_id)


def apply(staged, plan_entry, process_id=None):
    """Start the swap helper and wait until it proves it is running.

    The app must only exit after the helper logged its start marker; otherwise a
    broken helper would close the window and leave the old version in place.
    """
    if not plan_entry.get('supported'):
        raise RuntimeError(plan_entry.get('reason') or '当前安装方式不支持自动更新')
    if staged.get('kind') != plan_entry.get('kind'):
        raise RuntimeError('下载到的文件与安装方式不匹配，已取消更新（未改动任何文件）')
    process_id = os.getpid() if process_id is None else process_id
    run_id = os.urandom(5).hex()
    directory = Path(tempfile.mkdtemp(prefix='e7-update-'))
    log = helper_log()
    try:
        log.parent.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    if staged['kind'] == 'exe':
        script = directory / 'apply-update.py'
        payload = {'kind': 'exe', 'target': plan_entry['target'], 'new': str(staged['path'])}
        restart = []
        command = [sys.executable, '-B', str(script)]
    else:
        script = directory / 'apply-update.cmd'
        payload = {'kind': 'zip', 'target': plan_entry['target'], 'source': str(staged['path'])}
        restart = restart_command()
        command = ['cmd', '/c', str(script)]
    write_helper(script, payload, process_id, restart, run_id=run_id)
    flags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
    process = subprocess.Popen(command, cwd=str(directory), creationflags=flags, close_fds=True)
    marker = 'helper started ' + run_id
    deadline = time.monotonic() + 6
    while time.monotonic() < deadline:
        if process.poll() is not None:
            break
        try:
            if marker in log.read_text('utf8', errors='replace'):
                return script
        except OSError:
            pass
        time.sleep(.1)
    if process.poll() is None:
        process.kill()
    raise RuntimeError('更新助手未能启动，已取消更新（未改动任何文件）。请查看 ' + str(log))


def read_config(app):
    try:
        value = json.loads((app.user_dir / 'software-update.json').read_text('utf8'))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def write_config(app, config):
    (app.user_dir / 'software-update.json').write_text(
        json.dumps(config, ensure_ascii=False, indent=2), 'utf8')
