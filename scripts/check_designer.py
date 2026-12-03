"""Exercise the form designer in a real browser, end to end.

Opens Design Form from the home screen, edits the spec, checks the live widget
count (including the signature footer), builds the PDF, and verifies the result
is an ordinary working document with real, listed form fields.

Run against a live preview: `run_preview.py --port 8000`, then
`scripts/check_designer.py --base-url http://127.0.0.1:8000`.
"""
from __future__ import annotations
import argparse
from pathlib import Path

from playwright.sync_api import sync_playwright, expect


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument('--base-url', default='http://127.0.0.1:8000')
    parser.add_argument('--output', default='qa')
    args = parser.parse_args()
    output = Path(args.output).resolve()
    output.mkdir(parents=True, exist_ok=True)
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

        page.click('#home-sections [data-home="design"]')
        expect(page.locator('#fd-title')).to_be_visible()
        require(page.locator('#modal h2').inner_text() == 'Design a fillable form.',
                'the designer dialog did not open')
        chips = page.locator('#fd-templates [data-template]')
        require(chips.count() == 2, f'expected 2 templates, found {chips.count()}')
        require(page.locator('#fd-title').input_value().strip().upper() == 'EMPLOYEE INFORMATION FORM',
                'the employee template is not the default')
        require('4' in page.locator('#fd-summary').inner_text()
                and '28' in page.locator('#fd-summary').inner_text(),
                f"summary does not account for the signature footer: {page.locator('#fd-summary').inner_text()!r}")
        record('The designer opens on the employee template with an honest 28-widget count')

        # The signature toggle must change the promised count, and switching
        # templates must replace the whole spec.
        page.locator('#fd-sig').uncheck()
        require('26' in page.locator('#fd-summary').inner_text(),
                'turning the signature off did not drop two widgets from the summary')
        page.locator('#fd-sig').check()
        require('28' in page.locator('#fd-summary').inner_text(),
                'turning the signature back on did not restore the count')
        page.locator('[data-template="blank"]').click()
        require(page.locator('#fd-title').input_value().strip().upper() == 'NEW FORM',
                'the blank template did not replace the spec')
        page.locator('[data-template="employee"]').click()
        require('28' in page.locator('#fd-summary').inner_text(),
                'switching back to the employee template lost the spec')
        record('Template switching and the signature toggle keep the count accurate')

        # A label edit sticks, and adding a section changes the summary.
        first_label = page.locator('.fd-cell-label').first
        first_label.click()
        first_label.press('Control+a')
        first_label.press_sequentially('Surname', delay=5)
        require(page.locator('.fd-cell-label').first.input_value() == 'Surname',
                'the edited field label did not stick')
        page.locator('#fd-add-section').click()
        require('5' in page.locator('#fd-summary').inner_text(),
                'adding a section did not update the summary')
        page.locator('[data-template="employee"]').click()  # reset for the build
        record('Field labels are editable and adding a section updates the summary')

        page.screenshot(path=str(output / 'designer-dialog.png'))
        page.locator('#fd-build').click()
        page.wait_for_function('() => typeof state !== "undefined" && state.doc && !state.busy', timeout=90000)
        page.wait_for_timeout(400)
        expect(page.locator('#modal')).not_to_be_visible()

        info = page.evaluate('() => ({name: state.doc.name, forms: state.doc.formCount, view: state.view})')
        require(info['name'] == 'Employee-Information-Form.pdf',
                f"unexpected document name: {info['name']}")
        require(info['forms'] == 28, f"the built document has {info['forms']} fields, expected 28")
        widgets = page.evaluate('() => (state.content && state.content.widgets) ? state.content.widgets.length : 0')
        require(widgets > 0, 'the built form has no fields listed on the first page')
        record('Building produces a normal working document with 28 real form fields')

        page.screenshot(path=str(output / 'designer-built.png'))
        browser.close()

    print(f'\n{len(steps)} passed, {len(problems)} problems')
    for problem in problems:
        print('  -', problem)
    return 1 if problems else 0


if __name__ == '__main__':
    raise SystemExit(main())
