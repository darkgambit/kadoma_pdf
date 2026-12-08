"""Review markup: text markup, ink, shapes, text boxes and comment threads.

The point of every tool here is that another reader sees the same thing, so the
tests read the saved bytes back with PyMuPDF and check the PDF structure a
reader relies on (QuadPoints, /IRT, /State), not only what the engine returns.
"""
import pymupdf as fitz
import pytest

from app import markup
from app.engine import Engine, PDFError


def typed_page(rotation: int = 0) -> bytes:
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((72, 100), 'The quick brown fox jumps over the lazy dog', fontsize=14)
    page.insert_text((72, 130), 'Second line of words for a reviewer', fontsize=14)
    page.insert_text((72, 400), 'Far away paragraph', fontsize=14)
    if rotation:
        page.set_rotation(rotation)
    return doc.tobytes()


def loaded(rotation: int = 0) -> tuple[Engine, str]:
    engine = Engine()
    return engine, engine.load(typed_page(rotation), 'review.pdf')['id']


_KEEP: list[fitz.Document] = []


def reopened(engine: Engine, ident: str) -> fitz.Document:
    # An Annot does not keep its document alive; without this, a chained
    # `reopened(...)[0].annots()` frees the document under the annotation.
    doc = fitz.open(stream=engine.get(ident).data, filetype='pdf')
    _KEEP.append(doc)
    return doc


def page_of(engine: Engine, ident: str) -> fitz.Page:
    page = reopened(engine, ident)[0]
    _KEEP.append(page)
    return page


# ------------------------------------------------------------- text markup

@pytest.mark.parametrize('kind,pdf_type', [('underline', 'Underline'), ('strikeout', 'StrikeOut'),
                                           ('squiggly', 'Squiggly')])
def test_text_markup_lands_on_the_words_not_on_the_dragged_box(kind, pdf_type):
    engine, ident = loaded()
    # A sloppy drag: well past the words and across both lines.
    result = engine.operation(ident, {'action': 'text_markup', 'kind': kind, 'page': 0,
                                      'rect': [60, 80, 560, 140]})
    assert result['result']['snapped'] is True
    assert result['result']['lines'] == 2
    page = page_of(engine, ident)
    annot = next(page.annots())
    assert annot.type[1] == pdf_type
    # Snapped to the words: nowhere near the far edge the pointer reached.
    assert annot.rect.x1 < 500
    assert len(annot.vertices) == 8, 'one quad (four points) per line'


def test_markup_leaves_the_far_away_paragraph_alone():
    engine, ident = loaded()
    engine.operation(ident, {'action': 'text_markup', 'kind': 'underline', 'page': 0,
                             'rect': [60, 80, 560, 110]})
    annot = next(page_of(engine, ident).annots())
    assert annot.rect.y1 < 200


def test_strikethrough_over_empty_paper_is_refused_with_a_reason():
    engine, ident = loaded()
    with pytest.raises(PDFError, match='no text under that area'):
        engine.operation(ident, {'action': 'text_markup', 'kind': 'strikeout', 'page': 0,
                                 'rect': [300, 600, 500, 700]})


def test_a_highlight_over_a_picture_still_marks_the_area():
    engine, ident = loaded()
    result = engine.operation(ident, {'action': 'text_markup', 'kind': 'highlight', 'page': 0,
                                      'rect': [300, 600, 500, 700]})
    assert result['result']['snapped'] is False
    assert next(page_of(engine, ident).annots()).type[1] == 'Highlight'


def test_markup_on_a_rotated_page_still_finds_the_words():
    engine, ident = loaded(rotation=90)
    page = page_of(engine, ident)
    # The interface sends coordinates of the page as displayed.
    words = fitz.Rect(60, 80, 560, 110) * page.rotation_matrix
    engine.operation(ident, {'action': 'text_markup', 'kind': 'underline', 'page': 0,
                             'rect': list(words.normalize())})
    annot = next(page_of(engine, ident).annots())
    assert annot.rect.y1 < 200


def test_an_unknown_markup_kind_is_refused():
    engine, ident = loaded()
    with pytest.raises(PDFError, match='underline, strikethrough'):
        engine.operation(ident, {'action': 'text_markup', 'kind': 'glitter', 'page': 0,
                                 'rect': [60, 80, 560, 140]})


# ---------------------------------------------------------------------- ink

def test_a_freehand_drawing_is_an_ink_annotation_with_every_stroke():
    engine, ident = loaded()
    strokes = [[[100, 500], [120, 510], [140, 530]], [[200, 500], [220, 540]]]
    engine.operation(ident, {'action': 'ink', 'page': 0, 'strokes': strokes,
                             'color': '#0000ff', 'width': 3})
    annot = next(page_of(engine, ident).annots())
    assert annot.type[1] == 'Ink'
    assert len(annot.vertices) == 2
    assert annot.border['width'] == 3
    assert annot.colors['stroke'] == pytest.approx((0, 0, 1))


