"""Long jobs must not freeze the rest of the application.

Every engine call is serialised on one lock, because PyMuPDF is not safe to
run on two threads at once. That is correct, but it meant a job that spends
most of its time *outside* MuPDF — Tesseract recognising a page, LibreOffice
converting a .docx, a 400-page Word export — held the lock the whole time, and
every page render, search and click on another document waited behind it. The
window looked hung for as long as the job ran.

These tests run a slow job on one thread and time an ordinary page render on
another. They are about the lock, not about the speed of any one job.
"""
from io import BytesIO
import threading
import time

import pymupdf as fitz
import pytest
from PIL import Image, ImageDraw, ImageFont

from app import engine as engine_module
from app.engine import Engine, PDFError

SLOW = 1.5        # seconds a stubbed external program takes
RESPONSIVE = 0.6  # a render must finish well inside that


@pytest.fixture
def engine():
    return Engine()


def scanned_page() -> bytes:
    im = Image.new('RGB', (1600, 650), 'white')
    draw = ImageDraw.Draw(im)
    draw.text((90, 100), 'INVOICE 2038', font=ImageFont.load_default(size=90), fill='black')
    out = BytesIO()
    im.save(out, 'PNG')
    return out.getvalue()


def text_pdf(pages: int) -> bytes:
    with fitz.open() as doc:
        for number in range(pages):
            page = doc.new_page()
            for line in range(30):
                page.insert_text((50, 50 + line * 20), f'Line {line} of page {number} with some ordinary words')
        return doc.tobytes()


def run_in_background(job):
    outcome = {}

    def target():
        try:
            outcome['value'] = job()
        except Exception as exc:  # noqa: BLE001 - the test inspects it
            outcome['error'] = exc
    thread = threading.Thread(target=target)
    thread.start()
    return thread, outcome


def timed_render(engine, ident) -> float:
    started = time.monotonic()
    engine.render(ident, 0, .5)
    return time.monotonic() - started


@pytest.fixture
def slow_tesseract(monkeypatch):
    """Tesseract that takes SLOW seconds and returns a real one-page PDF."""
    import pytesseract
    monkeypatch.setattr(engine_module, 'find_tesseract', lambda: 'tesseract')

    def recognise(image, extension='pdf', lang='eng', timeout=0):
        time.sleep(SLOW)
        with fitz.open() as doc:
            doc.new_page(width=image.width * 72 / 200, height=image.height * 72 / 200).insert_text((20, 40), 'RECOGNISED')
            return doc.tobytes()
    monkeypatch.setattr(pytesseract, 'image_to_pdf_or_hocr', recognise)


def test_a_page_renders_while_ocr_is_running(engine, slow_tesseract):
    scan = engine.load(scanned_page(), 'scan.png')['id']
    other = engine.load(text_pdf(2), 'other.pdf')['id']
    thread, outcome = run_in_background(lambda: engine.ocr(scan, [0], 'eng'))
    time.sleep(.2)
    took = timed_render(engine, other)
    thread.join()
    assert 'error' not in outcome, outcome.get('error')
    assert took < RESPONSIVE, f'a render waited {took:.2f}s behind OCR'
    assert engine.search(scan, 'RECOGNISED'), 'the OCR result was not applied'


def test_ocr_does_not_overwrite_an_edit_made_while_it_ran(engine, slow_tesseract):
    """Recognition runs on a snapshot. If the document changed in the meantime,
    applying the result would silently throw that change away, so it is refused."""
    ident = engine.load(scanned_page(), 'scan.png')['id']
    thread, outcome = run_in_background(lambda: engine.ocr(ident, [0], 'eng'))
    time.sleep(.2)
    engine.operation(ident, {'action': 'add_text', 'page': 0, 'rect': [40, 700, 400, 740],
                             'text': 'EDITED DURING OCR', 'size': 14})
    thread.join()
    assert isinstance(outcome.get('error'), PDFError)
    assert outcome['error'].status == 409
    assert engine.search(ident, 'EDITED DURING OCR'), 'the edit made during OCR was lost'


def test_a_page_renders_while_an_office_file_is_converted(engine, monkeypatch):
    other = engine.load(text_pdf(1), 'other.pdf')['id']

    def slow_office(data, name):
        time.sleep(SLOW)
        return text_pdf(1)
    monkeypatch.setattr(engine_module, 'office_pdf', slow_office)
    thread, outcome = run_in_background(lambda: engine.load(b'PK\x03\x04 not really', 'letter.docx'))
    time.sleep(.2)
    took = timed_render(engine, other)
    thread.join()
    assert 'error' not in outcome, outcome.get('error')
    assert outcome['value']['name'] == 'letter.pdf'
    assert took < RESPONSIVE, f'a render waited {took:.2f}s behind LibreOffice'


@pytest.mark.parametrize('format', ['docx', 'txt', 'xlsx'])
def test_a_page_renders_while_a_long_export_runs(engine, format):
    big = engine.load(text_pdf(150), 'big.pdf')['id']
    other = engine.load(text_pdf(1), 'other.pdf')['id']
    # How long the export takes on its own, so the test measures the lock and
    # not the speed of this machine.
    started = time.monotonic()
    engine.export(big, format, {})
    alone = time.monotonic() - started
    if alone < 1.0:
        pytest.skip(f'{format} export of 150 pages is too quick here ({alone:.2f}s) to measure')
    thread, outcome = run_in_background(lambda: engine.export(big, format, {}))
    time.sleep(.2)
    took = timed_render(engine, other)
    thread.join()
    assert 'error' not in outcome, outcome.get('error')
    assert took < RESPONSIVE, f'a render waited {took:.2f}s behind a {alone:.1f}s {format} export'


def test_an_export_is_unchanged_by_yielding(engine):
    """The export reads one snapshot from start to finish, so an edit made while
    it yields cannot end up half in and half out of the file."""
    big = engine.load(text_pdf(60), 'big.pdf')['id']
    first = engine.export(big, 'txt', {})[0]
    thread, outcome = run_in_background(lambda: engine.export(big, 'txt', {}))
    engine.operation(big, {'action': 'add_text', 'page': 59, 'rect': [40, 700, 400, 740],
                           'text': 'ADDED LATER', 'size': 14})
    thread.join()
    exported = outcome['value'][0]
    assert exported == first or b'ADDED LATER' in exported
