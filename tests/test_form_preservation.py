"""Opening a fillable PDF must leave it fillable.

Reported by a user as "the fillable became static". The engine never strips
widgets on load, commit, export or save — but that has to be *proved* rather
than assumed, because the failure mode is silent: the file looks fine and the
fields simply stop working. These tests cover the round trip through the real
HTTP endpoints and a real file on disk, for the kinds of form other tools emit.
"""
import pymupdf as fitz
import pytest

from app.server import engine as shared_engine


def make_acroform(need_appearances=False):
    """A form with a text field, a dropdown and a checkbox, as another tool emits."""
    with fitz.open() as doc:
        page = doc.new_page(width=595, height=842)
        text = fitz.Widget()
        text.rect = fitz.Rect(80, 100, 320, 126)
        text.field_name = 'FullName'
        text.field_type = fitz.PDF_WIDGET_TYPE_TEXT
        text.field_value = 'Ada Lovelace'
        page.add_widget(text)
        choice = fitz.Widget()
        choice.rect = fitz.Rect(80, 150, 320, 176)
        choice.field_name = 'Department'
        choice.field_type = fitz.PDF_WIDGET_TYPE_COMBOBOX
        choice.choice_values = ['Please select...', 'Engineering', 'Finance']
        choice.field_value = 'Engineering'
        page.add_widget(choice)
        check = fitz.Widget()
        check.rect = fitz.Rect(80, 200, 96, 216)
        check.field_name = 'Confirmed'
        check.field_type = fitz.PDF_WIDGET_TYPE_CHECKBOX
        check.field_value = False
        page.add_widget(check)
        if need_appearances:
            doc.xref_set_key(doc.pdf_catalog(), 'AcroForm/NeedAppearances', 'true')
        return doc.tobytes()


def describe(data):
    """Everything a reader needs in order to keep calling this a form."""
    with fitz.open(stream=data, filetype='pdf') as doc:
        widgets = [w for page in doc for w in (page.widgets() or [])]
        catalog = doc.xref_object(doc.pdf_catalog())
        return {
            'names': sorted(w.field_name for w in widgets),
            'types': sorted(w.field_type for w in widgets),
            'values': {w.field_name: w.field_value for w in widgets},
            'acroform': 'AcroForm' in catalog,
            'need_appearances': 'NeedAppearances' in catalog,
            'with_ap': sum(1 for w in widgets if '/AP' in doc.xref_object(w.xref)),
            'count': len(widgets),
        }


def upload(client, data, name='external-form.pdf'):
    response = client.post('/api/documents/upload',
                           files={'file': (name, data, 'application/pdf')})
    assert response.status_code == 200, response.text
    return response.json()['id']


def export_pdf(client, ident):
    response = client.post(f'/api/documents/{ident}/export/pdf', json={})
    assert response.status_code == 200, response.text
    return response.content


# --------------------------------------------------------------- load / export
def test_opening_and_exporting_keeps_every_widget(client):
    original = describe(make_acroform())
    ident = upload(client, make_acroform())
    exported = describe(export_pdf(client, ident))
    assert exported == original
    assert exported['count'] == 3
    assert exported['acroform'] is True
    assert exported['with_ap'] == 3
    assert exported['values']['FullName'] == 'Ada Lovelace'


def test_meta_reports_the_fields_on_an_external_form(client):
    info = client.post('/api/documents/upload',
                       files={'file': ('form.pdf', make_acroform(), 'application/pdf')}).json()
    assert info['formCount'] == 3
    assert info['canFill'] is True
    assert info['xfaForm'] is False


def test_content_lists_the_widgets_so_the_viewer_can_highlight_them(client):
    ident = upload(client, make_acroform())
    content = client.get(f'/api/documents/{ident}/pages/0/content').json()
    assert len(content['widgets']) == 3
    assert {w['name'] for w in content['widgets']} == {'FullName', 'Department', 'Confirmed'}
    assert all('rect' in w and 'xref' in w for w in content['widgets'])


def test_a_needappearances_form_keeps_its_flag_and_appearances(client):
    ident = upload(client, make_acroform(need_appearances=True))
    exported = describe(export_pdf(client, ident))
    assert exported['need_appearances'] is True
    assert exported['count'] == 3
    assert exported['with_ap'] == 3


