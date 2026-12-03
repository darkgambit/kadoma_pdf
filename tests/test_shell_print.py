"""The Explorer "Print with KADOMA PDF" entry.

Printing from the shell must not open the document, must not depend on which
document is already on screen, and must never fail silently. The tests cover
the registry command, the handoff queue, and the endpoint that drives the real
printing module (with the printer call itself stubbed out).
"""
import json

import pymupdf as fitz
import pytest

import desktop
from app import printing, shell_integration
from app.server import app as server_app, engine as shared_engine


@pytest.fixture
def queue(tmp_path, monkeypatch):
    folder = tmp_path / 'pending'
    folder.mkdir()
    monkeypatch.setattr(desktop, 'pending_dir', lambda: folder)
    return folder


@pytest.fixture
def desktop_client():
    shared_engine.documents.clear()
    server_app.state.token = None
    server_app.state.desktop = True
    from fastapi.testclient import TestClient
    with TestClient(server_app, raise_server_exceptions=True,
                    client=('127.0.0.1', 50000)) as local:
        yield local
    server_app.state.desktop = False


def make_pdf(path, pages=1, encrypted=False):
    with fitz.open() as document:
        for index in range(pages):
            document.new_page().insert_text((72, 96), f'Page {index + 1}', fontsize=16)
        if encrypted:
            document.save(path, encryption=fitz.PDF_ENCRYPT_AES_256,
                          owner_pw='owner', user_pw='user')
        else:
            document.save(path)
    return str(path)


# --------------------------------------------------------------- shell verbs

def test_print_command_points_at_the_print_flag(monkeypatch):
    # pytest's own argv would make _script_path() fall back, so pin the entry
    # script the way a real source launch has it.
    monkeypatch.setattr(shell_integration.sys, 'argv',
                        [shell_integration.sys.executable, 'desktop.py'])
    command = shell_integration.print_command()
    assert '--print %*' in command
    assert 'desktop.py' in command

    monkeypatch.setattr(shell_integration.sys, 'frozen', True, raising=False)
    frozen = shell_integration.print_command()
    assert frozen.endswith('" --print %*')
    assert 'desktop.py' not in frozen


def test_registering_the_menu_writes_both_verbs(monkeypatch):
    writes = []

    class DummyWinreg:
        HKEY_CURRENT_USER = object()

    monkeypatch.setattr(shell_integration, 'IS_WINDOWS', True)
    monkeypatch.setattr(shell_integration, '_winreg', lambda: DummyWinreg)
    monkeypatch.setattr(shell_integration, '_set_default',
                        lambda root, key, value: writes.append(('default', key, value)))
    monkeypatch.setattr(shell_integration, '_set_value',
                        lambda root, key, name, value: writes.append((name, key, value)))

    result = shell_integration.register_context_menu()
    assert result['ok'] is True
    assert shell_integration.COMBINE_KEY in [key for _kind, key, _value in writes]
    assert shell_integration.PRINT_KEY in [key for _kind, key, _value in writes]
    assert shell_integration.PRINT_LABEL in [value for _kind, _key, value in writes]
    assert any(value == shell_integration.print_command() for _kind, _key, value in writes)
    for key in (shell_integration.COMBINE_KEY, shell_integration.PRINT_KEY):
        players = [value for name, item, value in writes
                   if name == 'MultiSelectModel' and item == key]
        assert players == ['Player']


def test_print_menu_detection_reads_its_own_key(monkeypatch):
    class OpenedKey:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    class DummyWinreg:
        HKEY_CURRENT_USER = object()

        def OpenKey(self, root, subkey):
            assert subkey == shell_integration.PRINT_KEY
            return OpenedKey()

    monkeypatch.setattr(shell_integration, 'IS_WINDOWS', True)
    monkeypatch.setattr(shell_integration, '_winreg', lambda: DummyWinreg())
    assert shell_integration.print_menu_registered() is True


def test_read_documents_uses_the_action_in_its_error():
    with pytest.raises(Exception, match='print'):
        shell_integration.read_documents([], action='print')


# -------------------------------------------------------------- handoff queue

