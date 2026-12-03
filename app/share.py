"""Sharing a finished PDF: reveal it, copy it, or start an email with it.

Everything here touches the *local operating system*, so every entry point is
refused unless the app is running as the authenticated desktop shell. A browser
preview has no business reaching into the user's clipboard or mail client.

An important limitation, stated plainly because it is easy to promise more than
is delivered: a `mailto:` link **cannot carry an attachment**. RFC 6068 defines
no attachment parameter, and no mail client honours one. So there are two real
ways to email a document from here:

* `mail_draft()` opens the user's own mail client with the subject and body
  filled in. The file is placed on the clipboard and revealed in its folder, so
  attaching it is one paste or one drag.
* `mail_with_attachment()` opens a **compose window** in the user's own mail
  client with the PDF already attached and the recipient left empty, so the
  person sending it chooses who gets it.

The second one asks the mail client to compose the message rather than handing
it a finished `.eml`. A `.eml` opens in Outlook as a *received* message — a
read-only view with no recipient field — which is not a draft anybody can send.
Simple MAPI and the client's own command line both give a real compose window.

Neither sends anything by itself. Nothing leaves the machine unless the user
presses Send in their own client — this application has no mail credentials and
never asks for any.
"""
from __future__ import annotations

import base64
import ctypes
import os
import subprocess
import sys
import tempfile
import webbrowser
from email.message import EmailMessage
from pathlib import Path
from urllib.parse import quote

IS_WINDOWS = sys.platform == 'win32'
IS_MAC = sys.platform == 'darwin'
IS_LINUX = sys.platform.startswith('linux')

SHARE_DIR_NAME = 'KADOMA Share'


def share_dir() -> Path:
    """Stable folder for documents that have been prepared for sharing.

    Deliberately stable rather than random: if a user is asked to attach a file
    from their mail client, the path has to stay put long enough to find it.
    """
    target = Path(tempfile.gettempdir()) / SHARE_DIR_NAME
    target.mkdir(parents=True, exist_ok=True)
    return target


def _safe_stem(name: str) -> str:
    keep = [c for c in (name or 'document') if c.isalnum() or c in ' ._-']
    stem = ''.join(keep).strip().rstrip('.') or 'document'
    return stem[:120]


def prepare(data: bytes, name: str) -> dict:
    """Write an export into the share folder and describe it."""
    target = share_dir() / _safe_stem(name)
    if target.suffix.lower() != '.pdf':
        target = target.with_suffix('.pdf')
    target.write_bytes(data)
    return {'path': str(target), 'name': target.name, 'size': len(data),
            # What the draft says before anybody edits it. The dialog shows this
            # and sends it back, so there is one sentence, in one place.
            'defaultBody': DEFAULT_BODY}


def inside_share(path: str) -> Path | None:
    """Resolve `path`, but only if it is a file this module created.

    The path comes back from the interface, so it is treated as untrusted:
    without this check a crafted request could ask the desktop shell to reveal,
    copy or attach any file on the machine.
    """
    try:
        candidate = Path(path).resolve()
        root = share_dir().resolve()
    except (OSError, ValueError, TypeError):
        return None
    if candidate.parent != root or not candidate.is_file():
        return None
    return candidate


def reveal(path: str) -> dict:
    """Show the file in the system file manager, with the file selected."""
    target = inside_share(path)
    if not target:
        return {'ok': False, 'error': 'That file is not in the share folder.'}
    try:
        if IS_WINDOWS:
            # explorer returns a non-zero exit code even on success, so it is
            # deliberately not checked here.
            subprocess.Popen(['explorer', '/select,', str(target)])
        elif IS_MAC:
            subprocess.Popen(['open', '-R', str(target)])
        else:
            subprocess.Popen(['xdg-open', str(target.parent)])
        return {'ok': True}
    except Exception:
        return {'ok': False, 'error': 'The file manager could not be opened.'}