def test_a_form_produced_by_another_library_survives_the_round_trip(client):
    """reportlab writes /AP, /DR and /DA the way Adobe-facing tools do."""
    reportlab = pytest.importorskip('reportlab')
    import io
    from reportlab.pdfgen import canvas
    from reportlab.lib.pagesizes import letter
    buffer = io.BytesIO()
    c = canvas.Canvas(buffer, pagesize=letter)
    c.acroForm.textfield(name='Name', x=140, y=705, width=200, height=20, forceBorder=True)
    c.acroForm.choice(name='City', value='--', options=['--', 'Manila', 'Cebu'],
                      x=140, y=665, width=200, height=20, forceBorder=True)
    c.acroForm.checkbox(name='Agree', x=72, y=630, size=16, checked=False, forceBorder=True)
    c.showPage()
    c.save()
    original = describe(buffer.getvalue())
    assert original['count'] == 3
    ident = upload(client, buffer.getvalue(), 'reportlab-form.pdf')
    assert describe(export_pdf(client, ident)) == original


# ------------------------------------------------------------------- fill / save
def test_filling_and_saving_to_disk_keeps_the_form_fillable(client, tmp_path):
    ident = upload(client, make_acroform())
    content = client.get(f'/api/documents/{ident}/pages/0/content').json()
    text = next(w for w in content['widgets'] if w['name'] == 'FullName')
    filled = client.post(f'/api/documents/{ident}/operation',
                         json={'action': 'fill_forms', 'values': {str(text['xref']): 'Grace Hopper'}})
    assert filled.status_code == 200, filled.text

    # The HTTP save route is desktop-only, so call the engine method it wraps.
    # The TestClient fixture shares the same engine instance.
    target = tmp_path / 'saved-form.pdf'
    shared_engine.save(ident, str(target))
    assert target.exists()

    on_disk = describe(target.read_bytes())
    assert on_disk['count'] == 3
    assert on_disk['acroform'] is True
    assert on_disk['with_ap'] == 3
    assert on_disk['values']['FullName'] == 'Grace Hopper'

    # Reopen the written file from scratch: it is still a working form, not a
    # picture of one. The value can be filled again through the normal API.
    reopened = upload(client, target.read_bytes(), 'saved-form.pdf')
    widgets = client.get(f'/api/documents/{reopened}/pages/0/content').json()['widgets']
    assert len(widgets) == 3
    again = next(w for w in widgets if w['name'] == 'FullName')
    second = client.post(f'/api/documents/{reopened}/operation',
                         json={'action': 'fill_forms', 'values': {str(again['xref']): 'Alan Turing'}})
    assert second.status_code == 200, second.text
    assert describe(export_pdf(client, reopened))['values']['FullName'] == 'Alan Turing'


# -------------------------------------------------------------------------- XFA
def make_xfa():
    with fitz.open() as doc:
        page = doc.new_page(width=595, height=842)
        page.insert_text((72, 100), 'XFA Employee Information')
        xfa_stream = doc.get_new_xref()
        doc.update_object(xfa_stream, '<<>>')
        doc.update_stream(xfa_stream, b'<xdp:xdp xmlns:xdp="http://ns.adobe.com/xdp/"/>')
        acroform = doc.get_new_xref()
        doc.update_object(acroform, f'<</Fields [] /XFA [ (template) {xfa_stream} 0 R ] >>')
        doc.xref_set_key(doc.pdf_catalog(), 'AcroForm', f'{acroform} 0 R')
        return doc.tobytes()


def test_xfa_forms_are_flagged_honestly_and_kept_intact(client):
    data = make_xfa()
    ident = upload(client, data, 'xfa-form.pdf')
    info = client.get(f'/api/documents/{ident}').json()
    assert info['formCount'] == 0
    assert info['xfaForm'] is True

    with fitz.open(stream=export_pdf(client, ident), filetype='pdf') as doc:
        assert doc.xref_get_key(doc.pdf_catalog(), 'AcroForm/XFA')[0] != 'null'
