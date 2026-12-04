# Installing KADOMA PDF

**Version 0.29.9 · Free · Offline · Windows x64 ready-to-run**

KADOMA PDF does not need an installer, an account, or administrator rights. Download it, run it, and open a PDF.

## 1. Windows — the quick way

1. Go to **https://github.com/darkgambit/kadoma_pdf/releases/latest**.
2. Download one of these:
   - `KADOMA-PDF-0.29.9-Windows-x64-standalone.exe` — one file, about 52 MB. Put it on your Desktop or in Downloads. No installation at all.
   - `KADOMA-PDF-0.29.9-Windows-x64-Setup.exe` — the traditional installer (about 38 MB). It installs **for your user only** in `%LOCALAPPDATA%\Programs\KADOMA PDF`, adds a Start menu shortcut, and offers a desktop icon. No administrator rights are needed.
   - `KADOMA-PDF-0.29.9-Windows-x64-portable.zip` — right-click → **Extract All**, open the `KADOMA` folder, then run `KADOMA.exe`.
3. Double-click the file. If Windows says **"Windows protected your PC"**, click **More info → Run anyway**. The build is not code-signed; check the hash first if you prefer (below). After running Setup.exe, launch KADOMA PDF from the Start menu.
4. Open a PDF with **File → Open**, or drag a PDF onto the window.

Nothing is installed system-wide, no background service is started, and no document is uploaded anywhere.

Optional, from inside the app:
- **Right-click a PDF in File Explorer → Combine with KADOMA PDF** or **Print with KADOMA PDF** — registered for your user account on first launch.
- **Be your default PDF app** — KADOMA opens Windows Settings so you can confirm the association yourself.

## 2. Verify the download (recommended once)

The published hashes are in [`SHA256SUMS.txt`](SHA256SUMS.txt) in this repository. In PowerShell, from the folder containing the EXE:

```powershell
Get-FileHash .\KADOMA-PDF-0.29.9-Windows-x64-standalone.exe -Algorithm SHA256
```

The `Hash` value must match the line for that filename in `SHA256SUMS.txt`. `certutil -hashfile <file> SHA256` works too.

## 3. Update or remove it

- **Update (standalone/portable):** download the new release and replace the old EXE or extracted folder. KADOMA does not store your documents; save your work before replacing it. If you installed with Setup.exe, download the new Setup.exe and run it over the old install.
- **Remove (standalone/portable):** delete the EXE or the extracted folder. If you used Setup.exe, remove it in **Settings → Apps → Installed apps → KADOMA PDF → Uninstall**.
- To remove the Explorer menu and default-app registration, open KADOMA → **Be your default PDF app** → **Remove the registration**.
- KADOMA keeps only small local state: a theme preference, a crash log under `%LOCALAPPDATA%\KADOMA\crash.log`, and temporary queue files for Explorer requests. No document text or passwords are written to the crash log.

## 4. Run from source (Windows, macOS or Linux)

You need **Python 3.11–3.13** (3.13 recommended), `pip`, and `git`.

```bash
git clone https://github.com/darkgambit/kadoma_pdf.git
cd kadoma_pdf
python -m venv .venv
```

Activate the environment:

```bash
# Windows
.venv\Scripts\activate
# macOS / Linux
source .venv/bin/activate
```

Install the core dependencies and start the browser preview:

```bash
pip install -r requirements.txt
python run_preview.py
```

Open **http://127.0.0.1:8000** in your browser. The preview binds only to your own machine. Saving over the original file is a desktop-only feature, so the preview offers Export instead.

To run the actual desktop window instead:

```bash
pip install -r requirements-desktop.txt -r requirements-dev.txt
python desktop.py
```

## 5. macOS — build it locally

There is no prebuilt macOS binary in this release. On the Mac you want to run it on:

```bash
git clone https://github.com/darkgambit/kadoma_pdf.git
cd kadoma_pdf
chmod +x build-macos.command
./build-macos.command
```

The APP and DMG appear in `dist/` and `release/`. They are **not Developer ID-signed or notarized**, so Gatekeeper may refuse to open them the first time. Right-click the app → **Open**, or clear the quarantine attribute:

```bash
xattr -dr com.apple.quarantine /path/to/KADOMA.app
```

Build on a native Mac for that Mac's architecture; an Intel build and an Apple Silicon build are separate.

## 6. Optional local components

| Component | Needed for | Notes |
|---|---|---|
| LibreOffice | Word / Excel / PowerPoint → PDF | Uses the source document's own print and layout settings. |
| Tesseract OCR | Make scanned pages searchable and editable | Install Tesseract and make sure it is on your PATH. |
| Nothing extra | Fonts, Arabic/RTL text, forms, editing, print | Fonts are bundled in the app. |

## 7. If something looks wrong

- **SmartScreen warning:** verify the hash, then choose **More info → Run anyway**.
- **Clicking text does nothing:** the page is probably a scan — press **Make it editable** to OCR it — or the PDF forbids editing; the app needs the owner password in that case.
- **No Save over original in the browser preview:** that is expected; use the desktop app, or Export.
- **Explorer right-click entries missing:** launch KADOMA once, then check **Be your default PDF app → registration status**.
- **Unexpected exit:** check `%LOCALAPPDATA%\KADOMA\crash.log` (Windows).
- **Anything else:** open an issue at https://github.com/darkgambit/kadoma_pdf/issues with the version, your OS, the steps, and a small PDF that reproduces it.