def copy_file(path: str) -> dict:
    """Put the file itself on the clipboard, as a pasteable file."""
    target = inside_share(path)
    if not target:
        return {'ok': False, 'error': 'That file is not in the share folder.'}
    if IS_WINDOWS:
        return _copy_file_windows(target)
    if IS_MAC:
        try:
            script = f'set the clipboard to (POSIX file "{target}")'
            subprocess.run(['osascript', '-e', script], check=True,
                           capture_output=True, timeout=15)
            return {'ok': True}
        except Exception:
            return {'ok': False, 'error': 'The clipboard could not be updated.'}
    return _copy_file_linux(target)


def _copy_file_windows(target: Path) -> dict:
    """CF_HDROP clipboard payload: the Windows "copy file" clipboard format.

    ctypes is used rather than a helper program so the build keeps no extra
    dependency. Every handle type is declared explicitly, because on 64-bit
    Python an undeclared return value is truncated to 32 bits and the handle
    silently becomes invalid.
    """
    try:
        import ctypes
        from ctypes import wintypes
    except ImportError:
        return {'ok': False, 'error': 'The clipboard is unavailable.'}

    GMEM_MOVEABLE, CF_HDROP = 0x0002, 15
    kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
    user32 = ctypes.WinDLL('user32', use_last_error=True)

    kernel32.GlobalAlloc.restype = ctypes.c_void_p
    kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalFree.argtypes = [ctypes.c_void_p]
    user32.SetClipboardData.restype = ctypes.c_void_p
    user32.SetClipboardData.argtypes = [wintypes.UINT, ctypes.c_void_p]
    user32.OpenClipboard.argtypes = [ctypes.c_void_p]
    user32.EmptyClipboard.argtypes = []

    class DROPFILES(ctypes.Structure):
        _fields_ = [('pFiles', wintypes.DWORD), ('pt', wintypes.POINT),
                    ('fNC', wintypes.BOOL), ('fWide', wintypes.BOOL)]

    # A file list is double-null terminated and stored as UTF-16.
    payload = (str(target) + '\0\0').encode('utf-16-le')
    offset = ctypes.sizeof(DROPFILES)
    handle = kernel32.GlobalAlloc(GMEM_MOVEABLE, offset + len(payload))
    if not handle:
        return {'ok': False, 'error': 'The clipboard could not be updated.'}
    pointer = kernel32.GlobalLock(handle)
    if not pointer:
        kernel32.GlobalFree(handle)
        return {'ok': False, 'error': 'The clipboard could not be updated.'}
    try:
        header = DROPFILES(pFiles=offset, fNC=False, fWide=True)
        ctypes.memmove(pointer, ctypes.byref(header), offset)
        ctypes.memmove(pointer + offset, payload, len(payload))
    finally:
        kernel32.GlobalUnlock(handle)

    if not user32.OpenClipboard(None):
        kernel32.GlobalFree(handle)
        return {'ok': False, 'error': 'Another program is holding the clipboard.'}
    try:
        user32.EmptyClipboard()
        if not user32.SetClipboardData(CF_HDROP, handle):
            kernel32.GlobalFree(handle)
            return {'ok': False, 'error': 'The clipboard could not be updated.'}
        # Ownership passed to the clipboard; freeing it here would corrupt the data.
    finally:
        user32.CloseClipboard()
    return {'ok': True}


def _copy_file_linux(target: Path) -> dict:
    """xclip/xsel can carry a file list as text/uri-list. Best effort only."""
    uri = target.as_uri()
    for command in (['xclip', '-selection', 'clipboard', '-t', 'text/uri-list'],
                    ['xsel', '--clipboard', '--input']):
        try:
            process = subprocess.Popen(command, stdin=subprocess.PIPE)
            process.communicate(uri.encode(), timeout=10)
            if process.returncode == 0:
                return {'ok': True}
        except Exception:
            continue
    return {'ok': False, 'error': 'Install xclip or xsel to copy files to the clipboard.'}


# What the draft says when nobody typed anything. One sentence, because a
# message with the file already attached needs no introduction — and it is
# the body the request asked for, word for word.
DEFAULT_BODY = "Please see the attached file"


def mailto_url(to: str = '', subject: str = '', body: str = '') -> str:
    query = []
    if subject:
        query.append('subject=' + quote(subject))
    if body:
        query.append('body=' + quote(body))
    # Note the absence of an attachment parameter: mailto has no such thing.
    return 'mailto:' + quote(to or '') + ('?' + '&'.join(query) if query else '')


