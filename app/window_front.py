"""Inspect and, when explicitly asked, change a window's topmost style.

KADOMA used to open maximised *and* on top so a page being read was not buried
the moment another window was clicked. `WS_EX_TOPMOST`, though, is
unconditional: Windows keeps such a window above *every* ordinary window, so a
person could not bring a browser, a spreadsheet or a mail draft to the front and
maximise it without minimising KADOMA first. Since 0.29.4 the desktop shell
starts with `on_top=False`; it fills the screen but follows the ordinary
Z-order.

These helpers remain because topmost is still worth *measuring*, and because an
explicit top-mode hand-off needs a way to step aside: `FrontGuard.release()`
drops the style before an external window is opened and restores it when KADOMA
is active again. `scripts/check_window_front.py` exercises that against a real
WebView2 window. The desktop shell no longer starts a guard — nothing is topmost
to step aside from.

Windows-only and pure ctypes: `SetWindowPos` is handled by the window manager,
so it is safe to call from the server thread rather than having to marshal a
call onto the WebView2 UI thread. On macOS and Linux every function is a no-op.
"""
from __future__ import annotations

import ctypes
import os
import sys
import threading
import time
from ctypes import wintypes

IS_WINDOWS = sys.platform == 'win32'

HWND_TOPMOST = -1
HWND_NOTOPMOST = -2
GWL_EXSTYLE = -20
WS_EX_TOPMOST = 0x00000008
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOACTIVATE = 0x0010
SWP_FLAGS = SWP_NOSIZE | SWP_NOMOVE | SWP_NOACTIVATE

# `ctypes.WINFUNCTYPE` exists only on Windows. Building it unconditionally made
# this module raise AttributeError on import everywhere else, and desktop.py
# imports it on every launch, so the macOS build could not start at all.
_WNDENUMPROC = (ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
                if IS_WINDOWS else None)


def _user32():
    dll = ctypes.windll.user32
    dll.GetForegroundWindow.argtypes = []
    dll.GetForegroundWindow.restype = wintypes.HWND
    dll.IsWindow.argtypes = [wintypes.HWND]
    dll.IsWindow.restype = wintypes.BOOL
    dll.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    dll.GetWindowTextLengthW.restype = ctypes.c_int
    dll.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    dll.GetWindowTextW.restype = ctypes.c_int
    dll.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    dll.GetWindowThreadProcessId.restype = wintypes.DWORD
    dll.EnumWindows.argtypes = [_WNDENUMPROC, wintypes.LPARAM]
    dll.EnumWindows.restype = wintypes.BOOL
    dll.IsWindowVisible.argtypes = [wintypes.HWND]
    dll.IsWindowVisible.restype = wintypes.BOOL
    dll.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
    dll.GetWindowLongW.restype = wintypes.LONG
    dll.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND,
                                 ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                 wintypes.UINT]
    dll.SetWindowPos.restype = wintypes.BOOL
    return dll


def is_topmost(hwnd: int | None) -> bool:
    """Read the real window style, so a check can prove what happened."""
    if not IS_WINDOWS or not hwnd:
        return False
    try:
        return bool(_user32().GetWindowLongW(hwnd, GWL_EXSTYLE) & WS_EX_TOPMOST)
    except Exception:  # noqa: BLE001 - a window that vanished is not on top
        return False


def set_topmost(hwnd: int | None, flag: bool) -> bool:
    """Add or remove WS_EX_TOPMOST without moving, resizing or activating."""
    if not IS_WINDOWS or not hwnd:
        return False
    try:
        after = wintypes.HWND(HWND_TOPMOST if flag else HWND_NOTOPMOST)
        return bool(_user32().SetWindowPos(hwnd, after, 0, 0, 0, 0, SWP_FLAGS))
    except Exception:  # noqa: BLE001 - a window that vanished cannot be styled
        return False


def foreground_window() -> int | None:
    if not IS_WINDOWS:
        return None
    try:
        return _user32().GetForegroundWindow() or None
    except Exception:  # noqa: BLE001
        return None


