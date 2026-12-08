"""Review markup: the commenting tools a reviewer reaches for.

Text markup (underline, strikethrough, squiggly), freehand ink, shapes
(rectangle, ellipse, line, arrow), text-box notes, and a comment thread on any
annotation: replies and a review status (Accepted, Rejected, Cancelled,
Completed).

Everything here is a standard PDF annotation, written the way other readers
expect to find it, so markup made in KADOMA shows up in Acrobat, Chrome and
Preview, and markup made there is listed here:

* text markup carries QuadPoints around the words it covers, not one box over
  the area that was dragged;
* a reply is a Text annotation with /IRT pointing at its parent and /RT /R;
* a status is a reply with /State and /StateModel /Review, which is how Acrobat
  records "Set status" — the history is kept, the newest entry wins.

The functions take a page or a document and a payload from the interface, and
raise PDFError with a sentence a person can act on. History, locking and
permissions belong to the engine, which calls these inside one edit.
"""
from __future__ import annotations

import datetime as _dt
import math
from typing import Any

import pymupdf as fitz

from .errors import PDFError

TEXT_MARKUP = ('underline', 'strikeout', 'squiggly', 'highlight')
SHAPES = ('rectangle', 'ellipse', 'line', 'arrow')
STATUSES = ('Accepted', 'Rejected', 'Cancelled', 'Completed', 'None')
MAX_STROKES = 200
MAX_POINTS = 20000
DEFAULT_COLORS = {'underline': '#2a7de1', 'strikeout': '#d83b3b', 'squiggly': '#1f9d55',
                  'highlight': '#f5ce58', 'ink': '#d83b3b', 'shape': '#d83b3b', 'textbox': '#292b3d'}
# Types listed in the comments panel. Widgets are form fields and Popups are
# the windows of other annotations; neither is a comment of its own.
SKIPPED_TYPES = {'Widget', 'Popup', 'Link'}


# ------------------------------------------------------------------ values
def _number(value: Any, low: float, high: float, label: str) -> float:
    try:
        n = float(value)
    except (TypeError, ValueError):
        raise PDFError(f"{label} must be a number.")
    if not math.isfinite(n) or not low <= n <= high:
        raise PDFError(f"{label} must be between {low:g} and {high:g}.")
    return n


def _color(value: Any, fallback: str) -> tuple[float, float, float]:
    value = fallback if value in (None, '') else value
    if not isinstance(value, str) or len(value) != 7 or value[0] != '#':
        raise PDFError("Choose a valid six-digit color.")
    try:
        return tuple(int(value[i:i + 2], 16) / 255 for i in (1, 3, 5))
    except ValueError:
        raise PDFError("Choose a valid six-digit color.")


def author(payload: dict) -> str:
    raw = payload.get('author')
    if raw is None:
        return 'Me'
    if not isinstance(raw, str) or len(raw.strip()) > 64 or any(ord(c) < 32 for c in raw):
        raise PDFError("An author name must be 64 characters or fewer.")
    return raw.strip() or 'Me'


def _text(payload: dict, *, required: bool, limit: int = 3000, label: str = 'comment') -> str:
    text = payload.get('text', '')
    if text is None:
        text = ''
    if not isinstance(text, str) or len(text) > limit:
        raise PDFError(f"Write a {label} of up to {limit:,} characters.")
    if required and not text.strip():
        raise PDFError(f"Write a {label} first.")
    return text


def _opacity(payload: dict, default: float = 1.0) -> float:
    return _number(payload.get('opacity', default), .1, 1, 'Opacity')


def _rect(page: fitz.Page, value: Any, minimum: float = 1) -> fitz.Rect:
    """A box in displayed-page coordinates, returned in unrotated PDF space."""
    if not isinstance(value, (list, tuple)) or len(value) != 4:
        raise PDFError("Select an area on the page first.")
    rect = fitz.Rect([_number(x, -100000, 100000, 'Position') for x in value]).normalize() & page.rect
    if rect.is_empty or rect.width < minimum or rect.height < minimum:
        raise PDFError("Draw a larger area inside the page.")
    return rect * page.derotation_matrix


def _point(page: fitz.Page, value: Any) -> fitz.Point:
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        raise PDFError("A point needs an x and a y position.")
    x = _number(value[0], 0, page.rect.width, 'Horizontal position')
    y = _number(value[1], 0, page.rect.height, 'Vertical position')
    return fitz.Point(x, y) * page.derotation_matrix


def _stamp(annot: fitz.Annot, author: str, subject: str) -> None:
    annot.set_info(title=author, subject=subject)


