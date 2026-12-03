"""One-step Windows build: everything the release checklist asks for before
and after `build.py`, so building the EXE is one double-click on BUILD-EXE.cmd.

    BUILD-EXE.cmd          tests, then the stand-alone EXE and the portable ZIP
    BUILD-EXE.cmd fast     no tests, stand-alone EXE only (the quickest way)

What it does, in order:
  1. checks that this Python can build (PyInstaller, PyMuPDF, pywebview) and
     installs the requirements if something is missing;
  2. runs the test suite (skipped by `fast`);
  3. moves the previous dist\KADOMA and dist\KADOMA.exe aside, so PyInstaller
     never has to delete them (the step that used to fail);
  4. moves the previous version's files in release\ into release\archive-<old>\;
  5. runs scripts\build.py, which self-tests each executable it produces;
  6. tidies SHA256SUMS.txt and opens the release folder with the new EXE selected.

Nothing is deleted: older builds are renamed or moved, never removed.
"""
from __future__ import annotations

import importlib.util
import re
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app import __version__  # noqa: E402

NEEDED = {'PyInstaller': 'pyinstaller', 'fitz': 'PyMuPDF', 'webview': 'pywebview',
          'fastapi': 'fastapi', 'pytest': 'pytest'}


def say(text: str = '') -> None:
    print(text, flush=True)


def step(number: int, text: str) -> None:
    say(f'\n[{number}/6] {text}')


def stop(text: str) -> 'None':
    say(f'\nSTOPPED: {text}')
    raise SystemExit(1)


def missing_packages() -> list[str]:
    return [package for module, package in NEEDED.items() if importlib.util.find_spec(module) is None]


def ensure_packages() -> None:
    missing = missing_packages()
    if not missing:
        say('   everything needed is installed')
        return
    say(f'   missing: {", ".join(missing)} - installing the requirements (needs internet)')
    result = subprocess.run([sys.executable, '-m', 'pip', 'install', '-r', 'requirements-desktop.txt',
                             '-r', 'requirements-dev.txt'], cwd=ROOT)
    if result.returncode or missing_packages():
        stop('the build requirements could not be installed. Check the internet connection and run again.')


def free_name(folder: Path, stem: str, suffix: str = '') -> Path:
    candidate = folder / f'{stem}{suffix}'
    count = 2
    while candidate.exists():
        candidate = folder / f'{stem}-{count}{suffix}'
        count += 1
    return candidate


def move_previous_build_aside() -> None:
    dist = ROOT / 'dist'
    stamp = time.strftime('%Y%m%d-%H%M%S')
    moved = False
    for name, suffix in (('KADOMA', ''), ('KADOMA.exe', '.exe')):
        current = dist / name
        if not current.exists():
            continue
        target = free_name(dist, f'KADOMA-before-{__version__}-{stamp}', suffix)
        try:
            current.rename(target)
        except OSError:
            stop(f'{current} is in use. Close KADOMA PDF (and any Explorer window showing that folder) and run again.')
        say(f'   {name} -> {target.name}')
        moved = True
    if not moved:
        say('   no previous build in dist')


def archive_older_releases() -> None:
    release = ROOT / 'release'
    if not release.is_dir():
        say('   no release folder yet')
        return
    pattern = re.compile(r'^KADOMA-PDF-(\d+(?:\.\d+)+)-')
    moved = 0
    for file in sorted(release.iterdir()):
        match = pattern.match(file.name) if file.is_file() else None
        if not match or match.group(1) == __version__:
            continue
        archive = release / f'archive-{match.group(1)}'
        archive.mkdir(exist_ok=True)
        target = free_name(archive, file.stem, file.suffix)
        try:
            file.rename(target)
        except OSError:
            stop(f'{file.name} is in use and could not be archived. Close it and run again.')
        say(f'   {file.name} -> {archive.name}\\')
        moved += 1
    if not moved:
        say('   nothing older to archive')


def tidy_checksums() -> None:
    """Drop manifest lines for files that were archived out of release\\."""
    sums = ROOT / 'release' / 'SHA256SUMS.txt'
    if not sums.is_file():
        return
    kept = [line for line in sums.read_text(encoding='utf-8').splitlines()
            if line.partition('  ')[2] and (sums.parent / line.partition('  ')[2]).is_file()]
    sums.write_text(''.join(line + '\n' for line in kept), encoding='utf-8', newline='\n')


def main() -> None:
    fast = any(argument.lower().lstrip('-/') == 'fast' for argument in sys.argv[1:])
    started = time.time()
    say(f'KADOMA PDF {__version__} - Windows build ({"fast: EXE only, no tests" if fast else "full: tests, EXE and portable ZIP"})')
    say(f'Python: {sys.executable}')
    if sys.platform != 'win32':
        stop('the EXE can only be built on Windows.')

    step(1, 'Checking the build tools')
    ensure_packages()

    step(2, 'Running the tests' + (' - skipped (fast)' if fast else ' (a few minutes)'))
    if not fast:
        if subprocess.run([sys.executable, '-m', 'pytest', 'tests', '-q', '-x'], cwd=ROOT).returncode:
            stop('a test failed, so nothing was built. The failure is shown above. '
                 '"BUILD-EXE.cmd fast" builds without the tests.')

    step(3, 'Moving the previous build aside')
    move_previous_build_aside()

    step(4, 'Archiving older release files')
    archive_older_releases()

    step(5, 'Building (this is the long part)')
    mode = 'onefile' if fast else 'both'
    if subprocess.run([sys.executable, 'scripts/build.py', '--mode', mode], cwd=ROOT).returncode:
        stop('the build failed. The reason is shown above.')

    step(6, 'Finishing')
    tidy_checksums()
    exe = ROOT / 'release' / f'KADOMA-PDF-{__version__}-Windows-x64-standalone.exe'
    if not exe.is_file():
        stop(f'the build reported success but {exe.name} is not in the release folder.')
    minutes = (time.time() - started) / 60
    say(f'\nDONE in {minutes:.1f} minutes.')
    say(f'Your EXE:  {exe}')
    say(f'           {exe.stat().st_size / 1024 / 1024:.1f} MB - copy it anywhere and double-click it.')
    try:
        subprocess.Popen(['explorer', '/select,', str(exe)])
    except OSError:
        pass


if __name__ == '__main__':
    main()
