"""Design a complete, fillable PDF form from a specification.

KADOMA can already put one field on a page, or detect where fields belong in a
flat PDF somebody designed elsewhere. What it could not do is *make the form*:
draw the title, the numbered section bars, the labelled rows and the signature
block, and put real AcroForm widgets in exactly those boxes.

This module does that. `build()` returns PDF bytes; every field is a widget
created through the engine's own `create_field` callback, so a form made here
has the same fonts, colours, date keys and Acrobat resources as one made by
hand in the Forms view. `ensure_acroform()` runs at the end, which is what makes
the result usable in Acrobat, Chrome, Preview and a phone — not just in KADOMA.

The layout is deliberately simple and predictable: A4 portrait, a header with
the organisation and a small metadata table, a centred title, numbered section
bars, and rows of labelled cells. Rows flow onto as many pages as they need.
No image assets, no fonts to install, no network.
"""
from __future__ import annotations

import re
from typing import Callable

import pymupdf as fitz

from . import form_prep
from .errors import PDFError

PAGE_WIDTH, PAGE_HEIGHT = 595.0, 842.0
MARGIN = 34.0
CONTENT_WIDTH = PAGE_WIDTH - 2 * MARGIN
BOTTOM = PAGE_HEIGHT - 42

# The palette of the sample the feature was asked for: dark slate-blue bars,
# pale blue fields, thin grey rules.
NAVY = (0.18, 0.29, 0.43)
WHITE = (1, 1, 1)
INK = (0.13, 0.15, 0.20)
MUTED = (0.38, 0.41, 0.48)
RULE = (0.62, 0.68, 0.77)
FIELD_FILL = (0.86, 0.90, 0.97)
FIELD_BORDER = (0.60, 0.69, 0.83)
META_FILL = (0.97, 0.98, 1.0)

KINDS = ('text', 'textarea', 'date', 'dropdown', 'checkbox', 'yesno')
DATE_FORMATS = ('YYYY-MM-DD', 'DD/MM/YYYY', 'MM/DD/YYYY', 'DD.MM.YYYY')

MAX_SECTIONS = 30
MAX_ROWS = 60
MAX_CELLS_PER_ROW = 6
MAX_FIELDS = 200
MAX_CHOICES = 40
# The signature footer draws a signature line and a date field. It is part of
# the built PDF, so the preview count has to include it or the dialog promises
# fewer widgets than the document actually contains.
SIGNATURE_WIDGETS = 2

CreateField = Callable[..., str]


# ---------------------------------------------------------------------------
# The specification. Everything that reaches the PDF is validated here, so a
# malformed request is refused with a reason instead of drawing a broken form.

def _text(value, limit: int, default: str = '') -> str:
    if value is None:
        return default
    if not isinstance(value, str):
        raise PDFError('Form text must be words, not other values.')
    return ' '.join(value.split())[:limit]


def _cell(raw) -> dict:
    if not isinstance(raw, dict):
        raise PDFError('Every field needs a label and a type.')
    label = _text(raw.get('label'), 80)
    kind = raw.get('kind')
    if kind not in KINDS:
        kind = 'text'
    span = raw.get('span', 1)
    if isinstance(span, bool) or not isinstance(span, int):
        span = 1
    else:
        span = max(1, min(6, span))
    choices = raw.get('choices') or []
    if not isinstance(choices, list):
        choices = []
    choices = [_text(choice, 80) for choice in choices[:MAX_CHOICES]]
    choices = [choice for choice in choices if choice]
    date_format = raw.get('dateFormat')
    if date_format not in DATE_FORMATS:
        date_format = 'MM/DD/YYYY'
    return {
        'label': label,
        'kind': kind,
        'span': span,
        'choices': choices,
        'placeholder': _text(raw.get('placeholder'), 40, 'Please select...'),
        'dateFormat': date_format,
        'text': _text(raw.get('text'), 60),
    }


