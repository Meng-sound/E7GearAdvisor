"""In-place updater: install shape, prompt policy, staging and the swap helper."""
import os
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import auto_update

ZIP_ASSET = {'name': 'E7GearAdvisor-Windows.zip', 'size': 10}
EXE_ASSET = {'name': 'E7GearAdvisor.exe', 'size': 10}
RELEASE = {'tag': 'v9.9.9', 'newer': True, 'page': 'https://example.invalid',
           'asset': ZIP_ASSET, 'assets': [ZIP_ASSET, EXE_ASSET],
           'notes': 'test'}


def make_zip(path, with_app=True):
    with zipfile.ZipFile(path, 'w') as bundle:
        if with_app:
            bundle.writestr('E7GearAdvisor/pc_app.py', 'print(1)\n')
            bundle.writestr('E7GearAdvisor/data/heroes.json', '{}\n')
        else:
            bundle.writestr('other/readme.txt', 'x')
    return path


class InstallShapeTests(unittest.TestCase):
    def test_single_when_payload_marker_exists(self):
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / auto_update.MARKER).write_text('abc')
            with patch('auto_update.install_dir', return_value=Path(folder)):
                self.assertEqual(auto_update.install_mode(), 'single')

    def test_portable_when_runtime_sits_next_to_the_scripts(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / 'runtime').mkdir()
            (root / 'runtime' / 'pythonw.exe').write_bytes(b'')
            (root / 'pc_app.py').write_text('')
            with patch('auto_update.install_dir', return_value=root):
                self.assertEqual(auto_update.install_mode(), 'portable')

    def test_source_checkout_is_not_updated_automatically(self):
        with tempfile.TemporaryDirectory() as folder:
            with patch('auto_update.install_dir', return_value=Path(folder)):
                self.assertEqual(auto_update.install_mode(), 'source')
                self.assertFalse(auto_update.plan(RELEASE)['supported'])


class PlanTests(unittest.TestCase):
    def test_single_needs_the_launcher_path(self):
        with patch('auto_update.install_mode', return_value='single'), \
                patch('auto_update.launcher_exe', return_value=None):
            plan = auto_update.plan(RELEASE)
        self.assertFalse(plan['supported'])
        self.assertIn('手动下载', plan['reason'])

    def test_single_uses_the_outer_exe(self):
        with patch('auto_update.install_mode', return_value='single'), \
                patch('auto_update.launcher_exe', return_value=Path('C:/apps/游戏/E7GearAdvisor.exe')):
            plan = auto_update.plan(RELEASE)
        self.assertTrue(plan['supported'])
        self.assertEqual(plan['kind'], 'exe')

    def test_single_picks_the_exe_not_the_zip(self):
        with patch('auto_update.install_mode', return_value='single'), \
                patch('auto_update.launcher_exe', return_value=Path('C:/apps/E7GearAdvisor.exe')):
            plan = auto_update.plan(RELEASE)
        self.assertEqual(plan['asset']['name'], 'E7GearAdvisor.exe')

    def test_portable_picks_the_zip(self):
        with patch('auto_update.install_mode', return_value='portable'), \
                patch('auto_update.install_dir', return_value=Path('C:/game')):
            plan = auto_update.plan(RELEASE)
        self.assertEqual(plan['asset']['name'], 'E7GearAdvisor-Windows.zip')

    def test_single_without_an_exe_asset_is_refused(self):
        release = dict(RELEASE, assets=[ZIP_ASSET], asset=ZIP_ASSET)
        with patch('auto_update.install_mode', return_value='single'), \
                patch('auto_update.launcher_exe', return_value=Path('C:/apps/E7GearAdvisor.exe')):
            self.assertFalse(auto_update.plan(release)['supported'])

    def test_portable_replaces_the_folder(self):
        with patch('auto_update.install_mode', return_value='portable'), \
                patch('auto_update.install_dir', return_value=Path('C:/game')):
            plan = auto_update.plan(RELEASE)
        self.assertEqual((plan['kind'], plan['target']), ('zip', 'C:\\game'))

    def test_missing_asset_is_reported(self):
        with patch('auto_update.install_mode', return_value='portable'):
            self.assertFalse(auto_update.plan({'newer': True, 'asset': None})['supported'])