# ------------------------------------------------------------ text markup
def text_quads(page: fitz.Page, rect: fitz.Rect) -> list[fitz.Quad]:
    """The words under a dragged box, merged into one quad per line.

    A reviewer drags roughly across a sentence; the underline belongs under the
    words, not along the bottom of whatever box the pointer happened to draw.
    A word counts when most of its height and its centre lie in the box.
    """
    lines: dict[tuple[int, int], fitz.Rect] = {}
    for x0, y0, x1, y1, _word, block, line, _n in page.get_text('words'):
        word = fitz.Rect(x0, y0, x1, y1)
        overlap = word & rect
        if overlap.is_empty or word.height <= 0:
            continue
        centre = fitz.Point((x0 + x1) / 2, (y0 + y1) / 2)
        if overlap.height < .5 * word.height or not rect.contains(centre):
            continue
        key = (block, line)
        lines[key] = lines[key] | word if key in lines else word
    return [r.quad for r in sorted(lines.values(), key=lambda r: (round(r.y0), r.x0))]


def add_text_markup(page: fitz.Page, payload: dict) -> dict:
    kind = payload.get('kind')
    if kind not in TEXT_MARKUP:
        raise PDFError("Choose underline, strikethrough, squiggly or highlight.")
    rect = _rect(page, payload.get('rect'))
    quads = text_quads(page, rect)
    snapped = bool(quads)
    # A scan or a drawing has no words. A highlight over an area is still
    # useful there; a strikethrough through nothing is not, so the other kinds
    # say so instead of drawing a line across empty paper.
    if not quads:
        if kind != 'highlight':
            raise PDFError("There is no text under that area. Drag across the words, "
                           "or run OCR first if this page is a scan.")
        quads = [rect.quad]
    adder = {'underline': page.add_underline_annot, 'strikeout': page.add_strikeout_annot,
             'squiggly': page.add_squiggly_annot, 'highlight': page.add_highlight_annot}[kind]
    annot = adder(quads=quads)
    annot.set_colors(stroke=_color(payload.get('color'), DEFAULT_COLORS[kind]))
    annot.set_opacity(_opacity(payload, .5 if kind == 'highlight' else 1))
    note = _text(payload, required=False)
    if note.strip():
        annot.set_info(content=note)
    _stamp(annot, author(payload), {'strikeout': 'Strikethrough'}.get(kind, kind.title()))
    annot.update()
    return {'xref': annot.xref, 'lines': len(quads), 'snapped': snapped}


# ------------------------------------------------------------------- ink
def add_ink(page: fitz.Page, payload: dict) -> dict:
    strokes = payload.get('strokes')
    if not isinstance(strokes, list) or not strokes:
        raise PDFError("Draw on the page first.")
    if len(strokes) > MAX_STROKES:
        raise PDFError(f"A drawing can have at most {MAX_STROKES} strokes.")
    total, paths = 0, []
    for stroke in strokes:
        if not isinstance(stroke, list):
            raise PDFError("A stroke must be a list of points.")
        total += len(stroke)
        if total > MAX_POINTS:
            raise PDFError("That drawing is too detailed. Draw it in several parts.")
        points = [_point(page, p) for p in stroke]
        if len(points) == 1:
            points.append(points[0] + (.5, .5))
        paths.append([(p.x, p.y) for p in points])
    if not paths:
        raise PDFError("Draw on the page first.")
    annot = page.add_ink_annot(paths)
    annot.set_border(width=_number(payload.get('width', 2), .5, 24, 'Line width'))
    annot.set_colors(stroke=_color(payload.get('color'), DEFAULT_COLORS['ink']))
    annot.set_opacity(_opacity(payload))
    _stamp(annot, author(payload), 'Pencil')
    annot.update()
    return {'xref': annot.xref, 'strokes': len(paths)}