def open_url(url: str) -> dict:
    try:
        if IS_WINDOWS:
            os.startfile(url)  # noqa: S606 - deliberate hand-off to the OS
        else:
            webbrowser.open(url)
        return {'ok': True}
    except Exception:
        return {'ok': False, 'error': 'No email program is configured for this action.'}


def mail_draft(path: str, to: str = '', subject: str = '', body: str = '') -> dict:
    """Open the user's mail client with a pre-filled draft.

    The file is also copied to the clipboard and revealed in its folder, so the
    attachment is one paste away — the honest workaround for mailto having no
    attachment support.
    """
    target = inside_share(path)
    if not target:
        return {'ok': False, 'error': 'That file is not in the share folder.'}
    if not subject:
        subject = f'PDF: {target.name}'
    if not body:
        body = DEFAULT_BODY
    result = open_url(mailto_url(to, subject, body))
    if not result.get('ok'):
        return result
    copied = copy_file(str(target))
    revealed = reveal(str(target))
    return {'ok': True, 'copied': bool(copied.get('ok')), 'revealed': bool(revealed.get('ok')),
            'attachmentSupported': False,
            'note': ('Your mail program cannot be given the file automatically, so it has been '
                     'copied to the clipboard and shown in its folder — paste or drag it in.')}


def eml_bytes(target: Path, to: str = '', subject: str = '', body: str = '') -> bytes:
    """Build a complete MIME message with the PDF attached.

    Separated from the sending step so the message can be built and inspected
    without a mail client being launched as a side effect.
    """
    message = EmailMessage()
    message['Subject'] = subject or f'PDF: {target.name}'
    if to:
        message['To'] = to
    message.set_content(body or DEFAULT_BODY)
    message.add_attachment(target.read_bytes(), maintype='application',
                           subtype='pdf', filename=target.name)
    return message.as_bytes()


# ------------------------------------------------------------- compose window
# The mail client is asked to *compose* a message with the file attached, and
# the recipient is left empty unless one was typed: the point is that the person
# sending it chooses who gets it.
#
# Simple MAPI would be the general way to do this, and it was tried first. It is
# not used because it cannot be trusted: on a machine whose default client is a
# Store app, MAPISendMail neither opens a window nor returns — it blocks. That is
# indistinguishable from a compose window somebody is slowly typing an address
# into, so the code cannot tell success from a hang, and a hang reported as
# success is worse than no feature. The clients' own command lines do return,
# and what they do is visible.

def _find_mail_program(*names: str) -> str | None:
    """Where a known mail client is installed, or None. No PATH guessing."""
    roots = [os.environ.get('ProgramFiles'), os.environ.get('ProgramFiles(x86)'),
             os.environ.get('ProgramW6432'), '/Applications']
    for name in names:
        for root in roots:
            if not root:
                continue
            candidate = Path(root) / name
            if candidate.exists():
                return str(candidate)
    return None


def outlook_command(exe: str, target: Path, to: str = '', subject: str = '',
                    body: str = '') -> list[str]:
    """The argument list Outlook needs for a message with the file attached.

    `/m` takes a mailto-style string and its query is what fills the subject and
    the body. An **empty address in front of the query** is accepted and leaves
    the To box empty, which is the whole point: the person sending the message
    chooses the recipient, and the message still says what it has to say.
    """
    query = (f'subject={quote(subject or f"PDF: {target.name}")}'
             f'&body={quote(body or DEFAULT_BODY)}')
    # The address is quoted too: a `?` or `&` typed into the To box would
    # otherwise start a query of its own and add fields (bcc=…) to the message.
    return [exe, '/c', 'ipm.note', '/m', f'{quote(to or "", safe="@.,;+-_")}?{query}', '/a', str(target)]


def _thunderbird_value(text: str) -> str:
    """A value that cannot end Thunderbird's quoted field early.

    Thunderbird's `-compose` string is `key='value',key='value'` and a value
    ends at the next straight quote, with no escape for one. An ordinary
    apostrophe ("Here's the contract") therefore cut the field short, and a
    crafted body could append its own `attachment='…'`. The typographic
    apostrophe reads the same in a message and is not a delimiter.
    """
    return (text or '').replace("'", '\u2019')


