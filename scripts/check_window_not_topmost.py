"""Prove a KADOMA window does not hold other applications underneath it.

The user's complaint: once a PDF is open and KADOMA fills the screen, another
application cannot be maximised over it — the person has to minimise KADOMA
first. The cause was `on_top=True` (WS_EX_TOPMOST), which is unconditional.

This check launches the *built* executable, reads the real window style from the
shell, then opens a window belonging to another process, maximises it and asks
it for the foreground. It asserts the external window really is in front while
KADOMA is still maximised and not minimised. That is the reported situation and
its fix, without needing a human at the keyboard.

    python scripts/check_window_not_topmost.py release/KADOMA-PDF-0.29.4-Windows-x64-standalone.exe

Results are written to qa/window-not-topmost-results.json. The native probe
window is opened briefly and closed again; no document is touched.
"""
from __future__ import annotations

import argparse
import ctypes
import json
import subprocess
import sys
import time
import traceback
from ctypes import wintypes
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import check_exe  # noqa: E402 - sibling script; reused launch/teardown helpers

QA = ROOT / 'qa'
EXTERNAL_TITLE = 'KADOMA Z-order probe'
CHILD = ("import ctypes; "
         "ctypes.windll.user32.MessageBoxW(None, 'External window probe', "
         f"'{EXTERNAL_TITLE}', 0x10040)")
GWL_EXSTYLE = -20
WS_EX_TOPMOST = 0x00000008
HWND_TOP = 0
SW_MINIMIZE, SW_RESTORE, SW_MAXIMIZE = 6, 9, 3
SWP_NOMOVE, SWP_NOSIZE, SWP_SHOWWINDOW = 0x0002, 0x0001, 0x0040
_WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)


def user32():
    dll = ctypes.windll.user32
    dll.IsWindowVisible.argtypes = [wintypes.HWND]
    dll.IsWindowVisible.restype = wintypes.BOOL
    dll.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    dll.GetWindowTextLengthW.restype = ctypes.c_int
    dll.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    dll.GetWindowTextW.restype = ctypes.c_int
    dll.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
    dll.GetWindowLongW.restype = wintypes.LONG
    dll.IsZoomed.argtypes = [wintypes.HWND]
    dll.IsZoomed.restype = wintypes.BOOL
    dll.IsIconic.argtypes = [wintypes.HWND]
    dll.IsIconic.restype = wintypes.BOOL
    dll.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    dll.GetWindowThreadProcessId.restype = wintypes.DWORD
    dll.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
    dll.AttachThreadInput.restype = wintypes.BOOL
    dll.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int,
                                 ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.UINT]
    dll.SetWindowPos.restype = wintypes.BOOL
    return dll


def windows_in_z_order() -> list[tuple[int, str]]:
    """Visible titled top-level windows, front first."""
    dll = user32()
    found: list[tuple[int, str]] = []

    def collect(hwnd, _lparam):
        if dll.IsWindowVisible(hwnd):
            length = dll.GetWindowTextLengthW(hwnd)
            if length > 0:
                buffer = ctypes.create_unicode_buffer(length + 1)
                dll.GetWindowTextW(hwnd, buffer, length + 1)
                found.append((hwnd, buffer.value))
        return True

    dll.EnumWindows(_WNDENUMPROC(collect), 0)
    return found


def find_app_window(title: str, timeout: float = 90.0) -> int | None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        for hwnd, text in windows_in_z_order():
            if text.strip().lower() == title.strip().lower():
                return hwnd
        time.sleep(0.2)
    return None


def rank(hwnd: int) -> int:
    for index, (candidate, _title) in enumerate(windows_in_z_order()):
        if candidate == hwnd:
            return index
    return 10 ** 6


def spawn_external(timeout: float = 10.0):
    """Maximise a foreign-process window and hand it the foreground."""
    dll = user32()
    kernel32 = ctypes.windll.kernel32
    kernel32.GetCurrentThreadId.argtypes = []
    kernel32.GetCurrentThreadId.restype = wintypes.DWORD
    process = subprocess.Popen([sys.executable, '-c', CHILD])
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        for hwnd, text in windows_in_z_order():
            if text != EXTERNAL_TITLE:
                continue
            dll.ShowWindow(hwnd, SW_RESTORE)
            dll.ShowWindow(hwnd, SW_MAXIMIZE)
            # A background process may not simply steal the foreground. Attach
            # to the thread that owns it, hand focus over, then detach — the
            # same route a real dialog takes when an application asks for it.
            foreground = dll.GetForegroundWindow()
            foreground_thread = dll.GetWindowThreadProcessId(foreground, None)
            our_thread = kernel32.GetCurrentThreadId()
            attached = bool(dll.AttachThreadInput(our_thread, foreground_thread, True))
            try:
                dll.SetForegroundWindow(hwnd)
                dll.BringWindowToTop(hwnd)
            finally:
                if attached:
                    dll.AttachThreadInput(our_thread, foreground_thread, False)
            dll.SetWindowPos(wintypes.HWND(hwnd), wintypes.HWND(HWND_TOP), 0, 0, 0, 0,
                             SWP_NOMOVE | SWP_NOSIZE | SWP_SHOWWINDOW)
            time.sleep(0.3)
            return process, hwnd
        time.sleep(0.1)
    process.terminate()
    return process, None


