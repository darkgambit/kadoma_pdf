"""Prove a *designed* form is fillable in a different PDF engine.

The unit tests prove the designer writes real AcroForm widgets with the right
options, dates and resources. This proves a reader actually uses them: the
generated PDF is opened in the machine's own Chrome (PDFium, not MuPDF) and
each field is clicked and filled while the pixels inside its own box are
counted. A field that cannot be filled leaves the picture identical.

A compact spec is used for the pixel test so every field is above the fold in
the viewer. The full employee template is checked structurally, and a PNG of
its first page is written so the layout can be eyeballed.

If Chrome is not installed the check says so and exits 2 — a missing browser
is never mistaken for a pass.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'scripts'))

import pymupdf as fitz
from playwright.sync_api import sync_playwright

from app import form_builder
from app.engine import Engine
from check_reader import CHROME, VIEW, changed, page_box

QA = ROOT / 'qa'


def compact_spec():
    """Every field kind, close enough to the top for Chrome to show them all."""
    return {
        'title': 'READER CHECK', 'organization': '', 'tagline': '',
        'instructions': '', 'meta': [], 'footerNote': '', 'signature': False,
        'fileName': 'reader-check.pdf',
        'sections': [{'title': 'FIELDS', 'rows': [
            [{'label': 'Name', 'kind': 'text'}],
            [{'label': 'Born', 'kind': 'date'}],
            [{'label': 'Dept', 'kind': 'dropdown', 'choices': ['Engineering', 'Finance']}],
            [{'label': 'Agree', 'kind': 'checkbox'}],
            [{'label': 'PWD', 'kind': 'yesno'}],
        ]}],
    }


def widgets_of(data):
    with fitz.open(stream=data, filetype='pdf') as doc:
        return [(w.field_name, w.field_type_string,
                 tuple(round(v, 1) for v in w.rect))
                for page in doc for w in (page.widgets() or [])]


def main() -> int:
    QA.mkdir(exist_ok=True)
    machine = Engine()

    # The full template: structure and a picture of the layout.
    full, report = form_builder.build(form_builder.employee_template(),
                                      machine._create_field)
    (QA / 'designed-employee-form.pdf').write_bytes(full)
    with fitz.open(stream=full, filetype='pdf') as doc:
        doc[0].get_pixmap(matrix=fitz.Matrix(1.5, 1.5), alpha=False,
                          annots=True).save(QA / 'designed-employee-form.png')
    print(f"Employee template: {report['widgetsCreated']} widgets on "
          f"{report['pages']} page(s), {report['sections']} sections")
    if report['widgetsCreated'] != 28:
        print('The employee template did not produce its expected 28 widgets.')
        return 1

    if not CHROME.exists():
        print('Chrome is not installed here, so the other-reader check cannot run.')
        return 2

    data, _ = form_builder.build(compact_spec(), machine._create_field)
    target = QA / 'designed-reader-check.pdf'
    target.write_bytes(data)
    fields = widgets_of(data)
    print(f'Compact form: {len(fields)} widgets -> {target.name}')

    url = 'file:///' + str(target).replace('\\', '/')
    failures = []
    with sync_playwright() as play:
        browser = play.chromium.launch(channel='chrome', headless=True)
        page = browser.new_page(viewport={'width': VIEW[0], 'height': VIEW[1]},
                                color_scheme='light')
        page.goto(url)
        page.wait_for_timeout(5000)
        empty = QA / 'designed-reader-empty.png'
        page.screenshot(path=str(empty))
        left, top, scale = page_box(empty)
        print(f'page at {left},{top} · {scale:.3f} px per point')

        for index, (name, kind, rect) in enumerate(fields):
            x0, y0, x1, y1 = rect
            box = (round(left + x0 * scale), round(top + y0 * scale),
                   round(left + x1 * scale), round(top + y1 * scale))
            before = QA / f'designed-field-{index}-before.png'
            page.screenshot(path=str(before))
            page.mouse.click((box[0] + box[2]) // 2, (box[1] + box[3]) // 2)
            page.wait_for_timeout(350)
            if kind == 'CheckBox':
                pass  # the click itself toggles it
            elif kind in ('ComboBox', 'ListBox'):
                page.keyboard.press('ArrowDown')
                page.keyboard.press('Enter')
            else:
                page.keyboard.type('2026-11-08' if 'date' in name.lower() else 'Angelo')
            page.wait_for_timeout(650)
            after = QA / f'designed-field-{index}-after.png'
            page.screenshot(path=str(after))
            moved = changed(before, after, box)
            ok = moved > 12
            print(f'  {kind:<10} {name[:24]:<24} {moved:>5} px changed  '
                  f'{"filled" if ok else "NOT FILLED"}')
            if not ok:
                failures.append(f'{name} ({kind})')

        page.screenshot(path=str(QA / 'designed-reader-filled.png'))
        browser.close()

    if failures:
        print('Fields another reader could not fill:', ', '.join(failures))
        return 1
    print(f'All {len(fields)} designed fields took input in Chrome — no KADOMA involved.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
