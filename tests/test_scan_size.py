"""Edits on a scan come out the size of the scanned letters.

A word changed on a scanned page must look like the words around it. These
tests build scans at known sizes, then check three things: the size KADOMA
offers for a line or a dragged box matches the printed size; nearby lines share
one size; and after an edit the new letters measure the same height and stand
on the same baseline as the scanned letters on either side.
"""
import pymupdf as fitz
import pytest

from app import scan_metrics
from app.engine import Engine, PDFError, find_tesseract

LINE = 'Invoice total 4,815.00 due by Friday'


def scan(lines, font='helv', dpi=200):
    """A picture-only scan of `lines` [(text, size), ...]; returns (bytes, boxes)."""
    with fitz.open() as source:
        page = source.new_page(width=595, height=842)
        y, boxes = 90, []
        for text, size in lines:
            page.insert_text((72, y), text, fontsize=size, fontname=font, color=(.08, .08, .08))
            width = fitz.get_text_length(text, font, size)
            boxes.append(fitz.Rect(70, y - size, 72 + width + 2, y + size * .3))
            y += size * 2.4
        png = page.get_pixmap(dpi=dpi, colorspace=fitz.csGRAY).tobytes('png')
    with fitz.open() as out:
        sheet = out.new_page(width=595, height=842)
        sheet.insert_image(sheet.rect, stream=png)
        return out.tobytes(), boxes


def ink_of(data: bytes, box: fitz.Rect) -> scan_metrics.Ink:
    with fitz.open(stream=data, filetype='pdf') as doc:
        return scan_metrics.measure(doc[0], box)


# ------------------------------------------------------------- measurement

@pytest.mark.parametrize('size', [8, 10, 11, 12, 14, 18, 24, 36])
def test_the_printed_size_is_read_off_the_ink(size):
    data, boxes = scan([(LINE, size)])
    measured = scan_metrics.size_for(ink_of(data, boxes[0]), 'sans-serif')
    assert measured == pytest.approx(size, rel=.03)


def test_a_loose_box_still_reads_the_line_not_its_neighbours():
    data, boxes = scan([(LINE, 11), (LINE, 11), (LINE, 11)])
    middle = boxes[1]
    # Dragged generously, catching slivers of the lines above and below.
    loose = fitz.Rect(middle.x0 - 6, middle.y0 - 8, middle.x1 + 20, middle.y1 + 8)
    assert scan_metrics.size_for(ink_of(data, loose), 'sans-serif') == pytest.approx(11, rel=.04)


def test_numbers_alone_are_sized_from_their_height():
    data, boxes = scan([('4,815.00', 12)])
    ink = ink_of(data, boxes[0])
    assert ink.single is True
    assert scan_metrics.size_for(ink, 'sans-serif') == pytest.approx(12, rel=.04)


def test_a_line_with_no_tall_letters_uses_the_x_height_when_the_words_are_known():
    data, boxes = scan([('summer is near', 12)])
    ink = ink_of(data, boxes[0])
    assert ink.single is True
    assert scan_metrics.size_for(ink, 'sans-serif', text='summer is near') == pytest.approx(12, rel=.05)


def test_blank_paper_has_no_size():
    data, _ = scan([])
    assert ink_of(data, fitz.Rect(100, 300, 400, 340)) is None


def test_sizes_measured_close_together_become_one_size():
    assert scan_metrics.uniform([10.9, 11.1, 11.0, None, 14.1]) == [11.0, 11.0, 11.0, None, 14.0]


def test_distinct_printed_sizes_stay_distinct():
    # 10 and 11 pt sit 10% apart, well clear of measurement noise.
    assert scan_metrics.uniform([10.0, 11.0, 12.0]) == [10.0, 11.0, 12.0]


def test_the_replacement_font_is_measured_not_assumed():
    model = scan_metrics.font_model('sans-serif')
    # Helvetica-like tall letters are about .72 em and the x-height about .52.
    assert .68 < model.height < .76
    assert .48 < model.xheight < .58


# ----------------------------------------------- dragging over a picture

