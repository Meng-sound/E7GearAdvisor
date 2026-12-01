"""Platform capabilities for Windows Graphics Capture options.

Windows 10 has no ``GraphicsCaptureSession.IsBorderRequired`` setter, so asking
windows-capture to hide the yellow capture border fails with "Toggling the
capture border is not supported by the Graphics Capture API on this platform".
The setter exists on Windows 11 and Windows Server 2022 (build 20348), so the
border is only hidden when the running OS can actually do it.
"""
from __future__ import annotations

import sys

MIN_BORDER_BUILD = 20348


def border_toggle_supported(build=None):
    """Whether ``IsBorderRequired`` can be toggled on this Windows build."""
    if sys.platform != 'win32':
        return False
    if build is None:
        try:
            build = sys.getwindowsversion().build
        except AttributeError:
            return False
    try:
        return int(build) >= MIN_BORDER_BUILD
    except (TypeError, ValueError):
        return False


def border_flag():
    """``draw_border`` argument: hide the border only where the OS allows it."""
    return False if border_toggle_supported() else None


def border_error(error):
    """True when a capture failure is the unsupported border toggle."""
    text = str(error).lower()
    return 'border' in text and ('not supported' in text or 'unsupported' in text)


def create_session(hwnd, **options):
    """Build a ``WindowsCapture`` session, retrying with the default border.

    Omitting ``draw_border`` keeps the platform default (border visible) and is
    accepted by every windows-capture release that has the option, so Windows 10
    never reaches the unsupported setter.
    """
    from windows_capture import WindowsCapture
    arguments = dict(cursor_capture=False, window_hwnd=hwnd, **options)
    if not border_toggle_supported():
        return WindowsCapture(**arguments)
    try:
        return WindowsCapture(draw_border=False, **arguments)
    except Exception as error:
        if not border_error(error):
            raise
        return WindowsCapture(**arguments)
