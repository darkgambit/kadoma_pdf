"""Verify the right-click Combine path and, crucially, that failures are visible.

The engine and the shell both have to be exercised with a real browser, because
the symptom reported was "nothing happens". This starts the same server-side
state desktop.py sets up — desktop mode, a pending queue and a watcher draining
`.combine` / `.open` / `.error` files — then drives the interface and asserts:

1. a combine queued at startup produces one document with all the pages;
2. a combine handed to an already-running window does the same;
3. a combine that fails shows a toast naming the reason instead of vanishing;
4. an explicit shell error is shown.

No Explorer click is simulated here: Windows' expansion of `%*` is not
observable from a headless process. `tests/test_shell_combine.py` covers the
argument reconstruction, and `scripts/check_exe.py` reads the verb back from the
registry.
"""
from __future__ import annotations
import json
import socket
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import pymupdf as fitz
import uvicorn
from playwright.sync_api import sync_playwright

from app.server import app, engine
from desktop import pending_dir, take_pending

QA = ROOT / 'qa'


def make_files(folder: Path, count: int, heading: str) -> list[str]:
    folder.mkdir(parents=True, exist_ok=True)
    paths = []
    for i in range(count):
        p = folder / f'{heading.lower()} {i + 1}.pdf'
        with fitz.open() as doc:
            page = doc.new_page()
            page.insert_text((72, 96), f'{heading} {i + 1}', fontsize=20)
            doc.save(p)
        paths.append(str(p))
    return paths


def main() -> int:
    QA.mkdir(exist_ok=True)
    scratch = Path(tempfile.mkdtemp(prefix='kadoma-shell-combine-'))
    paths = make_files(scratch / 'Invoices 2026', 3, 'INVOICE')
    print(f'{len(paths)} fixture PDFs, including paths with spaces', flush=True)

    # A private queue: never disturb a desktop copy that may be running.
    queue = scratch / 'pending'
    queue.mkdir()
    import desktop
    desktop.pending_dir = lambda: queue

    engine.documents.clear()
    app.state.token = None
    app.state.desktop = True
    app.state.pending_open = []
    app.state.pending_lock = threading.Lock()

    stop = threading.Event()

    def watch():
        while not stop.wait(.4):
            for entry in take_pending():
                with app.state.pending_lock:
                    app.state.pending_open.append(entry)

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(('127.0.0.1', 0))
    sock.listen(128)
    port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host='127.0.0.1', port=port,
                                           log_level='error', access_log=False,
                                           loop='asyncio', http='h11', ws='none'))
    service = threading.Thread(target=lambda: server.run(sockets=[sock]), daemon=True)
    service.start()
    watcher = threading.Thread(target=watch, daemon=True)
    watcher.start()
    deadline = time.monotonic() + 15
    while not server.started and time.monotonic() < deadline:
        time.sleep(.05)

    checks, problems = [], []

    def record(name):
        print('PASS:', name, flush=True)
        checks.append(name)

    def require(condition, message):
        if not condition:
            print('FAIL:', message, flush=True)
            problems.append(message)

    def toasts(page):
        return page.locator('#toast-stack .toast').all_inner_texts()

    with sync_playwright() as play:
        browser = play.chromium.launch(headless=True, args=['--no-sandbox'])
        page = browser.new_page(viewport={'width': 1440, 'height': 1000})
        page_errors = []
        page.on('pageerror', lambda e: page_errors.append(str(e)))
        page.goto(f'http://127.0.0.1:{port}/', wait_until='networkidle')
        page.wait_for_function('() => typeof state !== "undefined" && state.capabilities.desktop === true',
                               timeout=30000)
        page.wait_for_timeout(1200)

        # 1. Startup: the primary process seeds the queue in memory.
        with app.state.pending_lock:
            app.state.pending_open.append({'action': 'combine', 'paths': paths})
        try:
            page.wait_for_function('() => state.doc && state.doc.pageCount >= 3', timeout=15000)
            name = page.evaluate('() => state.doc.name')
            record(f'startup combine produces one 3-page document ({name})')
        except Exception as exc:
            require(False, f'startup combine did not produce a 3-page document: {str(exc)[:120]}')

        # 2. Handoff: a second launch drops a .combine file for the running window.
        page.evaluate('() => { state.doc = null; }')
        (queue / f'{time.time_ns()}-check.combine').write_text(json.dumps(paths), encoding='utf-8')
        try:
            page.wait_for_function('() => state.doc && state.doc.pageCount >= 3', timeout=15000)
            record('running-window handoff combines all 3 files into one document')
        except Exception as exc:
            require(False, f'handoff combine failed: {str(exc)[:120]}')

        # 3. A failure must be visible, not swallowed by an empty catch.
        page.locator('#toast-stack').evaluate('(el) => el.innerHTML = ""')
        bad = paths[:1] + [str(scratch / 'gone.pdf')]
        with app.state.pending_lock:
            app.state.pending_open.append({'action': 'combine', 'paths': bad})
        try:
            page.wait_for_function('() => document.querySelectorAll("#toast-stack .toast").length > 0',
                                   timeout=15000)
            text = ' | '.join(toasts(page))
            require('gone.pdf' in text and 'combine' in text.lower(),
                    f'failure toast did not name the cause: {text!r}')
            record('a failed combine shows a toast naming the missing file')
        except Exception as exc:
            require(False, f'a failed combine was silent: {str(exc)[:120]}')

        # 4. A password-protected PDF: the reason and the way out are both shown.
        locked = scratch / 'protected.pdf'
        with fitz.open() as doc:
            doc.new_page()
            doc.save(locked, encryption=fitz.PDF_ENCRYPT_AES_256,
                     owner_pw='owner', user_pw='user')
        page.locator('#toast-stack').evaluate('(el) => el.innerHTML = ""')
        with app.state.pending_lock:
            app.state.pending_open.append({'action': 'combine',
                                          'paths': paths[:1] + [str(locked)]})
        try:
            page.wait_for_function('() => document.querySelectorAll("#toast-stack .toast").length > 0',
                                   timeout=15000)
            text = ' | '.join(toasts(page))
            require('password-protected' in text and 'Combine Files' in text,
                    f'protected-PDF failure did not explain the way out: {text!r}')
            record('a password-protected PDF explains itself and points to Combine Files')
        except Exception as exc:
            require(False, f'protected-PDF failure was silent: {str(exc)[:120]}')

        # 5. An explicit shell error (no paths arrived) is shown too.
        page.locator('#toast-stack').evaluate('(el) => el.innerHTML = ""')
        with app.state.pending_lock:
            app.state.pending_open.append({'action': 'error',
                                          'message': 'Windows did not pass any PDF files to combine.'})
        try:
            page.wait_for_function('() => document.querySelectorAll("#toast-stack .toast").length > 0',
                                   timeout=15000)
            text = ' | '.join(toasts(page))
            require('Windows did not pass any PDF' in text, f'shell error was not shown: {text!r}')
            record('a shell-level error is shown instead of an empty workspace')
        except Exception as exc:
            require(False, f'shell error was silent: {str(exc)[:120]}')

        require(not page_errors, f'uncaught JavaScript errors: {page_errors[:3]}')
        page.screenshot(path=str(QA / 'shell-combine.png'))
        browser.close()

    stop.set()
    server.should_exit = True
    print(f'\n{len(checks)} passed, {len(problems)} problems')
    for problem in problems:
        print('  -', problem)
    return 1 if problems else 0


if __name__ == '__main__':
    raise SystemExit(main())