# ---------------------------------------------------------------- shapes
def add_shape(page: fitz.Page, payload: dict) -> dict:
    kind = payload.get('kind')
    if kind not in SHAPES:
        raise PDFError("Choose a rectangle, ellipse, line or arrow.")
    stroke = _color(payload.get('color'), DEFAULT_COLORS['shape'])
    width = _number(payload.get('width', 2), .5, 24, 'Line width')
    if kind in ('line', 'arrow'):
        start, end = _point(page, payload.get('start')), _point(page, payload.get('end'))
        if abs(start - end) < 3:
            raise PDFError("Drag a longer line.")
        annot = page.add_line_annot(start, end)
        if kind == 'arrow':
            annot.set_line_ends(fitz.PDF_ANNOT_LE_NONE, fitz.PDF_ANNOT_LE_OPEN_ARROW)
    else:
        rect = _rect(page, payload.get('rect'), minimum=3)
        annot = (page.add_rect_annot if kind == 'rectangle' else page.add_circle_annot)(rect)
    fill = payload.get('fill')
    fill_color = _color(fill, '#ffffff') if fill not in (None, '', False) and kind not in ('line', 'arrow') else None
    annot.set_border(width=width)
    annot.set_colors(stroke=stroke, fill=fill_color)
    annot.set_opacity(_opacity(payload))
    note = _text(payload, required=False)
    if note.strip():
        annot.set_info(content=note)
    _stamp(annot, author(payload), {'rectangle': 'Rectangle', 'ellipse': 'Oval',
                                     'line': 'Line', 'arrow': 'Arrow'}[kind])
    annot.update()
    return {'xref': annot.xref}


# --------------------------------------------------------------- text box
def add_textbox(page: fitz.Page, payload: dict) -> dict:
    rect = _rect(page, payload.get('rect'), minimum=8)
    text = _text(payload, required=True, label='note')
    size = _number(payload.get('size', 12), 6, 72, 'Font size')
    text_color = _color(payload.get('color'), DEFAULT_COLORS['textbox'])
    fill = payload.get('fill', '#fff8d6')
    fill_color = _color(fill, '#fff8d6') if fill not in (None, '', False) else None
    border = _number(payload.get('border', 1), 0, 12, 'Border width')
    # The border takes the text colour; PyMuPDF only accepts a separate border
    # colour for rich-text boxes, which other readers draw less reliably.
    annot = page.add_freetext_annot(rect, text, fontsize=size, fontname='Helv', text_color=text_color,
                                    fill_color=fill_color, border_width=border, rotate=page.rotation)
    _stamp(annot, author(payload), 'Text box')
    annot.update()
    return {'xref': annot.xref}


# ------------------------------------------------------- comment threads
def _find(doc: fitz.Document, xref: Any) -> tuple[fitz.Page, fitz.Annot]:
    if not isinstance(xref, int) or isinstance(xref, bool):
        raise PDFError("Choose a comment first.")
    for page in doc:
        for annot in page.annots() or []:
            if annot.xref == xref:
                return page, annot
    raise PDFError("This comment no longer exists.", 404)


def _child(page: fitz.Page, parent: fitz.Annot, text: str, author: str) -> fitz.Annot:
    """A reply in the shape Acrobat writes one: a Text annotation that points at
    its parent, sits over the parent's corner and is not drawn on the page."""
    corner = fitz.Point(parent.rect.x0, parent.rect.y0)
    reply = page.add_text_annot(corner, text, icon='Comment')
    reply.set_info(title=author, subject='Reply')
    reply.set_irt_xref(parent.xref)
    page.parent.xref_set_key(reply.xref, 'RT', '/R')
    reply.set_flags(fitz.PDF_ANNOT_IS_HIDDEN | fitz.PDF_ANNOT_IS_PRINT)
    reply.update()
    return reply


def reply(doc: fitz.Document, payload: dict) -> dict:
    page, parent = _find(doc, payload.get('xref'))
    child = _child(page, parent, _text(payload, required=True, label='reply'), author(payload))
    return {'xref': child.xref, 'parent': parent.xref}


def set_status(doc: fitz.Document, payload: dict) -> dict:
    status = payload.get('status')
    if status not in STATUSES:
        raise PDFError("Choose Accepted, Rejected, Cancelled, Completed or None.")
    page, parent = _find(doc, payload.get('xref'))
    who = author(payload)
    entry = _child(page, parent, f"{who} set the status to {status}", who)
    doc.xref_set_key(entry.xref, 'State', fitz.get_pdf_str(status))
    doc.xref_set_key(entry.xref, 'StateModel', fitz.get_pdf_str('Review'))
    return {'xref': entry.xref, 'status': status}


def edit(doc: fitz.Document, payload: dict) -> dict:
    """Change the words or the colour of an existing comment."""
    page, annot = _find(doc, payload.get('xref'))
    changed = False
    if 'text' in payload:
        text = _text(payload, required=annot.type[1] == 'FreeText', label='note')
        # For a text box the words are also its appearance; update() below
        # redraws it from /Contents with the box's own font and colour.
        annot.set_info(content=text)
        changed = True
    if 'color' in payload:
        annot.set_colors(stroke=_color(payload.get('color'), '#292b3d'))
        changed = True
    if not changed:
        raise PDFError("Nothing to change.")
    annot.update()
    return {'xref': annot.xref}