def normalize(spec) -> dict:
    """Validate a form specification and fill in every default.

    Kept separate from `build` so the interface can show what it is about to
    make, and so a bad spec is refused before any drawing starts.
    """
    if not isinstance(spec, dict):
        raise PDFError('Describe the form first.')
    sections = spec.get('sections')
    if not isinstance(sections, list) or not sections:
        raise PDFError('Add at least one section to the form.')
    if len(sections) > MAX_SECTIONS:
        raise PDFError(f'A form can have up to {MAX_SECTIONS} sections.')

    cleaned, cells = [], 0
    for index, section in enumerate(sections):
        if not isinstance(section, dict):
            raise PDFError(f'Section {index + 1} is not described properly.')
        rows = section.get('rows')
        if not isinstance(rows, list) or not rows:
            raise PDFError(f'Section {index + 1} needs at least one row.')
        if len(rows) > MAX_ROWS:
            raise PDFError(f'A section can have up to {MAX_ROWS} rows.')
        out_rows = []
        for row in rows:
            if not isinstance(row, list) or not row:
                raise PDFError('Every row needs at least one field.')
            if len(row) > MAX_CELLS_PER_ROW:
                raise PDFError(f'A row can hold up to {MAX_CELLS_PER_ROW} fields.')
            out_rows.append([_cell(cell) for cell in row])
            cells += len(row)
        if cells > MAX_FIELDS:
            raise PDFError(f'A form can have up to {MAX_FIELDS} fields.')
        cleaned.append({'title': _text(section.get('title'), 90, f'SECTION {index + 1}'),
                        'rows': out_rows})

    meta = spec.get('meta') or []
    if not isinstance(meta, list):
        meta = []
    cleaned_meta = []
    for pair in meta[:4]:
        if isinstance(pair, (list, tuple)) and len(pair) == 2:
            cleaned_meta.append([_text(pair[0], 40), _text(pair[1], 40)])
    return {
        'title': _text(spec.get('title'), 120, 'INFORMATION FORM'),
        'organization': _text(spec.get('organization'), 60),
        'tagline': _text(spec.get('tagline'), 60),
        'instructions': _text(spec.get('instructions'), 240),
        'meta': cleaned_meta,
        'footerNote': _text(spec.get('footerNote'), 240),
        'signature': bool(spec.get('signature', True)),
        'fileName': _text(spec.get('fileName'), 80),
        'sections': cleaned,
    }


def employee_template() -> dict:
    """The form in the reference the feature was asked for.

    Four numbered sections, labelled rows, dropdowns that start on a prompt,
    two date fields with a calendar, Yes/No pairs, a certification line and a
    signature/date footer. Editing this spec in the dialog makes another form.
    """
    return {
        'title': 'EMPLOYEE INFORMATION FORM',
        'organization': 'TIBISTI',
        'tagline': 'EXCELLENCE TOGETHER',
        'instructions': 'Please fill out all applicable fields. Information provided will be kept confidential.',
        'meta': [['Form No.:', 'HR-FRM-001'], ['Revision No.:', '00'], ['Date:', 'Jan 01, 2024']],
        'footerNote': 'I hereby certify that the information provided above is true and correct to the best of my knowledge.',
        'signature': True,
        'fileName': 'Employee-Information-Form.pdf',
        'sections': [
            {'title': 'PERSONAL INFORMATION', 'rows': [
                [{'label': 'Last Name', 'kind': 'text'}, {'label': 'First Name', 'kind': 'text'},
                 {'label': 'Middle Name', 'kind': 'text'}],
                [{'label': 'Date of Birth', 'kind': 'date'},
                 {'label': 'Gender', 'kind': 'dropdown', 'choices': ['Male', 'Female', 'Other']},
                 {'label': 'Civil Status', 'kind': 'dropdown',
                  'choices': ['Single', 'Married', 'Divorced', 'Widowed', 'Separated']}],
                [{'label': 'Nationality', 'kind': 'text'}, {'label': 'Place of Birth', 'kind': 'text'}],
                [{'label': 'Home Address', 'kind': 'text'}],
                [{'label': 'Contact Number', 'kind': 'text'}, {'label': 'Email Address', 'kind': 'text'}],
            ]},
            {'title': 'EMPLOYMENT INFORMATION', 'rows': [
                [{'label': 'Employee ID', 'kind': 'text'}, {'label': 'Position', 'kind': 'text'},
                 {'label': 'Department', 'kind': 'text'}],
                [{'label': 'Date Hired', 'kind': 'date'},
                 {'label': 'Employment Type', 'kind': 'dropdown',
                  'choices': ['Regular', 'Probationary', 'Contractual', 'Part-time', 'Intern']},
                 {'label': 'Work Location', 'kind': 'dropdown',
                  'choices': ['Head Office', 'Branch', 'Remote', 'Field']}],
            ]},
            {'title': 'EMERGENCY CONTACT', 'rows': [
                [{'label': 'Name', 'kind': 'text'}, {'label': 'Relationship', 'kind': 'text'},
                 {'label': 'Contact Number', 'kind': 'text'}],
            ]},
            {'title': 'OTHER INFORMATION', 'rows': [
                [{'label': 'Are you a PWD?', 'kind': 'yesno'},
                 {'label': 'Are you a veteran?', 'kind': 'yesno'},
                 {'label': 'Blood Type', 'kind': 'dropdown',
                  'choices': ['A', 'B', 'AB', 'O', 'Unknown']}],
                [{'label': 'Special Skills / Remarks', 'kind': 'textarea'}],
            ]},
        ],
    }