def test_ink_needs_something_drawn_and_has_a_ceiling():
    engine, ident = loaded()
    with pytest.raises(PDFError, match='Draw on the page'):
        engine.operation(ident, {'action': 'ink', 'page': 0, 'strokes': []})
    with pytest.raises(PDFError, match='too detailed'):
        engine.operation(ident, {'action': 'ink', 'page': 0,
                                 'strokes': [[[10, 10]] * (markup.MAX_POINTS + 1)]})
    with pytest.raises(PDFError, match='Horizontal position'):
        engine.operation(ident, {'action': 'ink', 'page': 0, 'strokes': [[[9999, 10]]]})


# ------------------------------------------------------------------- shapes

@pytest.mark.parametrize('kind,pdf_type', [('rectangle', 'Square'), ('ellipse', 'Circle')])
def test_boxes_and_ellipses_are_the_standard_annotation_types(kind, pdf_type):
    engine, ident = loaded()
    engine.operation(ident, {'action': 'shape', 'kind': kind, 'page': 0,
                             'rect': [100, 300, 300, 400], 'fill': '#ffeeaa'})
    annot = next(page_of(engine, ident).annots())
    assert annot.type[1] == pdf_type
    assert annot.colors['fill']


def test_an_arrow_is_a_line_with_an_arrowhead_at_the_end():
    engine, ident = loaded()
    engine.operation(ident, {'action': 'shape', 'kind': 'arrow', 'page': 0,
                             'start': [100, 300], 'end': [300, 450]})
    annot = next(page_of(engine, ident).annots())
    assert annot.type[1] == 'Line'
    assert annot.line_ends == (fitz.PDF_ANNOT_LE_NONE, fitz.PDF_ANNOT_LE_OPEN_ARROW)


def test_a_line_too_short_to_see_is_refused():
    engine, ident = loaded()
    with pytest.raises(PDFError, match='longer line'):
        engine.operation(ident, {'action': 'shape', 'kind': 'line', 'page': 0,
                                 'start': [100, 300], 'end': [101, 300]})


# ----------------------------------------------------------------- text box

def test_a_text_box_shows_its_words_on_the_page():
    engine, ident = loaded()
    engine.operation(ident, {'action': 'textbox', 'page': 0, 'rect': [300, 500, 520, 560],
                             'text': 'Check this figure', 'size': 12})
    doc = reopened(engine, ident)
    page = doc[0]
    annot = next(page.annots())
    assert annot.type[1] == 'FreeText'
    assert annot.info['content'] == 'Check this figure'
    # Drawn, not only stored: rendering with and without annotations differs.
    with_annots = page.get_pixmap(clip=annot.rect, annots=True).samples
    without = page.get_pixmap(clip=annot.rect, annots=False).samples
    assert with_annots != without


def test_an_empty_text_box_is_refused():
    engine, ident = loaded()
    with pytest.raises(PDFError, match='Write a note'):
        engine.operation(ident, {'action': 'textbox', 'page': 0, 'rect': [300, 500, 520, 560],
                                 'text': '   '})


# ------------------------------------------------------------------ threads

def commented(engine: Engine, ident: str) -> int:
    engine.operation(ident, {'action': 'comment', 'page': 0, 'x': 400, 'y': 200,
                             'text': 'Is this figure right?'})
    return engine.comments(ident)['threads'][0]['xref']


def test_a_reply_is_written_the_way_acrobat_writes_one():
    engine, ident = loaded()
    parent = commented(engine, ident)
    engine.operation(ident, {'action': 'reply', 'xref': parent, 'text': 'Yes, checked.',
                             'author': 'Ana'})
    doc = reopened(engine, ident)
    page = doc[0]
    reply = next(a for a in page.annots() if a.irt_xref)
    assert reply.irt_xref == parent
    assert doc.xref_get_key(reply.xref, 'RT') == ('name', '/R')
    assert reply.info['title'] == 'Ana'
    # Listed under its parent, not as a comment of its own.
    listed = engine.comments(ident)
    assert listed['count'] == 1
    assert [r['content'] for r in listed['threads'][0]['replies']] == ['Yes, checked.']
    assert listed['authors'] == ['Ana', 'Me']


def test_a_reply_is_not_drawn_as_a_second_note_on_the_page():
    engine, ident = loaded()
    parent = commented(engine, ident)
    doc = reopened(engine, ident)
    before = doc[0].get_pixmap(annots=True).samples
    engine.operation(ident, {'action': 'reply', 'xref': parent, 'text': 'Noted'})
    after = page_of(engine, ident).get_pixmap(annots=True).samples
    assert before == after


def test_the_newest_status_wins_and_the_history_is_kept():
    engine, ident = loaded()
    parent = commented(engine, ident)
    engine.operation(ident, {'action': 'set_status', 'xref': parent, 'status': 'Rejected'})
    engine.operation(ident, {'action': 'set_status', 'xref': parent, 'status': 'Accepted'})
    thread = engine.comments(ident)['threads'][0]
    assert thread['status'] == 'Accepted'
    assert thread['replies'] == [], 'status entries are not shown as replies'
    doc = reopened(engine, ident)
    states = sorted(doc.xref_get_key(a.xref, 'State')[1] for a in doc[0].annots() if a.irt_xref)
    assert states == ['Accepted', 'Rejected']
    assert all(doc.xref_get_key(a.xref, 'StateModel')[1] == 'Review'
               for a in doc[0].annots() if a.irt_xref)