def dismiss(process) -> None:
    try:
        process.terminate()
        process.wait(timeout=5)
    except Exception:  # noqa: BLE001
        try:
            process.kill()
        except Exception:  # noqa: BLE001
            pass


def probe(executable: Path) -> dict:
    checks: list[str] = []
    problems: list[str] = []
    details: dict = {}
    app_process = None
    external = None

    def check(name, condition):
        (checks if condition else problems).append(name)

    def release():
        if external is not None:
            dismiss(external)
        if app_process is not None:
            check_exe.stop_process(app_process)

    try:
        leftover = check_exe.kadoma_processes()
        if leftover:
            raise RuntimeError('KADOMA already running (pid '
                               + ', '.join(str(pid) for pid, _ in leftover)
                               + '). Close it, or run check_open_with.py --cleanup.')
        app_process = subprocess.Popen([str(executable)], cwd=str(executable.parent))
        hwnd = find_app_window(check_exe.APP_WINDOW_TITLE)
        check('the built executable opened a titled KADOMA window', hwnd is not None)
        if hwnd is None:
            return {'checks': checks, 'problems': problems, 'details': details}

        dll = user32()
        details['hwnd'] = hwnd
        # The WebView2 backend ignores maximized=True at creation, so the shell
        # asks again from the loaded event. Give that a moment before judging.
        deadline = time.monotonic() + 12
        while not dll.IsZoomed(hwnd) and time.monotonic() < deadline:
            time.sleep(0.2)
        details['topmostStyleBefore'] = bool(
            dll.GetWindowLongW(hwnd, GWL_EXSTYLE) & WS_EX_TOPMOST)
        details['maximized'] = bool(dll.IsZoomed(hwnd))
        check('KADOMA is NOT WS_EX_TOPMOST', not details['topmostStyleBefore'])
        check('KADOMA itself is maximised', details['maximized'])

        external, other = spawn_external()
        try:
            check('a window in another process opened', other is not None)
            if other is not None:
                details['zOrder'] = {'kadoma': rank(hwnd), 'external': rank(other)}
                details['externalMaximized'] = bool(dll.IsZoomed(other))
                details['kadomaMinimized'] = bool(dll.IsIconic(hwnd))
                check('the external window is maximised', details['externalMaximized'])
                check('the external window is in front of KADOMA',
                      rank(other) < rank(hwnd))
                check('KADOMA stayed open and was not minimised',
                      not details['kadomaMinimized'])
        finally:
            dismiss(external)
            external = None
    except Exception:  # noqa: BLE001 - a broken probe must still report and clean up
        problems.append(traceback.format_exc(limit=4))
    finally:
        release()
    return {'checks': checks, 'problems': problems, 'details': details}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument('executable', nargs='?', default=None)
    parser.add_argument('--json-out', default=str(QA / 'window-not-topmost-results.json'))
    args = parser.parse_args()
    executable = Path(args.executable).resolve() if args.executable else None
    if executable is None:
        candidates = sorted((ROOT / 'release').glob('KADOMA-PDF-*-standalone.exe'))
        executable = candidates[-1] if candidates else None
    if executable is None or not executable.is_file():
        raise SystemExit('Pass the standalone EXE to check, or put one in release/.')

    QA.mkdir(parents=True, exist_ok=True)
    print(f'Checking Z-order against {executable.name}', flush=True)
    if sys.platform != 'win32':
        result = {'checks': [], 'problems': ['Windows-only check'],
                  'details': {'note': 'Skipped on this platform.'}}
    else:
        result = probe(executable)
    result['passed'] = len(result['checks'])
    result['failed'] = len(result['problems'])
    target = Path(args.json_out)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(result, indent=2), encoding='utf-8')
    for item in result['checks']:
        print('PASS:', item, flush=True)
    for item in result['problems']:
        print('FAIL:', item, flush=True)
    print(f"\n{result['passed']} checks passed, {result['failed']} failed.", flush=True)
    print(f'Results written to {target}', flush=True)
    return 1 if result['failed'] else 0


if __name__ == '__main__':
    raise SystemExit(main())
