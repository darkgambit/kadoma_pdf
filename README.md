# KADOMA PDF

**A free, offline-first PDF workspace for Windows — edit text directly on the page, fill forms, combine and reorganise files, and print, without sending your documents anywhere.**

Current release: **0.29.9** · License: **GNU AGPL-3.0-or-later** · No account, no subscription, no telemetry.

> KADOMA PDF is an independent application. It is not Adobe Acrobat and does not reproduce Acrobat's interface or feature set.

> **New here?** Follow the step-by-step [installation guide](INSTALL.md). On Windows the short version is: download the standalone EXE from Releases and double-click it — no installer, account or administrator rights needed.

## Download (free)

Go to **[Releases](https://github.com/darkgambit/kadoma_pdf/releases)** and take the latest one:

| Asset | What it is |
|---|---|
| `KADOMA-PDF-0.29.9-Windows-x64-standalone.exe` | Single file. Copy it anywhere and run it. |
| `KADOMA-PDF-0.29.9-Windows-x64-Setup.exe` | Traditional installer: per-user install, Start menu shortcut, optional desktop icon, uninstall via Settings. |
| `KADOMA-PDF-0.29.9-Windows-x64-portable.zip` | Folder build; starts faster and is easy to unpack on a USB drive. |
| `KADOMA-PDF-0.29.9-source.zip` | Complete source and tests. |
| `KADOMA-PDF-Getting-Started.pdf` | Printed guide. |

Windows may show a SmartScreen warning because the executables are not code-signed. The builds are reproducible from the source here; SHA-256 hashes for all five files are in [`SHA256SUMS.txt`](SHA256SUMS.txt).

Ready-made binaries are **Windows x64 only**. macOS and other platforms can be built from source; see below.

## What you can do

- **Edit text in place** — click any line and type over it. The floating box on the page has Sans / Serif / Mono, size in points, **Bold**, **Italic** and colour; the tools panel has the same controls. Style-only changes are written into the PDF. Enter applies, Esc cancels, clearing the box deletes the line.
- **Add text and images**, stamps, links, dates, headers and footers, page numbers and Bates numbering, watermarks, attachments and bookmarks.
- **Review and comment** — sticky notes, highlight, underline, strikethrough, text boxes, freehand drawing, shapes and arrows, with a comments list that holds replies and review status. Everything is a standard PDF annotation, so other readers show it.
- **Fill and prepare forms** — Scans a document for likely fields and creates real AcroForm widgets; Fill & Sign works in the app and in other readers.
- **Combine, split, organize** — merge PDFs, images, text/HTML and optionally Office files; choose page ranges, reorder, insert or append; rotate, extract, duplicate, crop and delete pages.
- **Right-click from File Explorer** — Combine or Print selected PDFs from Windows Explorer.
- **OCR and scans** — make a scanned page searchable locally, then click its text to edit. Arabic, Hebrew, Persian and Urdu are shaped and laid out right-to-left.
- **Protect, compare, reduce size**, change page size, save over the original safely, and export.
- **Read comfortably** — all pages in one scrolling column, multiple documents open, dark/light theme, zoom controls, and a printer-aware print dialog with pages, copies, paper and orientation.
- **Privacy by design** — all processing is local. The app has no account system, no analytics and no cloud storage. An optional AI feature only calls a provider if you configure an endpoint and key yourself.

See [`FEATURES.md`](FEATURES.md) for the full feature list and [`docs/ACROBAT-PARITY.md`](docs/ACROBAT-PARITY.md) for what is and is not Acrobat-equivalent.

## Known limits

- Text editing works **one visual line at a time**; there is no whole-document reflow after a change.
- A **scan has no text layer** until you run local OCR; then its lines can be clicked.
- A PDF whose owner forbids editing needs the **owner password**; the app will say why instead of ignoring the click.
- **Office → PDF** conversion needs LibreOffice installed locally; **OCR** needs Tesseract installed locally.
- The shipped binaries are **Windows x64**. No installer or macOS binary is included in this release.
- Formatting substitution uses bundled sans/serif/mono fallback fonts; it is not font-identical to the original document.

## Run from source

Python 3.11–3.13 (3.13 recommended):

```bash
python -m venv .venv
# Windows:
.venv\Scripts\activate
# macOS / Linux:
. source .venv/bin/activate

pip install -r requirements.txt
python run_preview.py
```

Then open <http://127.0.0.1:8000>. The browser preview is for development: it never binds a public interface, and saving to the original file is desktop-only.

For the native desktop shell, install the extra dependencies and run `desktop.py`:

```bash
pip install -r requirements-desktop.txt -r requirements-dev.txt
python desktop.py
```

## Build your own binaries

- Windows: `build-windows.cmd` (creates the standalone EXE and portable ZIP in `release/`).
- macOS: `build-macos.command` on a native Mac for that Mac's architecture.

Both use `scripts/build.py` and `kadoma.spec` with PyInstaller. Run the tests first:

```bash
pip install -r requirements-dev.txt
python -m pytest tests/ -q
```

## Repository layout

| Path | Purpose |
|---|---|
| `app/` | Engine, HTTP API, desktop UI (HTML/CSS/JS), import/export helpers. |
| `tests/`, `scripts/` | Test suite and verification harnesses. |
| `desktop.py` | Native Windows/macOS shell and single-instance handoff. |
| `docs/` | Getting Started guide and Acrobat comparison. |
| `assets/` | Bundled fonts and third-party licence texts. |
| `kadoma.spec`, `scripts/build.py` | PyInstaller build recipes. |

## Licence and credits

Original code is **GNU AGPL-3.0-or-later** — see [`LICENSE`](LICENSE). The app bundles third-party components with their own licences, including PyMuPDF/MuPDF; read [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md) before commercial or closed-source distribution. The bundled Inter font is SIL OFL.

Issues and contributions are welcome. Please include the version, platform and a small reproducible PDF when reporting a defect.