def test_a_box_dragged_over_a_picture_scan_offers_the_printed_size():
    data, boxes = scan([(LINE, 14)])
    engine = Engine()
    ident = engine.load(data, 'scan.pdf')['id']
    result = engine.scan_size(ident, 0, list(boxes[0]))
    assert result['sizes']['sans-serif'] == pytest.approx(14, abs=.5)
    # Half points, as the size field shows them.
    assert all(v * 2 == int(v * 2) for v in result['sizes'].values())


def test_a_box_over_empty_paper_offers_no_size():
    data, _ = scan([(LINE, 14)])
    engine = Engine()
    ident = engine.load(data, 'scan.pdf')['id']
    assert engine.scan_size(ident, 0, [100, 500, 400, 540]) == {'sizes': None}


def test_the_scan_size_endpoint(client):
    data, boxes = scan([(LINE, 12)])
    ident = client.post('/api/documents/upload', files={'file': ('s.pdf', data, 'application/pdf')}).json()['id']
    response = client.get(f'/api/documents/{ident}/scan-size',
                          params={'page': 0, 'rect': str(list(boxes[0]))})
    assert response.status_code == 200
    assert response.json()['sizes']['sans-serif'] == pytest.approx(12, abs=.5)
    bad = client.get(f'/api/documents/{ident}/scan-size', params={'page': 0, 'rect': 'nope'})
    assert bad.status_code == 422
    assert 'Select an area' in bad.json()['detail']


# -------------------------------------------------- the edit itself

def replaced(data: bytes, box: fitz.Rect, text: str, size: float, **extra) -> bytes:
    engine = Engine()
    ident = engine.load(data, 'scan.pdf')['id']
    engine.operation(ident, {'action': 'replace_text', 'page': 0, 'rect': list(box), 'text': text,
                             'size': size, 'family': 'sans-serif', 'color': '#141414', **extra})
    return engine.export(ident, 'pdf')[0]


def test_an_edit_matches_the_height_and_baseline_of_the_scanned_line():
    data, boxes = scan([(LINE, 12), (LINE, 12)])
    line = boxes[0]
    offered = scan_metrics.size_for(ink_of(data, line), 'sans-serif')
    # "4,815.00" in the first line, replaced by "9,999.00" at the offered size.
    start = line.x0 + 2 + fitz.get_text_length('Invoice total ', 'helv', 12)
    word = fitz.Rect(start - 1, line.y0, start + fitz.get_text_length('4,815.00', 'helv', 12) + 1, line.y1)
    old_word, rest = ink_of(data, word), ink_of(data, boxes[1])
    after = replaced(data, word, '9,999.00', round(offered * 2) / 2, expand=False)
    new_word = ink_of(after, word + (-2, -3, 6, 3))
    # Digits against digits: the new number is as tall as the old one...
    assert new_word.height == pytest.approx(old_word.height, rel=.04)
    # ...stands on the same baseline as the words left either side of it...
    assert new_word.baseline == pytest.approx(old_word.baseline, abs=.5)
    # ...and starts where the old number started.
    assert new_word.left == pytest.approx(old_word.left, abs=.7)
    # The other line, untouched, measures as it did.
    assert ink_of(after, boxes[1]).height == pytest.approx(rest.height, rel=.01)


def test_a_sloppy_box_still_puts_the_words_on_the_line():
    data, boxes = scan([(LINE, 12)])
    original = ink_of(data, boxes[0])
    # Drawn too low and starting in the margin: the words still stand on the
    # scanned baseline and start where the old ink started.
    sloppy = fitz.Rect(boxes[0].x0 - 15, boxes[0].y0 + 3, boxes[0].x1, boxes[0].y1 + 6)
    after = replaced(data, sloppy, 'Invoice total 1,000.00 due by Monday', 12)
    edited = ink_of(after, boxes[0] + (-15, -4, 0, 6))
    assert edited.baseline == pytest.approx(original.baseline, abs=.5)
    assert edited.left == pytest.approx(original.left, abs=.7)


def test_a_scan_edit_is_never_shrunk_to_fit():
    data, boxes = scan([(LINE, 12)])
    engine = Engine()
    ident = engine.load(data, 'scan.pdf')['id']
    # Nowhere to grow: the box may not expand, and the text is far too long.
    with pytest.raises(PDFError, match='size of the scanned letters'):
        engine.operation(ident, {'action': 'replace_text', 'page': 0, 'rect': list(boxes[0]),
                                 'text': LINE + ' and a great deal more text besides', 'size': 12,
                                 'family': 'sans-serif', 'expand': False})


