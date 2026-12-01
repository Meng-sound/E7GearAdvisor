"""Windows 10 compatibility and bounded capture backends."""
import sys
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import capture_platform
import window_capture


class BorderCapabilityTests(unittest.TestCase):
    def test_border_toggle_needs_a_supported_build(self):
        for build, expected in [(19045, False), (20348, True), (22631, True), (26200, True)]:
            with self.subTest(build=build):
                self.assertEqual(capture_platform.border_toggle_supported(build), expected)

    def test_non_windows_never_hides_the_border(self):
        with patch.object(capture_platform.sys, 'platform', 'linux'):
            self.assertFalse(capture_platform.border_toggle_supported(26200))
            self.assertIsNone(capture_platform.border_flag())

    def test_border_error_is_recognised(self):
        self.assertTrue(capture_platform.border_error(
            'Capture session threw an exception: Graphics capture error: Toggling the capture border '
            'is not supported by the Graphics Capture API on this platform.'))
        self.assertFalse(capture_platform.border_error('game window closed'))

    def test_session_keeps_border_on_windows_10(self):
        calls = []
        def fake_capture(**options):
            calls.append(options)
            return SimpleNamespace(options=options)
        module = SimpleNamespace(WindowsCapture=fake_capture)
        with patch.dict(sys.modules, {'windows_capture': module}), \
                patch('capture_platform.border_toggle_supported', return_value=False):
            capture_platform.create_session(77, minimum_update_interval=80)
        self.assertNotIn('draw_border', calls[0])
        self.assertEqual(calls[0]['window_hwnd'], 77)
        self.assertEqual(calls[0]['minimum_update_interval'], 80)

    def test_border_toggle_failure_retries_without_hiding_it(self):
        calls = []
        def fake_capture(**options):
            calls.append(options)
            if options.get('draw_border') is False:
                raise RuntimeError('Toggling the capture border is not supported by the Graphics Capture API on this platform.')
            return 'session'
        module = SimpleNamespace(WindowsCapture=fake_capture)
        with patch.dict(sys.modules, {'windows_capture': module}), \
                patch('capture_platform.border_toggle_supported', return_value=True):
            self.assertEqual(capture_platform.create_session(5), 'session')
        self.assertFalse(calls[0]['draw_border'])
        self.assertNotIn('draw_border', calls[1])


class BoundedCaptureTests(unittest.TestCase):
    def test_bounded_call_returns_the_value(self):
        self.assertEqual(window_capture.bounded_call(lambda: 7, .5, 'late'), 7)

    def test_hung_backend_is_abandoned_quickly(self):
        started = time.monotonic()
        with self.assertRaisesRegex(RuntimeError, '无响应'):
            window_capture.bounded_call(lambda: time.sleep(5), .15, 'PrintWindow 无响应')
        self.assertLess(time.monotonic() - started, 2)

    def test_capture_client_stays_within_its_budget(self):
        picture = object()
        with patch('graphics_capture.capture', side_effect=RuntimeError('graphics failed')), \
                patch('window_capture.client_image', side_effect=RuntimeError('printwindow failed')), \
                patch('window_capture.visible_client_image', return_value=picture):
            self.assertIs(window_capture.capture_client(1, 2, 'Epic Seven', budget=4.5), picture)

    def test_exhausted_budget_raises_instead_of_hanging(self):
        with patch('graphics_capture.capture', side_effect=RuntimeError('graphics failed')), \
                patch('window_capture.client_image', side_effect=RuntimeError('printwindow failed')):
            with self.assertRaisesRegex(RuntimeError, '超时'):
                window_capture.capture_client(1, 2, 'Epic Seven', budget=.05)


if __name__ == '__main__':
    unittest.main()