def blank_template() -> dict:
    """A small starting point for a form of the person's own."""
    return {
        'title': 'NEW FORM',
        'organization': '',
        'tagline': '',
        'instructions': 'Please complete all fields.',
        'meta': [],
        'footerNote': '',
        'signature': True,
        'fileName': 'New-Form.pdf',
        'sections': [
            {'title': 'SECTION 1', 'rows': [
                [{'label': 'Name', 'kind': 'text'}, {'label': 'Date', 'kind': 'date'}],
                [{'label': 'Comments', 'kind': 'textarea'}],
            ]},
        ],
    }


def templates() -> dict:
    return {'employee': employee_template(), 'blank': blank_template()}


def summarize(spec) -> dict:
    """What the interface says it is about to build."""
    clean = normalize(spec)
    kinds: dict[str, int] = {}
    cells = 0
    for section in clean['sections']:
        for row in section['rows']:
            for cell in row:
                kinds[cell['kind']] = kinds.get(cell['kind'], 0) + 1
                cells += 1
    # A Yes/No pair is two checkbox widgets from one cell; the signature
    # footer adds its own signature line and date field on top of the rows.
    widgets = cells + kinds.get('yesno', 0)
    if clean['signature']:
        widgets += SIGNATURE_WIDGETS
    return {'sections': len(clean['sections']), 'fields': cells,
            'widgets': widgets, 'kinds': kinds, 'title': clean['title']}


# ---------------------------------------------------------------------------
# Drawing. `insert_text` plus `get_text_length`, never `insert_textbox`: the
# latter writes the text and then reports a negative height when a box is a
# hair too short, which is not a failure you can safely retry.

def _clip(text: str, width: float, fontname: str, fontsize: float) -> str:
    if fitz.get_text_length(text, fontname=fontname, fontsize=fontsize) <= width:
        return text
    if width <= 6:
        return ''
    low, high = 0, len(text)
    while low < high:
        middle = (low + high + 1) // 2
        if fitz.get_text_length(text[:middle] + '...', fontname=fontname, fontsize=fontsize) <= width:
            low = middle
        else:
            high = middle - 1
    return (text[:low] + '...') if low else ''


def _put(page, text, x, y, width, *, fontname='helv', fontsize=8, color=INK):
    clipped = _clip(str(text or ''), max(0, width), fontname, fontsize)
    if clipped:
        page.insert_text((x, y), clipped, fontname=fontname, fontsize=fontsize, color=color)
    return clipped


def _centre(page, text, y, *, fontname='helv', fontsize=9, color=INK):
    clipped = _clip(str(text or ''), CONTENT_WIDTH, fontname, fontsize)
    if clipped:
        width = fitz.get_text_length(clipped, fontname=fontname, fontsize=fontsize)
        page.insert_text(((PAGE_WIDTH - width) / 2, y), clipped,
                         fontname=fontname, fontsize=fontsize, color=color)


