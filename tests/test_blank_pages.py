"""One-click removal of empty pages.

A page is only called blank when it has no text, image, drawing, field,
annotation or link. The tests below build that mixture by hand so the sweep can
be proven to leave everything else alone.
"""
import pytest
import pymupdf as fitz

from app.document_tools import blank_pages
from app.engine import Engine


def mixed_document() -> bytes:
    doc = fitz.open()
    doc.new_page()                                             # 0 — empty
    doc.new_page().insert_text((40, 40), 'Keep this text')      # 1 — text
    doc.new_page()                                             # 2 — empty
    doc.new_page().draw_rect(fitz.Rect(20, 20, 120, 120))       # 3 — drawing
    doc.new_page()                                             # 4 — empty
    doc.new_page().insert_link({                               # 5 — link
        'kind': fitz.LINK_URI,
        'from': fitz.Rect(20, 20, 90, 40),
        'uri': 'https://example.com',
    })
    data = doc.tobytes()
    doc.close()
    return data


@pytest.fixture
def engine():
    return Engine()


@pytest.fixture
def ident(engine):
    return engine.load(mixed_document(), 'blank mix.pdf')['id']


def test_blank_pages_detects_only_empty_pages(ident, engine):
    state = engine.get(ident)
    doc = fitz.open(stream=state.data, filetype='pdf')
    try:
        assert blank_pages(doc) == [0, 2, 4]
    finally:
        doc.close()


def test_preview_lists_pages_without_changing_the_document(ident, engine):
    before = engine.get(ident).revision
    result = engine.operation(ident, {'action': 'delete_blank_pages', 'preview': True})
    assert result['result'] == {'pages': [0, 2, 4], 'count': 3}
    assert result['pageCount'] == 6
    assert engine.get(ident).revision == before


def test_delete_removes_only_the_blank_pages(ident, engine):
    result = engine.operation(ident, {'action': 'delete_blank_pages'})
    assert result['pageCount'] == 3
    assert result['blankPagesRemoved'] == [1, 3, 5]
    doc = fitz.open(stream=engine.get(ident).data, filetype='pdf')
    try:
        assert 'Keep this text' in doc[0].get_text()
        assert len(doc[1].get_drawings()) > 0
        assert doc[2].get_links()
    finally:
        doc.close()


def test_delete_is_undoable(ident, engine):
    engine.operation(ident, {'action': 'delete_blank_pages'})
    assert engine.meta(ident)['pageCount'] == 3
    engine.operation(ident, {'action': 'undo'})
    assert engine.meta(ident)['pageCount'] == 6


def test_a_document_cannot_be_emptied_completely(engine):
    doc = fitz.open()
    doc.new_page()
    doc.new_page()
    data = doc.tobytes()
    doc.close()
    ident = engine.load(data, 'all blank.pdf')['id']
    result = engine.operation(ident, {'action': 'delete_blank_pages'})
    assert result['pageCount'] == 1
    assert result['blankPagesRemoved'] == [1]


def test_a_stale_preview_cannot_delete_a_page_that_gained_content(engine, ident):
    engine.operation(ident, {
        'action': 'add_text', 'page': 0,
        'rect': [40, 40, 220, 90], 'text': 'Filled in since the preview', 'size': 14,
    })
    result = engine.operation(ident, {
        'action': 'delete_blank_pages', 'pages': [0, 2, 4],
    })
    assert result['blankPagesRemoved'] == [3, 5]
    assert result['pageCount'] == 4


def test_nothing_to_remove_is_reported_as_an_error(engine):
    ident = engine.load(mixed_document(), 'no blanks.pdf')['id']
    engine.operation(ident, {'action': 'delete_pages', 'pages': [0, 2, 4]})
    with pytest.raises(Exception) as error:
        engine.operation(ident, {'action': 'delete_blank_pages'})
    assert 'No blank pages' in str(error.value)
