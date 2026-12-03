"""Prove that opening a fillable PDF leaves it visibly and actually fillable.

The engine never strips widgets on open, but the viewer used to show the form
as a flat page image in reading mode with no clickable targets at all — which
reads as "the fillable became static". This check opens a real fillable PDF
through the file picker, proves the fields are highlighted and clickable from
reading view, fills one, and proves the exported file is still a working form.

Run against a live preview: `run_preview.py --port 8000`, then
`scripts/check_fillable_open.py --base-url http://127.0.0.1:8000`.
"""
from __future__ import annotations
import argparse
from pathlib import Path

import pymupdf as fitz
from playwright.sync_api import sync_playwright, expect


def make_form(path: Path):
    with fitz.open() as doc:
        page = doc.new_page(width=595, height=842)
        page.insert_text((72, 60), 'Fillable intake form', fontsize=16)
        text = fitz.Widget()
        text.rect = fitz.Rect(72, 100, 360, 126)
        text.field_name = 'FullName'
        text.field_type = fitz.PDF_WIDGET_TYPE_TEXT
        text.field_value = ''
        page.add_widget(text)
        choice = fitz.Widget()
        choice.rect = fitz.Rect(72, 150, 360, 176)
        choice.field_name = 'Department'
        choice.field_type = fitz.PDF_WIDGET_TYPE_COMBOBOX
        choice.choice_values = ['Please select...', 'Engineering', 'Finance']
        choice.field_value = 'Please select...'
        page.add_widget(choice)
        check = fitz.Widget()
        check.rect = fitz.Rect(72, 200, 88, 216)
        check.field_name = 'Confirmed'
        check.field_type = fitz.PDF_WIDGET_TYPE_CHECKBOX
        check.field_value = False
        page.add_widget(check)
        doc.save(path)


def widget_map(data: bytes):
    with fitz.open(stream=data, filetype='pdf') as doc:
        return {w.field_name: w.field_value for p in doc for w in (p.widgets() or [])}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--base-url', default='http://127.0.0.1:8000')
    parser.add_argument('--output', default='qa')
    args = parser.parse_args()
    output = Path(args.output).resolve()
    output.mkdir(parents=True, exist_ok=True)
    fixture = output / 'fillable-open.pdf'
    make_form(fixture)
    steps, problems = [], []

    def record(name):
        print('PASS:', name, flush=True)
        steps.append(name)

    def require(condition, message):
        if not condition:
            problems.append(message)
            print('FAIL:', message, flush=True)

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, args=['--no-sandbox'])
        page = browser.new_page(viewport={'width': 1440, 'height': 1000}, accept_downloads=True)
        page.set_default_timeout(35000)
        page.on('pageerror', lambda error: problems.append(f'page error: {error}'))
        page.goto(args.base_url, wait_until='networkidle')

        page.locator('#file-input').set_input_files(str(fixture))
        page.wait_for_function('() => typeof state !== "undefined" && state.doc && !state.busy', timeout=90000)
        page.wait_for_timeout(400)

        # It opens in reading view. The fields must be highlighted there, not
        # hidden behind the Fill tool where nobody would know to look.
        require(page.get_attribute('#navigation .nav-item.active', 'data-view') == 'edit',
                'the document did not open in the edit/reading view')
        hits = page.locator('.widget-hit.passive')
        require(hits.count() == 3, f'expected 3 highlighted fields in reading view, found {hits.count()}')
        require(page.locator('#open-fill-panel').count() == 1,
                'reading view has no "Fill this form" callout')
        hint = page.locator('#tool-hint').inner_text()
        require('fillable field' in hint, f'tool hint does not mention the fields: {hint!r}')
        record('Reading view highlights all three fields and offers a fill action')
        page.screenshot(path=str(output / 'fillable-open-reading.png'))

        # Clicking an outlined field must actually reach a working input.
        hits.first.click()
        page.wait_for_timeout(300)
        require(page.get_attribute('#navigation .nav-item.active', 'data-view') == 'forms',
                'clicking a field did not open the Forms view')
        require(page.get_attribute('.tool-button.active', 'data-tool') == 'fill',
                'clicking a field did not select the Fill tool')
        require(page.locator('[data-field-xref]').count() == 3,
                'the fill panel did not list all three fields')
        focused = page.evaluate('() => document.activeElement?.id || ""')
        require(focused.startswith('fill-'), f'the clicked field was not focused (active={focused!r})')
        record('Clicking a highlighted field opens the fill panel focused on that field')

        # Fill it through the real UI, then export and inspect the bytes.
        first = page.locator('[data-field-xref]').first
        first.click()
        first.press('Control+a')
        first.press_sequentially('Ada Lovelace', delay=6)
        page.locator('#save-form-values').click()
        page.wait_for_function('() => !state.busy', timeout=30000)
        page.wait_for_timeout(200)

        page.locator('#export-document').click()
        with page.expect_download() as download:
            page.locator('#start-export').click()
        target = output / 'fillable-open-export.pdf'
        download.value.save_as(target)
        expect(page.locator('#modal')).not_to_be_visible()

        values = widget_map(target.read_bytes())
        require(len(values) == 3, f'exported PDF lost fields: {values}')
        require(values.get('FullName') == 'Ada Lovelace',
                f'exported PDF did not keep the filled value: {values}')
        record('Filling in the UI produces an exported PDF that is still a working form')

        page.screenshot(path=str(output / 'fillable-open.png'))
        browser.close()

    print(f'\n{len(steps)} passed, {len(problems)} problems')
    for problem in problems:
        print('  -', problem)
    return 1 if problems else 0


if __name__ == '__main__':
    raise SystemExit(main())
