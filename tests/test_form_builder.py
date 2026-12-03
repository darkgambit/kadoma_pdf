"""Tests for the fillable-form designer (app/form_builder.py + server routes).

The designer turns a specification into a complete, fillable PDF with real
AcroForm widgets. These tests prove the spec is validated, every field type is
drawn, date fields carry the format action Acrobat reads, and the HTTP routes
expose the same behaviour.
"""
import pymupdf as fitz
import pytest

from app import form_builder
from app.engine import Engine

T = Engine.FIELD_TYPES
TEXT, CHECKBOX, DROPDOWN = T['text'], T['checkbox'], T['dropdown']


def build_bytes(spec):
    """Build a spec through the engine's own path and return (bytes, report)."""
    engine = Engine()
    data, report = form_builder.build(spec, engine._create_field)
    return data, report


def one_section(rows):
    """Wrap a list of rows in the section structure normalize() expects."""
    return {'sections': [{'title': 'S', 'rows': rows}]}


def widgets_of(data):
    doc = fitz.open(stream=data, filetype='pdf')
    found = []
    for page in doc:
        for widget in (page.widgets() or []):
            found.append((widget.field_name, widget.field_type))
    return doc, found


# --------------------------------------------------------------------------- spec
def test_a_blank_spec_is_refused():
    with pytest.raises(form_builder.PDFError):
        form_builder.normalize({})


def test_a_spec_without_sections_is_refused():
    with pytest.raises(form_builder.PDFError):
        form_builder.normalize({'title': 'X', 'sections': []})


def test_unknown_field_kinds_fall_back_to_text():
    clean = form_builder.normalize(one_section([[{'label': 'X', 'kind': 'bananas'}]]))
    assert clean['sections'][0]['rows'][0][0]['kind'] == 'text'


def test_a_span_outside_1_to_6_is_clamped():
    clean = form_builder.normalize(one_section([[{'label': 'X', 'span': 99}]]))
    assert clean['sections'][0]['rows'][0][0]['span'] == 6
    clean = form_builder.normalize(one_section([[{'label': 'X', 'span': 0}]]))
    assert clean['sections'][0]['rows'][0][0]['span'] == 1


def test_empty_dropdown_choices_are_dropped():
    clean = form_builder.normalize(one_section([[{'label': 'X', 'kind': 'dropdown',
                                                     'choices': ['', ' ', 'Male', None]}]]))
    assert clean['sections'][0]['rows'][0][0]['choices'] == ['Male']


def test_sections_rows_and_fields_are_capped():
    with pytest.raises(form_builder.PDFError):
        form_builder.normalize({'sections': [[[{'label': 'X'}]]] * (form_builder.MAX_SECTIONS + 1)})


def test_the_employee_template_builds_a_valid_pdf():
    data, report = build_bytes(form_builder.employee_template())
    doc, widgets = widgets_of(data)
    assert doc.page_count >= 1
    # 17 plain text + 2 dates = 19 text widgets, 5 dropdowns, 4 yes/no checkboxes
    counts = {}
    for _name, kind in widgets:
        counts[kind] = counts.get(kind, 0) + 1
    assert counts.get(TEXT, 0) == 19
    assert counts.get(DROPDOWN, 0) == 5
    assert counts.get(CHECKBOX, 0) == 4
    assert report['widgetsCreated'] == len(widgets)


def test_date_fields_carry_the_acrobat_format_action():
    spec = one_section([[{'label': 'Born', 'kind': 'date'}]])
    spec['signature'] = False  # isolate the one date field from the footer
    data, _report = build_bytes(spec)
    doc = fitz.open(stream=data, filetype='pdf')
    dated = 0
    with_aa = 0
    for page in doc:
        for widget in (page.widgets() or []):
            xref = doc.xref_object(widget.xref)
            if 'KADOMAKind' in xref:
                dated += 1
                if '/AA' in xref:
                    with_aa += 1
    assert dated == 1 and with_aa == 1


def test_dropdown_keeps_a_prompt_and_its_options():
    data, _report = build_bytes(one_section([[{'label': 'Gender', 'kind': 'dropdown',
                                                  'choices': ['Male', 'Female']}]]))
    doc = fitz.open(stream=data, filetype='pdf')
    drop = None
    for page in doc:
        for widget in (page.widgets() or []):
            if widget.field_type == DROPDOWN:
                drop = widget
    assert drop is not None
    # The prompt is first, then the real options.
    assert drop.choice_values == ['Please select...', 'Male', 'Female']
    assert drop.field_value == 'Please select...'