def thunderbird_compose_argument(target: Path, to: str = '', subject: str = '', body: str = '') -> str:
    """The single argument Thunderbird's `-compose` takes.

    The attachment is passed as a `file:` URL, which percent-encodes anything
    in the path — including an apostrophe in a user name — that would
    otherwise end the field.
    """
    parts = [f"to='{_thunderbird_value(to)}'" if to else '',
             f"subject='{_thunderbird_value(subject or f'PDF: {target.name}')}'",
             f"body='{_thunderbird_value(body or DEFAULT_BODY)}'",
             f"attachment='{Path(target).resolve().as_uri()}'"]
    return ','.join(part for part in parts if part)


def compose_with_outlook(target: Path, to: str = '', subject: str = '', body: str = '') -> dict:
    """Outlook's own command line: /c composes, /a attaches, /m fills the rest."""
    exe = _find_mail_program(r'Microsoft Office\root\Office16\OUTLOOK.EXE',
                             r'Microsoft Office\Office16\OUTLOOK.EXE',
                             r'Microsoft Office\root\Office15\OUTLOOK.EXE')
    if not exe:
        return {'ok': False, 'how': 'outlook'}
    try:
        subprocess.Popen(outlook_command(exe, target, to, subject, body))
        return {'ok': True, 'how': 'outlook'}
    except Exception:
        return {'ok': False, 'how': 'outlook'}


# ------------------------------------------------------ Outlook (classic) draft
# "Outlook (classic)" is the desktop program, OUTLOOK.EXE. The *new* Outlook
# (olk.exe) is a different application: it has no command line that attaches a
# file and no automation interface, so nothing here can put a PDF on one of its
# messages. Classic Outlook has both, and its automation interface can do the
# one thing its command line cannot: **save** the message, so it is a real item
# in the Drafts folder and still there if the window is closed.
#
# PowerShell drives it rather than pywin32 so the frozen build needs no extra
# package. Everything typed by the person travels in environment variables and
# never becomes part of the script text, so a subject or a message cannot run
# anything.

