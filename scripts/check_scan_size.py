"""Edits on a scan come out the size of the scanned letters, in a real browser.

Two flows, as a person would use them:

1. A picture-only scan: drag a box over a line. The size field must show the
   printed size, not 12. Replace the words and check the exported file: the
   new letters are as tall as the scanned line below them and stand on the
   old baseline.
2. The same scan after "Make it editable" (OCR): click a line. The editor must
   offer the printed size, not Tesseract's smaller guess; switching to Mono
   follows with Mono's own matching size; a size typed by hand is kept.

Requires Playwright, a Chromium-family browser and Tesseract. Start the
preview first:
    python run_preview.py
    python scripts/check_scan_size.py --browser /path/to/chrome   (optional)
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import pymupdf as fitz
from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import scan_metrics  # noqa: E402

SIZE = 13
LINES = ['Invoice number 20-4471 for March', 'Amount due 4,815.00 by Friday', 'Thank you for your business']


def fixture(path: Path) -> list[fitz.Rect]:
    """A 200-DPI picture-only scan with three 13 pt lines; their boxes."""
    boxes = []
    with fitz.open() as source:
        page = source.new_page(width=595, height=842)
        y = 120
        for line in LINES:
            page.insert_text((72, y), line, fontsize=SIZE, fontname='helv', color=(.1, .1, .1))
            boxes.append(fitz.Rect(70, y - SIZE, 74 + fitz.get_text_length(line, 'helv', SIZE), y + SIZE * .3))
            y += SIZE * 2.2
        png = page.get_pixmap(dpi=200, colorspace=fitz.csGRAY).tobytes('png')
    with fitz.open() as out:
        sheet = out.new_page(width=595, height=842)
        sheet.insert_image(sheet.rect, stream=png)
        out.save(path)
    return boxes


def ink(data: bytes, box: fitz.Rect):
    with fitz.open(stream=data, filetype='pdf') as doc:
        return scan_metrics.measure(doc[0], box)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument('--base-url', default='http://127.0.0.1:8000')
    parser.add_argument('--output', default='qa')
    parser.add_argument('--browser', default=None)
    args = parser.parse_args()
    output = Path(args.output).resolve()
    output.mkdir(parents=True, exist_ok=True)
    source = output / 'scan-size-fixture.pdf'
    boxes = fixture(source)
    original = source.read_bytes()
    reference = ink(original, boxes[2])
    failures: list[str] = []
    console: list[str] = []

    def check(condition: bool, name: str):
        print(('PASS: ' if condition else 'FAIL: ') + name, flush=True)
        if not condition:
            failures.append(name)

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, args=['--no-sandbox'], executable_path=args.browser)
        page = browser.new_page(viewport={'width': 1500, 'height': 1000})
        page.on('console', lambda m: console.append(m.text) if m.type == 'error' else None)
        page.on('pageerror', lambda e: console.append(str(e)))
        page.goto(args.base_url, wait_until='networkidle')
        page.locator('#file-input').set_input_files(str(source))
        page.wait_for_function('() => state.doc && !state.busy && state.content !== null', timeout=60000)
        revision = [page.evaluate('state.doc.revision')]

        def idle():
            page.wait_for_function('r => state.doc.revision > r && !state.busy && state.content !== null',
                                   arg=revision[0], timeout=120000)
            revision[0] = page.evaluate('state.doc.revision')

        def xy(x, y):
            return page.evaluate('''([x, y]) => {
                const box = document.querySelector('#pdf-page').getBoundingClientRect();
                const p = state.doc.pages[state.page];
                return [box.left + x / p.width * box.width, box.top + y / p.height * box.height];
            }''', [x, y])

        def export() -> bytes:
            ident = page.evaluate('state.doc.id')
            response = page.request.post(f'{args.base_url}/api/documents/{ident}/export/pdf', data={})
            return response.body() if response.ok else b''

        # ---- 1. picture-only scan: drag a box over the middle line
        page.locator('#context-tools [data-tool="edit"]').click()
        box = boxes[1]
        page.mouse.move(*xy(box.x0 - 4, box.y0 - 2))
        page.mouse.down()
        page.mouse.move(*xy(box.x1 + 6, box.y1 + 3), steps=8)
        page.mouse.up()
        page.wait_for_function('() => state.selection?.scanSizes', timeout=10000)
        offered = float(page.locator('#text-size').input_value())
        check(abs(offered - SIZE) <= .5, f'a box over a picture scan offers the printed size ({offered} for {SIZE} pt)')
        page.locator('#edit-text-value').fill('Amount due 9,999.00 by Monday')
        page.locator('#apply-text').click()
        idle()
        after = export()
        edited = ink(after, box + (-4, -3, 10, 3))
        old = ink(original, box)
        check(edited is not None and abs(edited.height - reference.height) / reference.height < .04,
              f'the new words are as tall as the scanned line ({edited.height if edited else 0:.2f} vs {reference.height:.2f} pt)')
        check(edited is not None and abs(edited.baseline - old.baseline) < .5,
              f'they stand on the old baseline ({edited.baseline if edited else 0:.2f} vs {old.baseline:.2f})')
        page.screenshot(path=str(output / 'scan-size-picture-edit.png'))

        # ---- 2. OCR, then click the first line
        page.keyboard.press('Control+z'); idle()
        # Started without waiting on it: it asks for confirmation first.
        page.evaluate('() => { makePageEditable(); }')
        page.locator('#confirm-action').click()
        page.wait_for_function('() => !state.busy && state.content?.runs?.some(r => r.scan)', timeout=180000)
        revision[0] = page.evaluate('state.doc.revision')
        first = page.evaluate('state.content.runs.filter(r => r.scan).sort((a, b) => a.rect[1] - b.rect[1])[0]')
        check(abs(first['size'] - SIZE) <= .5, f"an OCR line offers the printed size ({first['size']} for {SIZE} pt)")
        sizes = page.evaluate('[...new Set(state.content.runs.filter(r => r.scan).map(r => r.size))]')
        check(len(sizes) == 1, f'all three lines printed at one size share one size ({sizes})')
        r = first['rect']
        page.mouse.click(*xy((r[0] + r[2]) / 2, (r[1] + r[3]) / 2))
        page.wait_for_function('() => state.inline', timeout=10000)
        check(abs(float(page.locator('#inline-size').input_value()) - SIZE) <= .5,
              'the on-page editor opens at the printed size')
        # Mono's letters are much shorter per point than Sans, so its matching
        # size is visibly different (Serif's happens to round to the same).
        page.locator('#inline-family').select_option('monospace')
        mono = float(page.locator('#inline-size').input_value())
        check(mono == first['scanSizes']['monospace'] and mono > first['size'],
              f"switching to Mono uses Mono's own matching size ({mono} vs {first['size']})")
        page.locator('#inline-family').select_option('sans-serif')
        page.locator('#inline-size').fill('15')
        page.locator('#inline-size').dispatch_event('input')
        page.locator('#inline-family').select_option('serif')
        check(page.locator('#inline-size').input_value() == '15', 'a size typed by hand is kept when the family changes')
        page.locator('#inline-family').select_option('sans-serif')
        page.locator('#inline-size').fill(str(first['size']))
        page.locator('#inline-size').dispatch_event('input')
        page.locator('#inline-text').fill('Invoice number 20-5000 for April')
        page.locator('#inline-apply').click()
        idle()
        after = export()
        edited = ink(after, fitz.Rect(r) + (-2, -3, 30, 3))
        check(edited is not None and abs(edited.height - reference.height) / reference.height < .04,
              f'the OCR-line edit is as tall as the scanned line ({edited.height if edited else 0:.2f} vs {reference.height:.2f} pt)')
        page.screenshot(path=str(output / 'scan-size-ocr-edit.png'))
        browser.close()

    check(not console, 'no script errors in the page' + (f': {console[:3]}' if console else ''))
    print(f'\n{len(failures)} failure(s)')
    return 1 if failures else 0


if __name__ == '__main__':
    sys.exit(main())