def app_windows() -> list[tuple[int, str]]:
    """Visible titled top-level windows belonging to this process.

    The handle is discovered rather than taken from pywebview internals: those
    differ per backend, while the process id and the window title are the same
    everywhere. `check_exe.py` uses the same approach from outside the process.
    """
    if not IS_WINDOWS:
        return []
    user32 = _user32()
    found: list[tuple[int, str]] = []
    pid = os.getpid()

    def collect(hwnd, _lparam):
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        owner = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value == pid:
            buffer = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buffer, length + 1)
            found.append((hwnd, buffer.value))
        return True

    try:
        user32.EnumWindows(_WNDENUMPROC(collect), 0)
    except Exception:  # noqa: BLE001
        return []
    return found


class FrontGuard:
    """Step aside for an external window; take the front back on return.

    `release()` is called just before the shell asks for a compose window, a
    driver dialog, Explorer or Windows Settings. The watcher then waits for the
    person to use that window and come back to KADOMA before restoring the
    topmost style. Two edge cases matter:

    * an external window that never appears or never takes focus — after
      `no_show_timeout` seconds the style is restored anyway, so a failed mail
      hand-off cannot leave the application permanently demoted;
    * an external window the person keeps open for ten minutes — no timeout
      applies once another window has actually been seen in front.
    """

    def __init__(self, interval: float = 0.2, no_show_timeout: float = 8.0):
        self.interval = interval
        self.no_show_timeout = no_show_timeout
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._hwnd: int | None = None
        self._released = False
        self._saw_other = False
        self._applied = False
        self._released_at = 0.0

    def resolve(self) -> int | None:
        """Find our window once, then remember it."""
        if self._hwnd and IS_WINDOWS and _user32().IsWindow(self._hwnd):
            return self._hwnd
        windows = app_windows()
        # Prefer the titled application window. A windowed build owns no other
        # top-level windows, but a source run may share the process with a
        # helper, and styling the wrong one would be worse than doing nothing.
        match = next((hwnd for hwnd, title in windows if 'kadoma' in title.lower()), None)
        self._hwnd = match if match is not None else (windows[0][0] if len(windows) == 1 else None)
        return self._hwnd

    def release(self) -> bool:
        """Drop the topmost style now. Safe from any thread, before any window."""
        if not IS_WINDOWS:
            return False
        with self._lock:
            self._released = True
            self._saw_other = False
            self._applied = False
            self._released_at = time.monotonic()
        hwnd = self.resolve()
        applied = bool(hwnd and set_topmost(hwnd, False))
        if applied:
            with self._lock:
                self._applied = True
        # If the window is not up yet, the watcher applies this as soon as it
        # appears: a very early request must not be silently dropped.
        return applied

    def restore(self) -> bool:
        with self._lock:
            self._released = False
            self._saw_other = False
            self._applied = False
        return set_topmost(self.resolve(), True)

    @property
    def released(self) -> bool:
        with self._lock:
            return self._released

    def start(self) -> bool:
        if not IS_WINDOWS or (self._thread and self._thread.is_alive()):
            return False
        self._stop.clear()
        self._thread = threading.Thread(target=self._watch, name='kadoma-window-front', daemon=True)
        self._thread.start()
        return True

    def stop(self) -> None:
        self._stop.set()

    def _watch(self) -> None:
        while not self._stop.wait(self.interval):
            hwnd = self.resolve()
            if not hwnd:
                continue
            with self._lock:
                released = self._released
                applied = self._applied
            if not released:
                continue
            if not applied:
                # A release asked for before the window existed, or one whose
                # SetWindowPos failed. Try again now that we have a handle.
                if set_topmost(hwnd, False):
                    with self._lock:
                        self._applied = True
                continue
            other_in_front = foreground_window() != hwnd
            if other_in_front:
                with self._lock:
                    self._saw_other = True
                continue
            with self._lock:
                came_back = self._saw_other
                waited = time.monotonic() - self._released_at
            # Coming back from the external window is the normal path. The
            # timeout only covers the case where nothing ever took the front.
            if came_back or waited >= self.no_show_timeout:
                self.restore()