OUTLOOK_DRAFT_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
try { $outlook = New-Object -ComObject Outlook.Application }
catch { Write-Output 'KADOMA:NO_OUTLOOK'; exit 3 }
try {
    $mail = $outlook.CreateItem(0)
    $mail.Subject = $env:KADOMA_MAIL_SUBJECT
    if ($env:KADOMA_MAIL_TO) { $mail.To = $env:KADOMA_MAIL_TO }
    $placed = $false
    try {
        # Opening the inspector makes Outlook insert the person's signature;
        # the message is then written above it instead of replacing it.
        [void]$mail.GetInspector
        $signed = $mail.HTMLBody
        if ($signed -match '(?is)<body[^>]*>') {
            $text = [System.Net.WebUtility]::HtmlEncode($env:KADOMA_MAIL_BODY)
            $text = ($text -replace "`r?`n", '<br>').Replace('$', '$$')
            $mail.HTMLBody = $signed -replace '(?is)(<body[^>]*>)', ('$1<p>' + $text + '</p>')
            $placed = $true
        }
    } catch { $placed = $false }
    if (-not $placed) { $mail.Body = $env:KADOMA_MAIL_BODY }
    [void]$mail.Attachments.Add($env:KADOMA_MAIL_FILE)
    $mail.Save()
} catch { Write-Output ('KADOMA:FAILED ' + $_.Exception.Message); exit 4 }
try { $mail.Display($false); Write-Output 'KADOMA:OPENED' }
catch { Write-Output 'KADOMA:SAVED' }
"""

OUTLOOK_APP_PATHS = r'SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\OUTLOOK.EXE'


def find_classic_outlook() -> str | None:
    """Where classic Outlook (OUTLOOK.EXE) is installed, or None.

    Office registers the program under "App Paths" wherever it was installed
    (64-bit, 32-bit, Click-to-Run, a different drive), which the fixed folders
    tried by `compose_with_outlook` miss. Those folders stay as a fallback.
    """
    if IS_WINDOWS:
        try:
            import winreg
            views = (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY)
            for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
                for view in views:
                    try:
                        with winreg.OpenKey(hive, OUTLOOK_APP_PATHS, 0, winreg.KEY_READ | view) as key:
                            value, _kind = winreg.QueryValueEx(key, None)
                    except OSError:
                        continue
                    candidate = Path(os.path.expandvars(str(value).strip().strip('"')))
                    if candidate.is_file():
                        return str(candidate)
        except Exception:  # noqa: BLE001 - a registry problem must not stop sharing
            pass
    return _find_mail_program(r'Microsoft Office\root\Office16\OUTLOOK.EXE',
                              r'Microsoft Office\Office16\OUTLOOK.EXE',
                              r'Microsoft Office\root\Office15\OUTLOOK.EXE',
                              r'Microsoft Office\Office15\OUTLOOK.EXE')


def outlook_draft_environment(target: Path, to: str = '', subject: str = '', body: str = '') -> dict:
    """The four values the draft script reads. Data only, never script text."""
    return {'KADOMA_MAIL_FILE': str(Path(target).resolve()),
            'KADOMA_MAIL_TO': (to or '').strip(),
            'KADOMA_MAIL_SUBJECT': subject or f'PDF: {Path(target).name}',
            'KADOMA_MAIL_BODY': body or DEFAULT_BODY}


def outlook_draft_command() -> list[str]:
    """PowerShell with the fixed script, encoded so no quoting can go wrong."""
    root = os.environ.get('SystemRoot') or r'C:\Windows'
    exe = Path(root) / 'System32' / 'WindowsPowerShell' / 'v1.0' / 'powershell.exe'
    encoded = base64.b64encode(OUTLOOK_DRAFT_SCRIPT.encode('utf-16-le')).decode('ascii')
    return [str(exe) if exe.is_file() else 'powershell.exe', '-NoProfile', '-NonInteractive',
            '-ExecutionPolicy', 'Bypass', '-EncodedCommand', encoded]


def _run_outlook_draft(values: dict) -> str:
    """Run the draft script and return its one-line answer ('' if it gave none).

    Starting Outlook cold can take a while, hence the generous timeout; a run
    that never answers is reported as a failure, not as a draft.
    """
    environment = dict(os.environ)
    environment.update(values)
    try:
        finished = subprocess.run(outlook_draft_command(), env=environment, capture_output=True,
                                  text=True, timeout=90, stdin=subprocess.DEVNULL,
                                  creationflags=0x08000000)  # CREATE_NO_WINDOW
    except Exception:  # noqa: BLE001 - timeout, no PowerShell, anything else
        return ''
    for line in (finished.stdout or '').splitlines():
        if line.startswith('KADOMA:'):
            return line.strip()
    return ''


def outlook_classic_draft(path: str, to: str = '', subject: str = '', body: str = '') -> dict:
    """Create a draft in Outlook (classic) with the PDF attached.

    The draft is saved in the Drafts folder and opened, with the recipient
    empty unless one was typed. Nothing is sent. If Outlook's automation
    refuses (it does when Outlook runs as administrator and KADOMA does not),
    the message is opened through Outlook's command line instead — attached,
    but not yet saved — and the note says so.
    """
    target = inside_share(path)
    if not target:
        return {'ok': False, 'error': 'That file is not in the share folder.'}
    if not IS_WINDOWS:
        return {'ok': False, 'error': 'Outlook (classic) is a Windows program.'}
    exe = find_classic_outlook()
    answer = _run_outlook_draft(outlook_draft_environment(target, to, subject, body))
    if answer.startswith('KADOMA:OPENED'):
        return {'ok': True, 'attachmentSupported': True, 'how': 'outlook-classic', 'saved': True,
                'note': ('A draft with the PDF attached is open in Outlook and saved in your Drafts '
                         'folder. Choose the recipient and press Send — nothing has been sent yet.')}
    if answer.startswith('KADOMA:SAVED'):
        return {'ok': True, 'attachmentSupported': True, 'how': 'outlook-classic', 'saved': True,
                'note': ('A draft with the PDF attached was saved in your Outlook Drafts folder. '
                         'Open it there to choose the recipient and send it.')}
    if exe:
        try:
            subprocess.Popen(outlook_command(exe, target, to, subject, body))
            return {'ok': True, 'attachmentSupported': True, 'how': 'outlook-classic-window',
                    'saved': False,
                    'note': ('A new Outlook message opened with the PDF attached. It is not in Drafts '
                             'yet — press Ctrl+S in the message to keep it as a draft.')}
        except Exception:  # noqa: BLE001
            pass
        return {'ok': False, 'error': 'Outlook (classic) is installed but did not accept the draft. '
                                      'Open Outlook once, then try again.'}
    return {'ok': False, 'error': 'Outlook (classic) was not found on this computer. The new Outlook '
                                  'cannot be handed an attachment — use “New email with this PDF '
                                  'attached” or “Copy the file” instead.'}


def compose_with_thunderbird(target: Path, to: str = '', subject: str = '', body: str = '') -> dict:
    exe = _find_mail_program('Mozilla Thunderbird/thunderbird.exe', 'Thunderbird.app/Contents/MacOS/thunderbird')
    if not exe:
        return {'ok': False, 'how': 'thunderbird'}
    try:
        subprocess.Popen([exe, '-compose', thunderbird_compose_argument(target, to, subject, body)])
        return {'ok': True, 'how': 'thunderbird'}
    except Exception:
        return {'ok': False, 'how': 'thunderbird'}


def mail_with_attachment(path: str, to: str = '', subject: str = '', body: str = '') -> dict:
    """Open a compose window with the PDF already attached.

    Tried in order: Outlook's command line, then Thunderbird's. Each one gives a
    real message being written, with an empty recipient unless one was typed.
    Only if neither is installed does it fall back to writing an `.eml` — which
    most clients show as a received message rather than a draft, but which at
    least carries the file and can be forwarded.
    """
    target = inside_share(path)
    if not target:
        return {'ok': False, 'error': 'That file is not in the share folder.'}

    for attempt in (compose_with_outlook, compose_with_thunderbird):
        result = attempt(target, to, subject, body)
        if result.get('ok'):
            return {'ok': True, 'attachmentSupported': True, 'how': result['how'],
                    'note': ('A new message opened with the PDF attached. Choose the recipient '
                             'and press Send — nothing has been sent yet.')}

    try:
        draft = target.with_suffix('.eml')
        draft.write_bytes(eml_bytes(target, to, subject, body))
    except Exception:
        return {'ok': False, 'error': 'The email draft could not be created.'}
    opened = open_url(str(draft)) if IS_WINDOWS else _open_path(draft)
    if not opened.get('ok'):
        return {'ok': False, 'error': 'The email draft was created but no mail program opened it.',
                'path': str(draft)}
    return {'ok': True, 'attachmentSupported': True, 'draft': str(draft), 'how': 'eml',
            'note': ('A draft with the PDF attached was handed to your mail program. If it opens '
                     'as a message rather than a draft, press Reply or Forward to address it.')}


def _open_path(target: Path) -> dict:
    try:
        if IS_MAC:
            subprocess.Popen(['open', str(target)])
        else:
            subprocess.Popen(['xdg-open', str(target)])
        return {'ok': True}
    except Exception:
        return {'ok': False, 'error': 'No program is registered for this file type.'}


def methods() -> dict:
    """What sharing can actually do on this machine, so the interface can be honest."""
    return {
        'reveal': IS_WINDOWS or IS_MAC or IS_LINUX,
        'copyFile': IS_WINDOWS or IS_MAC or bool(_has_linux_clipboard()),
        'mailDraft': IS_WINDOWS or IS_MAC or IS_LINUX,
        'mailAttachment': IS_WINDOWS or IS_MAC or IS_LINUX,
        'outlookClassic': bool(IS_WINDOWS and find_classic_outlook()),
        'folder': str(share_dir()),
    }


def _has_linux_clipboard() -> str | None:
    from shutil import which
    return which('xclip') or which('xsel')