class PromptPolicyTests(unittest.TestCase):
    def test_new_version_prompts_once(self):
        self.assertTrue(auto_update.should_prompt(RELEASE, {}))
        self.assertFalse(auto_update.should_prompt(RELEASE, {'skipped_version': 'v9.9.9'}))
        self.assertTrue(auto_update.should_prompt(RELEASE, {'skipped_version': 'v9.9.8'}))

    def test_older_or_assetless_release_is_ignored(self):
        self.assertFalse(auto_update.should_prompt({**RELEASE, 'newer': False}, {}))
        self.assertFalse(auto_update.should_prompt({**RELEASE, 'asset': None}, {}))


class StagingTests(unittest.TestCase):
    def test_zip_is_unpacked_with_the_root_folder_stripped(self):
        with tempfile.TemporaryDirectory() as folder:
            payload = make_zip(Path(folder) / 'E7GearAdvisor-Windows.zip')
            with patch('auto_update.download_release', return_value=str(payload)):
                staged = auto_update.stage(RELEASE, Path(folder))
            self.assertEqual(staged['kind'], 'zip')
            self.assertTrue((staged['path'] / 'pc_app.py').is_file())
            self.assertTrue((staged['path'] / 'data' / 'heroes.json').is_file())

    def test_zip_without_the_app_is_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            payload = make_zip(Path(folder) / 'broken.zip', with_app=False)
            with patch('auto_update.download_release', return_value=str(payload)):
                with self.assertRaisesRegex(ValueError, 'pc_app.py'):
                    auto_update.stage(RELEASE, Path(folder))

    def test_exe_asset_is_passed_through(self):
        with tempfile.TemporaryDirectory() as folder:
            payload = Path(folder) / 'E7GearAdvisor.exe'
            payload.write_bytes(b'MZ')
            with patch('auto_update.download_release', return_value=str(payload)):
                staged = auto_update.stage(RELEASE, Path(folder))
            self.assertEqual((staged['kind'], staged['path']), ('exe', payload))


class ExeHelperTests(unittest.TestCase):
    def make(self, folder, run_id='run123'):
        script = Path(folder) / 'apply-update.py'
        with patch.dict(os.environ, {'LOCALAPPDATA': folder}):
            auto_update.write_exe_helper(script, r'C:\apps\E7GearAdvisor.exe',
                                         r'C:\temp\new.exe', 4321, run_id)
        return script.read_text('utf8')

    def test_waits_for_the_app_and_replaces_with_rollback(self):
        with tempfile.TemporaryDirectory() as folder:
            text = self.make(folder)
        self.assertIn("TARGET = 'C:\\\\apps\\\\E7GearAdvisor.exe'", text)
        self.assertIn("NEW = 'C:\\\\temp\\\\new.exe'", text)
        self.assertIn('PID = 4321', text)
        self.assertIn('helper started', text)
        self.assertIn('run123', text)
        self.assertIn('WaitForSingleObject', text)
        self.assertIn('shutil.move(TARGET, old)', text)
        self.assertIn('shutil.move(NEW, TARGET)', text)
        self.assertIn("log('exe replaced')", text)
        self.assertIn("log('rolled back to the old exe')", text)
        self.assertIn("log('restarted')", text)
        self.assertIn('subprocess.Popen([TARGET]', text)

    def test_restart_failure_falls_back_to_the_old_exe(self):
        with tempfile.TemporaryDirectory() as folder:
            text = self.make(folder)
        self.assertIn("log('restart failed: '", text)
        self.assertIn("log('started old exe')", text)