def test_a_yesno_cell_makes_two_checkboxes():
    data, _report = build_bytes(one_section([[{'label': 'PWD', 'kind': 'yesno'}]]))
    doc, widgets = widgets_of(data)
    checkboxes = [n for n, k in widgets if k == CHECKBOX]
    assert len(checkboxes) == 2
    assert 'PWD_Yes' in checkboxes[0] and 'PWD_No' in checkboxes[1]


def test_the_form_has_an_acroform_so_other_readers_open_it():
    data, _report = build_bytes(form_builder.blank_template())
    doc = fitz.open(stream=data, filetype='pdf')
    assert 'AcroForm' in doc.xref_object(doc.pdf_catalog())


def test_forms_flow_onto_several_pages_when_long():
    long_spec = {'sections': [
        {'title': 'S', 'rows': [
            [{'label': f'Field {i}', 'kind': 'text'}] for i in range(40)
        ]}
    ]}
    data, report = build_bytes(long_spec)
    assert report['pages'] >= 2


def test_summarize_counts_widgets_including_yesno_pairs():
    spec = one_section([[{'label': 'A', 'kind': 'text'},
                         {'label': 'B', 'kind': 'yesno'}]])
    summary = form_builder.summarize(spec)
    assert summary['fields'] == 2
    # 2 fields, the extra checkbox from the Yes/No pair, and the two signature
    # widgets the default spec draws in the footer.
    assert summary['widgets'] == 5
    spec['signature'] = False
    assert form_builder.summarize(spec)['widgets'] == 3


def test_the_preview_count_matches_the_widgets_actually_built():
    """The dialog's number must not promise fewer fields than the PDF has."""
    spec = form_builder.employee_template()
    data, report = build_bytes(spec)
    assert form_builder.summarize(spec)['widgets'] == report['widgetsCreated'] == 28


def test_safe_file_name_strips_unwanted_characters():
    assert form_builder.safe_file_name({'fileName': 'My: Form/ v1'}) == 'My Form v1.pdf'
    assert form_builder.safe_file_name({'title': 'Employee Info'}) == 'Employee Info.pdf'


def test_every_field_kind_builds_without_error():
    spec = {'title': 'ALL', 'sections': [{'title': 'K', 'rows': [
        [{'label': 'Text', 'kind': 'text'}],
        [{'label': 'Long', 'kind': 'textarea'}],
        [{'label': 'Day', 'kind': 'date', 'dateFormat': 'DD.MM.YYYY'}],
        [{'label': 'Pick', 'kind': 'dropdown', 'choices': ['A', 'B']}],
        [{'label': 'Box', 'kind': 'checkbox'}],
        [{'label': 'YN', 'kind': 'yesno'}],
    ]}]}
    data, report = build_bytes(spec)
    doc, widgets = widgets_of(data)
    kinds = {k for _n, k in widgets}
    assert TEXT in kinds and CHECKBOX in kinds and DROPDOWN in kinds
    assert report['sections'] == 1


# ----------------------------------------------------------------------- routes
def test_templates_endpoint_lists_the_built_in_forms(client):
    response = client.get('/api/forms/templates')
    assert response.status_code == 200
    body = response.json()
    assert 'employee' in body and 'blank' in body
    assert body['employee']['title'] == 'EMPLOYEE INFORMATION FORM'


def test_preview_endpoint_counts_before_building(client):
    spec = one_section([[{'label': 'A', 'kind': 'text'},
                         {'label': 'B', 'kind': 'yesno'}]])
    spec['signature'] = False
    response = client.post('/api/forms/preview', json=spec)
    assert response.status_code == 200
    assert response.json()['widgets'] == 3


def test_preview_rejects_a_spec_with_no_sections(client):
    response = client.post('/api/forms/preview', json={'sections': []})
    assert response.status_code == 422
    assert response.json()['code'] == 'bad_form_spec'


def test_build_endpoint_returns_a_working_document(client):
    response = client.post('/api/forms/build', json=form_builder.employee_template())
    assert response.status_code == 200
    body = response.json()
    assert body['pageCount'] >= 1
    assert body['form']['widgetsCreated'] == 28
    assert body['name'] == 'Employee-Information-Form.pdf'


def test_capabilities_advertise_the_form_builder(client):
    response = client.get('/api/health')
    assert response.json()['formBuilder'] is True