def _calendar(page, rect: fitz.Rect):
    """The small calendar glyph next to a date box, drawn as page furniture."""
    x0, y0 = rect.x0 + 2, rect.y0 + (rect.height - 11) / 2
    x1, y1 = x0 + 11, y0 + 11
    try:
        page.draw_rect(fitz.Rect(x0, y0, x1, y1), color=MUTED, width=0.6)
        page.draw_line((x0, y0 + 3.2), (x1, y0 + 3.2), color=MUTED, width=0.6)
        page.draw_line((x0 + 3, y0), (x0 + 3, y0 + 1.8), color=MUTED, width=0.6)
        page.draw_line((x1 - 3, y0), (x1 - 3, y0 + 1.8), color=MUTED, width=0.6)
    except Exception:  # noqa: BLE001 - a glyph is never worth losing the form
        pass


class _Sheet:
    """One flowing layout across however many pages it needs."""

    def __init__(self, doc: fitz.Document, spec: dict, create_field: CreateField):
        self.doc, self.spec, self.create_field = doc, spec, create_field
        self.page: fitz.Page | None = None
        self.y = 0.0
        self.taken: set[str] = set()
        self.names: list[str] = []
        self.date_names: list[tuple[str, str]] = []
        self._new_page(first=True)

    def _new_page(self, first: bool = False):
        self.page = self.doc.new_page(width=PAGE_WIDTH, height=PAGE_HEIGHT)
        self.y = self._header() if first else self._continued()

    def _header(self) -> float:
        page = self.page
        top = 30.0
        if self.spec['organization']:
            # A small geometric mark so a form without a logo still has a
            # deliberate masthead rather than a gap at the left.
            try:
                shape = page.new_shape()
                shape.draw_polyline([(MARGIN, top + 22), (MARGIN + 15, top),
                                    (MARGIN + 30, top + 22), (MARGIN, top + 22)],
                                   color=NAVY, fill=NAVY, width=0.4)
                shape.draw_polyline([(MARGIN + 10, top + 22), (MARGIN + 22, top + 7),
                                    (MARGIN + 34, top + 22)], color=WHITE, fill=WHITE, width=0.4)
                shape.commit()
            except Exception:  # noqa: BLE001
                pass
            left = MARGIN + 42
            _put(page, self.spec['organization'], left, top + 14, 230,
                 fontname='hebo', fontsize=15, color=NAVY)
            if self.spec['tagline']:
                _put(page, self.spec['tagline'].upper(), left + 1, top + 24, 230,
                     fontsize=6.5, color=MUTED)
        if self.spec['meta']:
            table_w, row_h = 146.0, 15.0
            x0 = PAGE_WIDTH - MARGIN - table_w
            y0 = top
            height = row_h * len(self.spec['meta'])
            try:
                page.draw_rect(fitz.Rect(x0, y0, x0 + table_w, y0 + height),
                               color=RULE, fill=META_FILL, width=0.6)
                for index in range(1, len(self.spec['meta'])):
                    page.draw_line((x0, y0 + index * row_h), (x0 + table_w, y0 + index * row_h),
                                   color=RULE, width=0.5)
                page.draw_line((x0 + 78, y0), (x0 + 78, y0 + height), color=RULE, width=0.5)
            except Exception:  # noqa: BLE001
                pass
            for index, (label, value) in enumerate(self.spec['meta']):
                baseline = y0 + index * row_h + 10.5
                _put(page, label, x0 + 4, baseline, 72, fontsize=7, color=INK)
                _put(page, value, x0 + 82, baseline, table_w - 86, fontsize=7, color=INK)
        _centre(page, self.spec['title'], 100, fontname='hebo', fontsize=18, color=NAVY)
        if self.spec['instructions']:
            _centre(page, self.spec['instructions'], 118, fontsize=8, color=MUTED)
        return 134.0

    def _continued(self) -> float:
        _put(self.page, f"{self.spec['title']} (continued)", MARGIN, 40,
             CONTENT_WIDTH, fontname='hebo', fontsize=9, color=NAVY)
        try:
            self.page.draw_line((MARGIN, 46), (MARGIN + CONTENT_WIDTH, 46), color=RULE, width=0.6)
        except Exception:  # noqa: BLE001
            pass
        return 62.0

    def need(self, height: float):
        if self.y + height > BOTTOM:
            self._new_page()

    def field(self, rect: fitz.Rect, label: str, kind: str, **kwargs) -> str | None:
        if rect.width < 12 or rect.height < 8:
            return None
        name = form_prep.unique_name(label, self.taken)
        self.create_field(self.doc, self.page, rect, name, kind, label=label, **kwargs)
        self.taken.add(name)
        self.names.append(name)
        return name

    def _style(self) -> dict:
        return {'fill_color': FIELD_FILL, 'border_color': FIELD_BORDER,
                'border_width': 0.7, 'fontsize': 9, 'text_color': INK}

    def _cell(self, cell: dict, box: fitz.Rect):
        page = self.page
        label = cell['label']
        label_text = f'{label}:' if label else ''
        label_w = min(fitz.get_text_length(label_text, fontname='helv', fontsize=7.5),
                      box.width * 0.44)
        baseline = box.y0 + box.height / 2 + 2.6
        if label_text:
            _put(page, label_text, box.x0 + 4, baseline, label_w,
                 fontsize=7.5, color=INK)
        fx = box.x0 + 4 + label_w + (4 if label_text else 0)
        fr = box.x1 - 4
        if fr - fx < 20:
            return
        fy0, fy1 = box.y0 + 3, box.y1 - 3
        kind = cell['kind']
        style = self._style()

        if kind == 'yesno':
            half = (fr - fx) / 2
            for index, option in enumerate(('Yes', 'No')):
                gx = fx + index * half
                # The box is at least 12x12: field() refuses anything narrower
                # than 12 points, and the Yes/No pair would otherwise vanish.
                cb = fitz.Rect(gx + 2, baseline - 6, gx + 14, baseline + 6)
                self.field(cb, f'{label} {option}', 'checkbox', style=style)
                _put(page, option, gx + 17, baseline, max(0, half - 19), fontsize=7.5, color=INK)
            return
        if kind == 'checkbox':
            cb = fitz.Rect(fx + 2, baseline - 6, fx + 14, baseline + 6)
            self.field(cb, label or 'Checkbox', 'checkbox', style=style)
            if cell['text']:
                _put(page, cell['text'], fx + 17, baseline, fr - fx - 17, fontsize=7.5, color=INK)
            return
        if kind == 'date':
            date_rect = fitz.Rect(fx, fy0, fr - 16, fy1)
            hint = {'MM/DD/YYYY': 'mm/dd/yyyy', 'DD/MM/YYYY': 'dd/mm/yyyy',
                    'DD.MM.YYYY': 'dd.mm.yyyy', 'YYYY-MM-DD': 'yyyy-mm-dd'}[cell['dateFormat']]
            name = self.field(date_rect, label or 'Date', 'date',
                              date_format=cell['dateFormat'],
                              style={**style, 'placeholder': hint})
            if name:
                self.date_names.append((name, cell['dateFormat']))
            _calendar(page, fitz.Rect(fr - 15, fy0, fr, fy1))
            return
        if kind == 'dropdown':
            choices = [cell['placeholder']] + cell['choices']
            self.field(fitz.Rect(fx, fy0, fr, fy1), label or 'Choice', 'dropdown',
                       choices=choices, style=style)
            return
        self.field(fitz.Rect(fx, fy0, fr, fy1), label or 'Field', 'text',
                   style={**style, 'multiline': kind == 'textarea'})

    def section(self, index: int, section: dict):
        bar_h = 18.0
        self.need(bar_h + 26)
        try:
            self.page.draw_rect(fitz.Rect(MARGIN, self.y, MARGIN + CONTENT_WIDTH, self.y + bar_h),
                                color=None, fill=NAVY)
        except Exception:  # noqa: BLE001
            pass
        _put(self.page, f'{index}. {section["title"]}', MARGIN + 6, self.y + 12.4,
             CONTENT_WIDTH - 12, fontname='hebo', fontsize=8.5, color=WHITE)
        self.y += bar_h
        for row in section['rows']:
            height = 38.0 if any(cell['kind'] == 'textarea' for cell in row) else 24.0
            self.need(height)
            row_box = fitz.Rect(MARGIN, self.y, MARGIN + CONTENT_WIDTH, self.y + height)
            try:
                self.page.draw_rect(row_box, color=RULE, width=0.5)
            except Exception:  # noqa: BLE001
                pass
            spans = [cell['span'] for cell in row]
            total = sum(spans)
            unit = CONTENT_WIDTH / total
            x = MARGIN
            for position, cell in enumerate(row):
                width = unit * cell['span']
                if position:
                    try:
                        self.page.draw_line((x, self.y), (x, self.y + height), color=RULE, width=0.5)
                    except Exception:  # noqa: BLE001
                        pass
                self._cell(cell, fitz.Rect(x, self.y, x + width, self.y + height))
                x += width
            self.y += height
        self.y += 9

    def footer(self):
        if self.spec['footerNote']:
            self.need(20)
            _put(self.page, self.spec['footerNote'], MARGIN, self.y + 10,
                 CONTENT_WIDTH, fontsize=8, color=INK)
            self.y += 20
        if not self.spec['signature']:
            return
        self.need(52)
        top = self.y + 8
        style = self._style()
        left = fitz.Rect(MARGIN, top, MARGIN + 200, top + 18)
        right = fitz.Rect(PAGE_WIDTH - MARGIN - 170, top, PAGE_WIDTH - MARGIN - 16, top + 18)
        self.field(left, 'Employee Signature', 'text', style=style)
        date_name = self.field(fitz.Rect(right.x0, right.y0, right.x1 - 16, right.y1),
                               'Date Signed', 'date', date_format='MM/DD/YYYY',
                               style={**style, 'placeholder': 'mm/dd/yyyy'})
        if date_name:
            self.date_names.append((date_name, 'MM/DD/YYYY'))
        _calendar(self.page, fitz.Rect(right.x1 - 15, right.y0, right.x1, right.y1))
        try:
            self.page.draw_line((MARGIN, top + 21), (MARGIN + 200, top + 21), color=RULE, width=0.7)
            self.page.draw_line((right.x0, top + 21), (right.x1, top + 21), color=RULE, width=0.7)
        except Exception:  # noqa: BLE001
            pass
        _put(self.page, 'Employee Signature', MARGIN + 46, top + 32, 160, fontsize=7, color=INK)
        _put(self.page, 'Date', right.x0 + 72, top + 32, 80, fontsize=7, color=INK)