def test_a_print_file_is_drained_as_a_print_action(queue):
    desktop.queue_print([r'C:\a.pdf', r'C:\b.pdf'])
    assert desktop.take_pending() == [
        {'action': 'print', 'paths': [r'C:\a.pdf', r'C:\b.pdf']}]
    assert list(queue.glob('*')) == []  # consumed exactly once


def test_print_and_combine_stay_distinct_in_one_queue(queue):
    desktop.queue_combine([r'C:\a.pdf', r'C:\b.pdf'])
    desktop.queue_print([r'C:\c.pdf'])
    desktop.queue_error('no files arrived')
    found = desktop.take_pending()
    assert [item['action'] for item in found] == ['combine', 'print', 'error']
    assert found[1]['paths'] == [r'C:\c.pdf']
    assert desktop.take_pending() == []


def test_a_malformed_print_file_is_ignored_not_fatal(queue):
    (queue / '1-broken.print').write_text('not json', encoding='utf-8')
    (queue / '2-good.print').write_text(json.dumps(['a.pdf']), encoding='utf-8')
    assert desktop.take_pending() == [{'action': 'print', 'paths': ['a.pdf']}]


# ------------------------------------------------------------------- endpoint

def test_print_paths_sends_each_selected_file_once(desktop_client, tmp_path, monkeypatch):
    first = make_pdf(tmp_path / 'one.pdf', 1)
    second = make_pdf(tmp_path / 'two pages.pdf', 2)
    calls = []

    def fake_print(data, name, printer=None, **options):
        calls.append((data[:5], name, printer, options))
        return {'ok': True, 'printer': printer or 'Test Printer', 'pages': 2}

    monkeypatch.setattr(printing, 'print_pdf', fake_print)
    response = desktop_client.post('/api/system/print-paths',
                                   json={'paths': [first, second]})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body['printed'] == 2
    assert body['pages'] == 4
    assert [call[1] for call in calls] == ['one.pdf', 'two pages.pdf']
    assert all(call[0] == b'%PDF-' for call in calls)
    # Nothing was opened into the workspace by a print request.
    assert shared_engine.documents == {}


def test_a_printer_failure_names_the_file(desktop_client, tmp_path, monkeypatch):
    target = make_pdf(tmp_path / 'important.pdf')
    monkeypatch.setattr(printing, 'print_pdf',
                        lambda data, name, printer=None, **options:
                        {'ok': False, 'error': 'the printer is out of paper'})
    response = desktop_client.post('/api/system/print-paths', json={'paths': [target]})
    assert response.status_code == 409
    body = response.json()
    assert body['code'] == 'print_failed'
    assert 'important.pdf' in body['detail']
    assert 'out of paper' in body['detail']


def test_a_protected_pdf_explains_that_it_needs_opening(desktop_client, tmp_path, monkeypatch):
    locked = make_pdf(tmp_path / 'locked.pdf', encrypted=True)
    monkeypatch.setattr(printing, 'print_pdf',
                        lambda *args, **kwargs: pytest.fail('a locked PDF must not reach the printer'))
    response = desktop_client.post('/api/system/print-paths', json={'paths': [locked]})
    assert response.status_code == 409
    body = response.json()
    assert body['code'] == 'print_password_required'
    assert 'locked.pdf' in body['detail']
    assert 'Open it in KADOMA' in body['detail']


def test_a_missing_file_is_reported_before_any_print(desktop_client, tmp_path, monkeypatch):
    target = make_pdf(tmp_path / 'real.pdf')
    monkeypatch.setattr(printing, 'print_pdf',
                        lambda *args, **kwargs: pytest.fail('a missing file must stop the job'))
    response = desktop_client.post('/api/system/print-paths',
                                   json={'paths': [target, str(tmp_path / 'gone.pdf')]})
    assert 400 <= response.status_code < 500
    assert 'gone.pdf' in response.json()['detail']


def test_print_paths_is_desktop_only(client, tmp_path):
    target = make_pdf(tmp_path / 'one.pdf')
    response = client.post('/api/system/print-paths', json={'paths': [target]})
    assert response.status_code == 403