def test_an_unknown_status_is_refused():
    engine, ident = loaded()
    parent = commented(engine, ident)
    with pytest.raises(PDFError, match='Accepted, Rejected'):
        engine.operation(ident, {'action': 'set_status', 'xref': parent, 'status': 'Maybe'})


def test_deleting_a_comment_takes_its_replies_with_it():
    engine, ident = loaded()
    parent = commented(engine, ident)
    engine.operation(ident, {'action': 'reply', 'xref': parent, 'text': 'one'})
    engine.operation(ident, {'action': 'set_status', 'xref': parent, 'status': 'Completed'})
    result = engine.operation(ident, {'action': 'delete_comment', 'xref': parent})
    assert result['result']['removed'] == 3
    assert list(page_of(engine, ident).annots()) == []


def test_editing_a_comment_changes_its_words():
    engine, ident = loaded()
    parent = commented(engine, ident)
    engine.operation(ident, {'action': 'edit_annotation', 'xref': parent, 'text': 'Fixed wording'})
    assert engine.comments(ident)['threads'][0]['content'] == 'Fixed wording'


def test_a_comment_that_is_gone_says_so():
    engine, ident = loaded()
    with pytest.raises(PDFError, match='no longer exists'):
        engine.operation(ident, {'action': 'reply', 'xref': 99999, 'text': 'hello'})


def test_markup_from_another_reader_is_listed():
    doc = fitz.open(stream=typed_page(), filetype='pdf')
    page = doc[0]
    annot = page.add_underline_annot(fitz.Rect(72, 86, 300, 104))
    annot.set_info(title='Reviewer from elsewhere', content='Typo here')
    annot.update()
    engine = Engine()
    ident = engine.load(doc.tobytes(), 'theirs.pdf')['id']
    thread = engine.comments(ident)['threads'][0]
    assert thread['type'] == 'Underline'
    assert thread['author'] == 'Reviewer from elsewhere'
    assert thread['page'] == 0


def test_every_markup_edit_is_one_undo_step():
    engine, ident = loaded()
    engine.operation(ident, {'action': 'shape', 'kind': 'rectangle', 'page': 0,
                             'rect': [100, 300, 300, 400]})
    assert engine.comments(ident)['count'] == 1
    engine.operation(ident, {'action': 'undo'})
    assert engine.comments(ident)['count'] == 0


def test_listing_comments_is_not_an_edit():
    engine, ident = loaded()
    before = engine.meta(ident)['revision']
    engine.comments(ident)
    assert engine.meta(ident)['revision'] == before
    assert engine.meta(ident)['modified'] is False


def test_markup_respects_a_document_that_forbids_annotating():
    doc = fitz.open(stream=typed_page(), filetype='pdf')
    locked = doc.tobytes(encryption=fitz.PDF_ENCRYPT_AES_256, owner_pw='owner-secret', user_pw='',
                         permissions=fitz.PDF_PERM_PRINT | fitz.PDF_PERM_COPY)
    engine = Engine()
    ident = engine.load(locked, 'locked.pdf')['id']
    with pytest.raises(PDFError):
        engine.operation(ident, {'action': 'ink', 'page': 0, 'strokes': [[[100, 100], [120, 120]]]})


def test_dates_from_other_writers_are_read():
    assert markup._date("D:20261208094500+02'00'") == '2026-12-08T09:45:00+02:00'
    assert markup._date('D:20261208') == '2026-12-08T00:00:00'
    assert markup._date('garbage') is None


# ----------------------------------------------------------------- the API

def test_the_comments_endpoint_lists_threads(client):
    response = client.post('/api/documents/upload', files={'file': ('r.pdf', typed_page(), 'application/pdf')})
    ident = response.json()['id']
    client.post(f'/api/documents/{ident}/operation',
                json={'action': 'shape', 'kind': 'ellipse', 'page': 0, 'rect': [100, 300, 300, 400]})
    listed = client.get(f'/api/documents/{ident}/comments')
    assert listed.status_code == 200
    assert listed.json()['threads'][0]['type'] == 'Circle'


def test_a_sticky_note_carries_the_reviewer_name():
    # Regression: a local variable once shadowed the markup module inside
    # Engine.operation, so a note with an author crashed the whole edit.
    engine, ident = loaded()
    engine.operation(ident, {'action': 'comment', 'page': 0, 'x': 400, 'y': 200,
                             'text': 'Signed off', 'author': 'Dana'})
    assert engine.comments(ident)['threads'][0]['author'] == 'Dana'
    # And text editing, which owns that local name, still works next to it.
    engine.operation(ident, {'action': 'add_text', 'page': 0, 'rect': [72, 600, 400, 640],
                             'text': 'Added line'})
    assert engine.search(ident, 'Added line')
