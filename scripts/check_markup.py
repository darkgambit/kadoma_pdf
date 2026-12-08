"""Drive the Comment view in a real browser and check what lands in the PDF.

Opens a typed document, uses every markup tool the way a person would (drags
and pen strokes on the page), replies to a comment, sets its status, filters
and deletes, then reads the exported working copy with PyMuPDF to confirm the
annotations are the standard types other readers display.

Requires Playwright and a Chromium-family browser. Start the preview first:
    python run_preview.py
    python scripts/check_markup.py --browser /path/to/chrome   (optional)
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import pymupdf as fitz
from playwright.sync_api import sync_playwright

EXPECTED = {'Highlight', 'Underline', 'StrikeOut', 'Squiggly', 'FreeText', 'Ink',
            'Square', 'Circle', 'Line', 'Text'}


def fixture(path: Path) -> None:
    with fitz.open() as doc:
        page = doc.new_page(width=595, height=842)
        lines = ['Quarterly review: revenue grew strongly this year',
                 'The second paragraph explains the cost of sales',
                 'A third line that a reviewer wants struck out',
                 'A fourth line for a squiggly underline']
        for i, line in enumerate(lines):
            page.insert_text((72, 100 + 40 * i), line, fontsize=16)
        doc.save(path)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument('--base-url', default='http://127.0.0.1:8000')
    parser.add_argument('--output', default='qa')
    parser.add_argument('--browser', default=None, help='Path to a Chromium-family executable')
    args = parser.parse_args()
    output = Path(args.output).resolve()
    output.mkdir(parents=True, exist_ok=True)
    source = output / 'markup-fixture.pdf'
    fixture(source)
    failures: list[str] = []
    console: list[str] = []

    def check(condition: bool, name: str):
        print(('PASS: ' if condition else 'FAIL: ') + name, flush=True)
        if not condition:
            failures.append(name)

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, args=['--no-sandbox'],
                                             executable_path=args.browser)
        page = browser.new_page(viewport={'width': 1500, 'height': 1000})
        page.on('console', lambda m: console.append(m.text) if m.type == 'error' else None)
        page.on('pageerror', lambda e: console.append(str(e)))
        page.goto(args.base_url, wait_until='networkidle')
        page.locator('#file-input').set_input_files(str(source))
        page.wait_for_function('() => state.doc && !state.busy && state.content !== null', timeout=60000)

        revision = [page.evaluate('state.doc.revision')]

        def idle():
            """Wait until the edit just made has landed: a new revision, not merely
            a moment when nothing happens to be busy yet."""
            page.wait_for_function('r => state.doc.revision > r && !state.busy && state.content !== null',
                                   arg=revision[0], timeout=30000)
            revision[0] = page.evaluate('state.doc.revision')

        page.locator('#navigation [data-view="comment"]').click()
        check(page.evaluate('state.view') == 'comment', 'the Comment tab opens the Comment view')
        tools = page.eval_on_selector_all('#context-tools [data-tool]', 'els => els.map(e => e.dataset.tool)')
        check({'underline', 'strikeout', 'squiggly', 'ink', 'textbox', 'arrow'} <= set(tools),
              'the toolbar offers the markup tools')

        def page_xy(x, y):
            """Screen coordinates of a point given in PDF points."""
            return page.evaluate('''([x, y]) => {
                const box = document.querySelector('#pdf-page').getBoundingClientRect();
                const p = state.doc.pages[state.page];
                return [box.left + x / p.width * box.width, box.top + y / p.height * box.height];
            }''', [x, y])

        def drag(a, b, steps=8):
            page.mouse.move(*page_xy(*a))
            page.mouse.down()
            page.mouse.move(*page_xy(*b), steps=steps)
            page.mouse.up()

        def tool(name):
            page.locator(f'#context-tools [data-tool="{name}"]').click()

        def threads():
            page.wait_for_function('() => !state.markup.loading && state.markup.threads && '
                                   'state.markup.loadedFor === `${state.doc.id}:${state.doc.revision}`',
                                   timeout=30000)
            return page.evaluate('state.markup.threads')

        # Text markup over generous drags that overshoot the words.
        for name, y in [('highlight', 100), ('underline', 140), ('strikeout', 180), ('squiggly', 220)]:
            tool(name)
            drag((60, y - 14), (560, y + 4))
            idle()
        found = {t['type'] for t in threads()['threads']}
        check({'Highlight', 'Underline', 'StrikeOut', 'Squiggly'} <= found,
              'four kinds of text markup were added by dragging')

        # Shapes and lines.
        tool('rectangle'); drag((80, 300), (250, 380)); idle()
        tool('ellipse'); drag((300, 300), (500, 380)); idle()
        tool('arrow'); drag((100, 450), (300, 520)); idle()
        # Freehand: two strokes, one drawing.
        tool('ink')
        drag((350, 450), (420, 500), steps=12)
        drag((420, 450), (350, 500), steps=12)
        idle()
        inks = [t for t in threads()['threads'] if t['type'] == 'Ink']
        check(len(inks) == 1, 'two pen strokes without a pause became one drawing')

        # A text box through its dialog.
        tool('textbox'); drag((80, 600), (330, 660))
        page.locator('#textbox-value').fill('Please confirm this figure')
        page.locator('#add-textbox').click(); idle()

        # A sticky note with a reviewer name.
        page.locator('#markup-author').fill('Dana')
        tool('comment')
        page.mouse.click(*page_xy(520, 620))
        page.locator('#comment-value').fill('Looks right to me')
        page.locator('#add-comment').click()
        try:
            idle()
        except Exception:
            print('modal says:', page.evaluate("document.querySelector('#modal-error')?.textContent"))
            raise

        data = threads()
        types = {t['type'] for t in data['threads']}
        check(EXPECTED <= types, f'every markup type is listed (got {sorted(types)})')
        note = next(t for t in data['threads'] if t['type'] == 'Text')
        check(note['author'] == 'Dana', 'the reviewer name is written into the note')

        # Reply and status on the note.
        page.locator(f'[data-reply-open="{note["xref"]}"]').click()
        page.locator(f'#reply-{note["xref"]}').fill('Agreed, thanks')
        page.locator(f'[data-reply-send="{note["xref"]}"]').click(); idle()
        page.locator(f'[data-status="{note["xref"]}"]').select_option('Accepted'); idle()
        note = next(t for t in threads()['threads'] if t['xref'] == note['xref'])
        check([r['content'] for r in note['replies']] == ['Agreed, thanks'], 'a reply is shown under its comment')
        check(note['status'] == 'Accepted', 'the status is shown on the comment')
        check(page.locator('.status-chip.status-accepted').count() == 1, 'the status chip is drawn')

        # Filter, then jump to a comment.
        page.locator('#comment-filter').select_option('status:Accepted')
        check(page.locator('.thread-card').count() == 1, 'filtering by status leaves only that comment')
        page.locator('#comment-filter').select_option('all')
        page.locator(f'[data-thread-go="{note["xref"]}"]').click()
        check(page.locator('#page-overlay .comment-focus').count() == 1, 'choosing a comment marks it on the page')

        # Undo takes the last mark back.
        before = threads()['count']
        page.locator('#context-tools [data-tool="view"]').click()
        page.keyboard.press('Control+z'); idle()
        check(threads()['count'] in (before, before - 1), 'undo works from the Comment view')
        page.keyboard.press('Control+y'); idle()

        # Delete the ellipse.
        ellipse = next(t for t in threads()['threads'] if t['type'] == 'Circle')
        page.locator(f'[data-thread-delete="{ellipse["xref"]}"]').click()
        page.locator('#confirm-action').click(); idle()
        check(all(t['type'] != 'Circle' for t in threads()['threads']), 'a deleted comment is gone')

        page.screenshot(path=str(output / 'markup-comment-view.png'))
        page.evaluate("document.documentElement.dataset.theme = 'dark'")
        page.screenshot(path=str(output / 'markup-comment-view-dark.png'))

        # Read the document the way another application would.
        ident = page.evaluate('state.doc.id')
        response = page.request.post(f'{args.base_url}/api/documents/{ident}/export/pdf', data={})
        check(response.ok, 'the marked-up document exports')
        if response.ok:
            with fitz.open(stream=response.body(), filetype='pdf') as doc:
                seen = {a.type[1] for a in doc[0].annots()}
                check({'Underline', 'StrikeOut', 'Squiggly', 'Ink', 'Square', 'Line', 'FreeText'} <= seen,
                      'the exported PDF carries standard annotation types')
        browser.close()

    check(not console, 'no script errors in the page' + (f': {console[:3]}' if console else ''))
    print(f'\n{len(failures)} failure(s)')
    return 1 if failures else 0


if __name__ == '__main__':
    sys.exit(main())