def build(spec, create_field: CreateField) -> tuple[bytes, dict]:
    """Make the PDF. Returns `(bytes, report)` with an honest field count.

    `create_field` is the engine's own widget builder, passed in so this module
    never has to import the engine and a field made here cannot drift from one
    made by hand in the Forms view.
    """
    clean = normalize(spec)
    with fitz.open() as doc:
        sheet = _Sheet(doc, clean, create_field)
        for index, section in enumerate(clean['sections'], 1):
            sheet.section(index, section)
        sheet.footer()
        for name, date_format in sheet.date_names:
            form_prep.attach_date_actions(doc, name, date_format)
        form_prep.ensure_acroform(doc)
        data = doc.tobytes(deflate=True, garbage=3)
    report = summarize(clean)
    report['widgetsCreated'] = len(sheet.names)
    report['pages'] = len(fitz.open(stream=data, filetype='pdf'))
    return data, report


def safe_file_name(spec) -> str:
    """A .pdf name for the document created in the workspace.

    The name may already end in `.pdf`; keep that extension instead of stacking
    a second one on top after the cleaner strips the dot.
    """
    raw = _text(spec.get('fileName') or spec.get('title') or 'Fillable Form', 80).strip()
    if raw.lower().endswith('.pdf'):
        raw = raw[:-4]
    stem = re.sub(r'[^A-Za-z0-9 _-]+', '', raw).strip() or 'Fillable Form'
    return stem[:70].strip() + '.pdf'