def test_the_old_ink_is_gone_after_a_loose_box_clips_the_letters():
    data, boxes = scan([(LINE, 14)])
    # The box cuts through the middle of the capitals.
    clipped = fitz.Rect(boxes[0].x0, boxes[0].y0 + 6, boxes[0].x1, boxes[0].y1)
    after = replaced(data, clipped, '', 14, expand=False)
    assert ink_of(after, boxes[0]) is None


def test_text_pages_are_left_exactly_as_before():
    """Not a scan: the size sent is used, and long text may still shrink."""
    with fitz.open() as doc:
        page = doc.new_page()
        page.insert_text((72, 100), 'Typed text', fontsize=12)
        data = doc.tobytes()
    engine = Engine()
    ident = engine.load(data, 'typed.pdf')['id']
    run = engine.content(ident, 0)['runs'][0]
    assert 'scan' not in run
    assert run['size'] == 12


# --------------------------------------------------------------- OCR

needs_ocr = pytest.mark.skipif(not find_tesseract(), reason='Tesseract is an optional external engine')


@needs_ocr
def test_lines_on_an_ocr_page_offer_the_printed_size_not_tesseracts():
    sizes = [10, 12, 12, 12, 18]
    data, _ = scan([(LINE, s) for s in sizes])
    engine = Engine()
    ident = engine.load(data, 'scan.pdf')['id']
    engine.ocr(ident, [0], 'eng')
    runs = sorted((r for r in engine.content(ident, 0)['runs'] if r.get('scan')), key=lambda r: r['rect'][1])
    # Tesseract itself says about 10.7 for 12 pt; the ink says 12.
    by_line: dict[int, float] = {}
    for run in runs:
        by_line.setdefault(round(run['rect'][3]), run['size'])
    offered = [by_line[k] for k in sorted(by_line)]
    assert offered == pytest.approx(sizes, abs=.5)
    # The three 12 pt lines get one size, not three.
    assert len({offered[1], offered[2], offered[3]}) == 1


@needs_ocr
def test_an_ocr_line_offers_a_size_for_each_family():
    data, _ = scan([(LINE, 12)])
    engine = Engine()
    ident = engine.load(data, 'scan.pdf')['id']
    engine.ocr(ident, [0], 'eng')
    run = next(r for r in engine.content(ident, 0)['runs'] if r.get('scan'))
    assert set(run['scanSizes']) == {'sans-serif', 'serif', 'monospace'}
    assert run['size'] == run['scanSizes'][run['family']]


@needs_ocr
def test_replacing_an_ocr_line_keeps_the_scanned_size():
    data, _ = scan([(LINE, 12), (LINE, 12)])
    engine = Engine()
    ident = engine.load(data, 'scan.pdf')['id']
    engine.ocr(ident, [0], 'eng')
    before = engine.export(ident, 'pdf')[0]
    runs = sorted((r for r in engine.content(ident, 0)['runs'] if r.get('scan')), key=lambda r: r['rect'][1])
    first, second = runs[0], runs[-1]
    reference = ink_of(before, fitz.Rect(second['rect']))
    engine.operation(ident, {'action': 'replace_text', 'page': 0, 'rect': first['rect'],
                             'text': first['text'].replace('4,815.00', '9,999.00'),
                             'size': first['size'], 'family': first['family'], 'color': '#141414'})
    after = engine.export(ident, 'pdf')[0]
    edited = ink_of(after, fitz.Rect(first['rect']))
    assert edited.height == pytest.approx(reference.height, rel=.05)


@pytest.mark.parametrize('first', ['Amount due 4,815.00', 'Hours billed 4,815', 'Total 4,815.00', 'Invoice 4,815.00'])
def test_the_new_words_start_where_the_old_ones_did_whatever_the_first_letter(first):
    # An H has a gap before its stem and an A almost none; placing every line
    # as if it began with H put an A-line about a point too far left.
    data, boxes = scan([(first, 13)])
    original = ink_of(data, boxes[0])
    after = replaced(data, boxes[0], first.replace('4,815', '9,999'), 13)
    edited = ink_of(after, boxes[0] + (-4, -3, 8, 3))
    assert edited.left == pytest.approx(original.left, abs=.4)