def delete(doc: fitz.Document, payload: dict) -> dict:
    """Remove a comment together with its replies and status history."""
    page, annot = _find(doc, payload.get('xref'))
    doomed = {annot.xref}
    grew = True
    while grew:  # replies to replies
        grew = False
        for p in doc:
            for a in p.annots() or []:
                if a.irt_xref in doomed and a.xref not in doomed:
                    doomed.add(a.xref)
                    grew = True
    def remaining() -> list[tuple[fitz.Page, int]]:
        return [(p, a.xref) for p in doc for a in p.annots() or [] if a.xref in doomed]
    before = len(remaining())
    # MuPDF removes an annotation's replies along with it, so each pass looks
    # again at what is still there rather than trusting a list made earlier.
    left = remaining()
    while left:
        p, xref = left[0]
        p.delete_annot(p.load_annot(xref))
        left = remaining()
    return {'removed': before}


# ----------------------------------------------------------------- listing
def _date(raw: str | None) -> str | None:
    """PDF dates (D:20261208094500+02'00') as ISO 8601, or None."""
    if not raw:
        return None
    s = raw[2:] if raw.startswith('D:') else raw
    try:
        stamp = _dt.datetime.strptime(s[:14].ljust(14, '0'), '%Y%m%d%H%M%S')
    except ValueError:
        return None
    rest = s[14:].replace("'", '')
    if rest[:1] in ('+', '-') and len(rest) >= 5:
        sign = 1 if rest[0] == '+' else -1
        stamp = stamp.replace(tzinfo=_dt.timezone(sign * _dt.timedelta(hours=int(rest[1:3]), minutes=int(rest[3:5]))))
    elif rest[:1] == 'Z':
        stamp = stamp.replace(tzinfo=_dt.timezone.utc)
    return stamp.isoformat()


def _key(doc: fitz.Document, xref: int, key: str) -> str | None:
    kind, value = doc.xref_get_key(xref, key)
    if kind in ('null', None):
        return None
    if kind == 'string':
        return value
    return value.lstrip('/')


def list_comments(doc: fitz.Document) -> dict:
    """Every comment in the document as threads: each top-level annotation with
    its replies in date order and its current review status."""
    items: dict[int, dict] = {}
    order: list[int] = []
    for page in doc:
        for annot in page.annots() or []:
            kind = annot.type[1]
            if kind in SKIPPED_TYPES:
                continue
            info = annot.info
            entry = {'xref': annot.xref, 'page': page.number, 'type': kind,
                     'subject': info.get('subject') or kind, 'author': info.get('title') or 'Unknown',
                     'content': info.get('content') or '',
                     'modified': _date(info.get('modDate') or info.get('creationDate')),
                     'color': '#%02x%02x%02x' % tuple(round(c * 255) for c in (annot.colors.get('stroke') or (0, 0, 0))[:3]),
                     'rect': [round(v, 3) for v in annot.rect * page.rotation_matrix],
                     'parent': annot.irt_xref or None,
                     'state': _key(doc, annot.xref, 'State'),
                     'stateModel': _key(doc, annot.xref, 'StateModel'),
                     'replies': []}
            if entry['color'] == '#000000' and not annot.colors.get('stroke'):
                entry['color'] = None
            items[annot.xref] = entry
            order.append(annot.xref)
    threads = []
    for xref in order:
        entry = items[xref]
        parent = items.get(entry['parent']) if entry['parent'] else None
        # Walk up to the top of the thread: a reply to a reply is still part
        # of the same conversation.
        seen = {xref}
        while parent and parent['parent'] and parent['parent'] in items and parent['parent'] not in seen:
            seen.add(parent['xref'])
            parent = items[parent['parent']]
        if parent:
            parent['replies'].append(entry)
        else:
            threads.append(entry)
    for thread in threads:
        thread['replies'].sort(key=lambda r: r['modified'] or '')
        reviews = [r for r in thread['replies'] if r['state'] and (r['stateModel'] or 'Review') == 'Review']
        thread['status'] = reviews[-1]['state'] if reviews else None
        thread['replies'] = [r for r in thread['replies'] if not r['state']]
        for r in thread['replies']:
            r.pop('replies', None)
    authors = sorted({t['author'] for t in threads} | {r['author'] for t in threads for r in t['replies']})
    return {'threads': threads, 'count': len(threads), 'authors': authors}
