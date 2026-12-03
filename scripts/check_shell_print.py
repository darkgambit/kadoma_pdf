"""Verify the right-click Print path end to end in a real browser.

The print call itself is stubbed: a check script must never send paper to a
stranger's printer. Everything else is the shipped path — the `.print` queue,
the watcher, the pending-open poll in app.js, the POST to the print-by-path
route, and the success/failure toasts.

What this cannot prove is Explorer's own `%*` expansion or a real print job;
`tests/test_shell_print.py` covers token rebuilding, `scripts/check_exe.py`
reads both verbs back from the registry, and `tests/test_printing.py` exercises
the GDI renderer.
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

import desktop
from app import printing
from app.server import app, engine

QA = ROOT / 'qa'


def make_files(folder: Path) -> list[str]:
    folder.mkdir(parents=True, exist_ok=True)
    made = []
    for index, pages in enumerate((1, 2), start=1):
        path = folder / f'invoice {index}.pdf'
        with fitz.open() as document:
            for page in range(pages):
                document.new_page().insert_text((72, 96), f'INVOICE {index}', fontsize=20)
            document.save(path)
        made.append(str(path))
    return made


def main() -> int:
    QA.mkdir(exist_ok=True)
    scratch = Path(tempfile.mkdtemp(prefix='kadoma-shell-print-'))
    paths = make_files(scratch / 'Invoices 2026')
    print(f'{len(paths)} fixture PDFs, including a path with spaces', flush=True)

    queue = scratch / 'pending'
    queue.mkdir()
    desktop.pending_dir = lambda: queue

    engine.documents.clear()
    app.state.token = None
    app.state.desktop = True
    app.state.pending_open = []
    app.state.pending_lock = threading.Lock()

    jobs: list[str] = []

    def fake_print(data, name, printer=None, **_options):
        jobs.append(name)
        return {'ok': True, 'printer': printer or 'Test Printer',
                'pages': printing.page_count(data)}

    printing.print_pdf = fake_print

    stop = threading.Event()

    def watch():
        while not stop.wait(.4):
            for entry in desktop.take_pending():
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

    def clear_toasts(page):
        page.locator('#toast-stack').evaluate('(el) => el.innerHTML = ""')

    with sync_playwright() as play:
        browser = play.chromium.launch(headless=True, args=['--no-sandbox'])
        page = browser.new_page(viewport={'width': 1440, 'height': 1000})
        page_errors = []
        page.on('pageerror', lambda error: page_errors.append(str(error)))
        page.goto(f'http://127.0.0.1:{port}/', wait_until='networkidle')
        page.wait_for_function('() => typeof state !== "undefined" && state.capabilities.desktop === true',
                               timeout=30000)
        page.wait_for_timeout(1200)

        # 1. A print queued at startup prints every file but opens nothing.
        with app.state.pending_lock:
            app.state.pending_open.append({'action': 'print', 'paths': paths})
        try:
            page.wait_for_function('() => document.querySelectorAll("#toast-stack .toast").length > 0',
                                   timeout=15000)
            text = ' | '.join(toasts(page))
            require('3 pages' in text and '2 files' in text and 'Test Printer' in text,
                    f'print success toast was wrong: {text!r}')
            require(jobs == ['invoice 1.pdf', 'invoice 2.pdf'],
                    f'the two files were not printed once each, in order: {jobs}')
            require(page.evaluate('() => state.doc === null'),
                    'right-click Print opened a document into the workspace')
            record('startup print sends both files in order and opens no document')
        except Exception as exc:
            require(False, f'startup print did not finish: {str(exc)[:160]}')

        # 2. Handoff from a second launch: raw `%*` tokens, rebuilt the same way
        #    desktop.py rebuilds them, then dropped in a .print file.
        clear_toasts(page)
        jobs.clear()
        tokens = [part for path in paths for part in path.split(' ')]
        rebuilt = desktop.combine_paths_from_tokens(tokens)
        require(rebuilt == paths, f'path tokens rebuilt incorrectly: {rebuilt}')
        (queue / f'{time.time_ns()}-check.print').write_text(json.dumps(rebuilt), encoding='utf-8')
        try:
            page.wait_for_function('() => document.querySelectorAll("#toast-stack .toast").length > 0',
                                   timeout=15000)
            text = ' | '.join(toasts(page))
            require('2 files' in text and len(jobs) == 2,
                    f'handoff print failed: {text!r}, jobs={jobs}')
            record('a second launch hands a .print file to the running window')
        except Exception as exc:
            require(False, f'handoff print was silent: {str(exc)[:160]}')

        # 3. A missing file must be named, not swallowed.
        clear_toasts(page)
        jobs.clear()
        with app.state.pending_lock:
            app.state.pending_open.append({'action': 'print',
                                          'paths': paths + [str(scratch / 'gone.pdf')]})
        try:
            page.wait_for_function('() => document.querySelectorAll("#toast-stack .toast").length > 0',
                                   timeout=15000)
            text = ' | '.join(toasts(page))
            require('gone.pdf' in text, f'failed print did not name the file: {text!r}')
            require(not jobs, 'a request with a missing file still reached the printer')
            record('a failed print shows a toast naming the missing file')
        except Exception as exc:
            require(False, f'failed print was silent: {str(exc)[:160]}')

        require(not page_errors, f'uncaught JavaScript errors: {page_errors[:3]}')
        page.screenshot(path=str(QA / 'shell-print.png'))
        browser.close()

    stop.set()
    server.should_exit = True
    print(f'\n{len(checks)} passed, {len(problems)} problems')
    for problem in problems:
        print('  -', problem)
    return 1 if problems else 0


if __name__ == '__main__':
    raise SystemExit(main())