class FolderHelperTests(unittest.TestCase):
    def text(self, folder, restart=None):
        restart = restart or [r'C:\game\E7GearAdvisor\装备强化计算器.exe']
        with patch.dict(os.environ, {'LOCALAPPDATA': folder}):
            return auto_update._folder_helper_text(r'C:\game\E7GearAdvisor',
                                                   r'C:\temp\unpacked', restart, 7, 'run9')

    def test_copies_with_robocopy_and_protects_userdata(self):
        with tempfile.TemporaryDirectory() as folder:
            text = self.text(folder)
        self.assertIn('robocopy "%SOURCE%" "%TARGET%" /E', text)
        self.assertIn('/XD "%TARGET%\\userdata"', text)
        self.assertIn('start ""', text)
        self.assertIn('装备强化计算器', text)
        self.assertIn('helper started run9', text)
        self.assertIn('tasklist /FI "PID eq 7"', text)

    def test_percent_in_a_path_is_escaped_for_batch(self):
        with tempfile.TemporaryDirectory() as folder:
            text = self.text(folder)
        self.assertIn('set "TARGET=C:\\game\\E7GearAdvisor"', text)
        escaped = auto_update._folder_helper_text(r'C:\100%\game', r'C:\temp', ['C:\\a%b.exe'], 1, 'r')
        self.assertIn('C:\\100%%\\game', escaped)
        self.assertIn('C:\\a%%b.exe', escaped)

    def test_batch_file_is_written_in_the_console_codepage(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'apply-update.cmd'
            with patch.dict(os.environ, {'LOCALAPPDATA': folder}):
                auto_update.write_folder_helper(path, r'C:\game', r'C:\temp\unpacked',
                                                [r'C:\game\E7GearAdvisor.exe'], 1, 'r')
            text = path.read_text('mbcs')
        self.assertIn('@echo off', text)
        self.assertIn('robocopy', text)


class FakeProcess:
    def __init__(self, running=True):
        self.running = running
        self.killed = False
        self.returncode = None if running else 1

    def poll(self):
        return None if self.running else self.returncode

    def kill(self):
        self.killed = True
        self.running = False


class ConfigTests(unittest.TestCase):
    def app(self, folder):
        return type('App', (), {'user_dir': Path(folder)})()

    def test_roundtrip(self):
        with tempfile.TemporaryDirectory() as folder:
            app = self.app(folder)
            self.assertEqual(auto_update.read_config(app), {})
            auto_update.write_config(app, {'skipped_version': 'v1.2.3', 'startup_check': False})
            self.assertEqual(auto_update.read_config(app),
                             {'skipped_version': 'v1.2.3', 'startup_check': False})

    def test_invalid_or_non_object_config_is_empty(self):
        with tempfile.TemporaryDirectory() as folder:
            app = self.app(folder)
            (Path(folder) / 'software-update.json').write_text('not json', 'utf8')
            self.assertEqual(auto_update.read_config(app), {})
            (Path(folder) / 'software-update.json').write_text('[1,2]', 'utf8')
            self.assertEqual(auto_update.read_config(app), {})


class ApplyTests(unittest.TestCase):
    def helper(self, folder, run_id='0000000000'):
        def fake_popen(command, **kwargs):
            log = auto_update.helper_log()
            log.parent.mkdir(parents=True, exist_ok=True)
            log.write_text('2026-01-01 00:00:00  helper started ' + run_id + '\n', 'utf8')
            return FakeProcess()
        return fake_popen

    def test_exe_update_starts_a_python_helper_without_detached_process(self):
        with tempfile.TemporaryDirectory() as folder:
            staged = {'kind': 'exe', 'path': Path(folder) / 'new.exe'}
            staged['path'].write_bytes(b'MZ')
            with patch.dict(os.environ, {'LOCALAPPDATA': folder}), \
                    patch('auto_update.os.urandom', return_value=b'\x00' * 5), \
                    patch('auto_update.subprocess.Popen', side_effect=self.helper(folder)) as popen:
                script = auto_update.apply(staged, {'supported': True, 'kind': 'exe',
                                                    'target': r'C:\apps\E7GearAdvisor.exe'})
            self.assertEqual(script.suffix, '.py')
            self.assertTrue(script.is_file())
            arguments = popen.call_args.args[0]
            self.assertEqual(arguments[0], sys.executable)
            self.assertIn(str(script), arguments)
            flags = popen.call_args.kwargs['creationflags']
            self.assertEqual(flags, getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            self.assertFalse(flags & 0x00000008, 'DETACHED_PROCESS must not be used')

    def test_folder_update_uses_a_batch_helper_and_restart_command(self):
        with tempfile.TemporaryDirectory() as folder:
            staged = {'kind': 'zip', 'path': Path(folder) / 'unpacked'}
            staged['path'].mkdir()
            with patch.dict(os.environ, {'LOCALAPPDATA': folder}), \
                    patch('auto_update.os.urandom', return_value=b'\x00' * 5), \
                    patch('auto_update.restart_command', return_value=[r'C:\game\E7GearAdvisor.exe']), \
                    patch('auto_update.subprocess.Popen', side_effect=self.helper(folder)) as popen:
                script = auto_update.apply(staged, {'supported': True, 'kind': 'zip',
                                                    'target': r'C:\game\E7GearAdvisor'})
            self.assertEqual(script.suffix, '.cmd')
            self.assertEqual(popen.call_args.args[0], ['cmd', '/c', str(script)])
            text = script.read_text('mbcs')
            self.assertIn(r'C:\game\E7GearAdvisor.exe', text)

    def test_helper_that_exits_immediately_is_reported(self):
        with tempfile.TemporaryDirectory() as folder:
            staged = {'kind': 'exe', 'path': Path(folder) / 'new.exe'}
            staged['path'].write_bytes(b'MZ')
            dead = FakeProcess(running=False)
            with patch.dict(os.environ, {'LOCALAPPDATA': folder}), \
                    patch('auto_update.subprocess.Popen', return_value=dead):
                with self.assertRaisesRegex(RuntimeError, '更新助手未能启动'):
                    auto_update.apply(staged, {'supported': True, 'kind': 'exe',
                                               'target': r'C:\apps\E7GearAdvisor.exe'})
            self.assertFalse(dead.killed)

    def test_unsupported_plan_refuses(self):
        with self.assertRaisesRegex(RuntimeError, '不支持'):
            auto_update.apply({'kind': 'exe', 'path': Path('x')}, {'supported': False, 'reason': '不支持'})

    def test_mismatched_artifact_is_refused_before_anything_changes(self):
        with self.assertRaisesRegex(RuntimeError, '不匹配'):
            auto_update.apply({'kind': 'zip', 'path': Path('unpacked')},
                              {'supported': True, 'kind': 'exe', 'target': 'C:/app/E7GearAdvisor.exe'})


class StageSelectionTests(unittest.TestCase):
    def test_stage_downloads_the_asset_for_the_install_shape(self):
        seen = {}

        def fake_download(release, directory, progress):
            seen['asset'] = release['asset']['name']
            path = Path(directory) / 'E7GearAdvisor.exe'
            path.write_bytes(b'MZ')
            return str(path)

        with tempfile.TemporaryDirectory() as folder, \
                patch('auto_update.download_release', side_effect=fake_download):
            staged = auto_update.stage(RELEASE, Path(folder), asset=EXE_ASSET)
        self.assertEqual(seen['asset'], 'E7GearAdvisor.exe')
        self.assertEqual(staged['kind'], 'exe')


class HelperResilienceTests(unittest.TestCase):
    def test_helper_logs_and_always_tries_to_restart(self):
        with tempfile.TemporaryDirectory() as folder:
            with patch.dict(os.environ, {'LOCALAPPDATA': folder}):
                script = Path(folder) / 'apply.py'
                auto_update.write_exe_helper(script, r'C:\a\E7GearAdvisor.exe',
                                             r'C:\t\new.exe', 3, 'r')
            text = script.read_text('utf8')
        self.assertIn('update.log', text)
        self.assertIn("log('replace failed: '", text)
        self.assertIn("log('rolled back to the old exe')", text)
        self.assertIn("log('restarted')", text)
        # The restart attempt is outside the swap try/except, so a failed swap
        # still relaunches the old EXE.
        self.assertGreater(text.index("log('restarted')"), text.index("log('replace failed: '"))


if __name__ == '__main__':
    unittest.main()
