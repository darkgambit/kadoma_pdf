"""The right-click Combine path must never fail silently.

Two things were wrong. Windows' `%*` is not guaranteed to quote every selected
path, so a path with spaces could arrive as several arguments and be thrown
away by an `is_file()` filter — the app opened with nothing and said nothing.
And every error from a queued combine was swallowed by a bare `catch {}` in the
interface. These tests pin both down.
"""
import json

import pymupdf as fitz
import pytest

import desktop
from app.server import app, engine


@pytest.fixture
def queue(tmp_path, monkeypatch):
    """A private handoff queue so the tests never touch the real one."""
    folder = tmp_path / 'pending'
    folder.mkdir()
    monkeypatch.setattr(desktop, 'pending_dir', lambda: folder)
    return folder


def test_quoted_paths_pass_straight_through(tmp_path):
    a = tmp_path / 'a.pdf'
    b = tmp_path / 'b.pdf'
    for p in (a, b):
        with fitz.open() as doc:
            doc.new_page()
            doc.save(p)
    assert desktop.combine_paths_from_tokens([str(a), str(b)]) == [str(a), str(b)]


def test_unquoted_paths_with_spaces_are_joined_back_together(tmp_path):
    """What an unquoted `%*` gives the app: one path split across tokens."""
    folder = tmp_path / 'My Documents'
    folder.mkdir()
    a = folder / 'invoice january.pdf'
    b = folder / 'invoice february.pdf'
    for p in (a, b):
        with fitz.open() as doc:
            doc.new_page()
            doc.save(p)
    tokens = [str(folder / 'My'), 'Documents'] if False else []
    # Simulate Windows passing each path with its spaces unquoted.
    tokens = (str(a).split(' ') + str(b).split(' '))
    assert desktop.combine_paths_from_tokens(tokens) == [str(a), str(b)]


def test_mixed_quoted_and_unquoted_paths(tmp_path):
    """One path quoted by Windows, the next one split across three tokens."""
    folder = tmp_path / 'Some Folder'
    folder.mkdir()
    a = folder / 'plain.pdf'
    b = folder / 'with spaces.pdf'
    for p in (a, b):
        with fitz.open() as doc:
            doc.new_page()
            doc.save(p)
    tokens = [str(a)] + str(b).split(' ')
    assert desktop.combine_paths_from_tokens(tokens) == [str(a), str(b)]


def test_a_missing_file_is_kept_so_the_engine_can_name_it():
    """Nothing may be silently dropped: the server explains which file is gone."""
    missing = r'C:\Not Here\gone.pdf'
    assert desktop.combine_paths_from_tokens([missing]) == [missing]
    rest = desktop.combine_paths_from_tokens([r'C:\Not Here\gone.pdf', r'C:\Ok\real.pdf'])
    assert rest == [r'C:\Not Here\gone.pdf', r'C:\Ok\real.pdf']


def test_quotes_around_a_path_are_stripped():
    assert desktop.combine_paths_from_tokens(['"C:\\Some Folder\\a.pdf"']) == [r'C:\Some Folder\a.pdf']


def test_empty_tokens_produce_no_paths():
    assert desktop.combine_paths_from_tokens([]) == []
    assert desktop.combine_paths_from_tokens(None) == []
    assert desktop.combine_paths_from_tokens(['', '   ']) == []


def test_a_combine_error_can_reach_the_running_window(queue):
    desktop.queue_error('Combine failed: no PDF files arrived.')
    found = desktop.take_pending()
    assert found == [{'action': 'error', 'message': 'Combine failed: no PDF files arrived.'}]
    assert list(queue.glob('*')) == []  # consumed exactly once


def test_all_three_queue_kinds_are_drained_in_order(queue):
    desktop.queue_open(r'C:\one.pdf')
    desktop.queue_combine([r'C:\a.pdf', r'C:\b.pdf'])
    desktop.queue_error('something went wrong')
    found = desktop.take_pending()
    assert [item['action'] for item in found] == ['open', 'combine', 'error']
    assert found[1]['paths'] == [r'C:\a.pdf', r'C:\b.pdf']
    assert desktop.take_pending() == []


def test_a_malformed_combine_file_is_ignored_not_fatal(queue):
    (queue / '1-broken.combine').write_text('not json', encoding='utf-8')
    (queue / '2-good.combine').write_text(json.dumps(['a.pdf']), encoding='utf-8')
    assert desktop.take_pending() == [{'action': 'combine', 'paths': ['a.pdf']}]


# ------------------------------------------------------------- engine round trip
def test_a_protected_pdf_refuses_early_instead_of_failing_silently(tmp_path):
    """The most plausible real cause of "it is not combining".

    Many downloaded PDFs are password-protected. The Explorer verb has no
    password prompt, so it must refuse with a reason the interface can show —
    not a 500, and definitely not an empty workspace with no message.
    """
    from fastapi.testclient import TestClient
    from app.server import app as server_app, engine as shared_engine
    plain = tmp_path / 'plain.pdf'
    locked = tmp_path / 'locked.pdf'
    with fitz.open() as doc:
        doc.new_page()
        doc.save(plain)
    with fitz.open() as doc:
        doc.new_page()
        doc.save(locked, encryption=fitz.PDF_ENCRYPT_AES_256,
                 owner_pw='owner', user_pw='user')
    shared_engine.documents.clear()
    server_app.state.token = None
    server_app.state.desktop = True
    local = TestClient(server_app, raise_server_exceptions=True,
                       client=('127.0.0.1', 50000))
    response = local.post('/api/system/combine-paths',
                          json={'paths': [str(plain), str(locked)]})
    assert response.status_code == 401
    assert response.json()['code'] == 'merge_password_required'
    assert 'locked.pdf' in response.json()['detail']


def test_reconstructed_paths_combine_through_the_real_route(client, tmp_path):
    folder = tmp_path / 'Invoices 2026'
    folder.mkdir()
    paths = []
    for i in range(3):
        p = folder / f'invoice {i + 1}.pdf'
        with fitz.open() as doc:
            page = doc.new_page()
            page.insert_text((72, 96), f'INVOICE {i + 1}', fontsize=20)
            doc.save(p)
        paths.append(str(p))
    tokens = [part for path in paths for part in path.split(' ')]
    rebuilt = desktop.combine_paths_from_tokens(tokens)
    assert rebuilt == paths

    from fastapi.testclient import TestClient
    from app.server import app as server_app, engine as shared_engine
    shared_engine.documents.clear()
    server_app.state.token = None
    server_app.state.desktop = True
    local = TestClient(server_app, raise_server_exceptions=True,
                       client=('127.0.0.1', 50000))
    response = local.post('/api/system/combine-paths', json={'paths': rebuilt})
    assert response.status_code == 200, response.text
    assert response.json()['pageCount'] == 3
