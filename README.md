<p align="center">
  <img src="logo.png" alt="Slitra logo" width="140">
</p>

<h1 align="center">Slitra — Coil Slitting Optimizer</h1>

<p align="center">
  <img src="https://img.shields.io/badge/version-4.2.1-blue" alt="Version 4.2.1">
  <img src="https://img.shields.io/badge/platform-Windows%2010%2F11%2064--bit-lightgrey" alt="Platform: Windows 10/11 64-bit">
  <img src="https://img.shields.io/badge/python-3.11%2B-3776AB" alt="Python 3.11+">
  <img src="https://github.com/abdalhamedhahmed/Siltra/actions/workflows/build-installer.yml/badge.svg" alt="Build Windows Installer">
</p>

**Slitra** is a Windows desktop application for coil slitting optimization, built for **ZAT AL-EMAD FACTORY**. It finds the best strip combinations for a coil, calculates material weight and theoretical length, prints professional job order PDFs, and keeps track of job orders and coil stock — all in one place, with a local SQLite database that never loses data.

---

## Table of Contents

- [Features](#features)
- [Installation](#installation)
- [How It Works](#how-it-works)
- [Keyboard Shortcuts](#keyboard-shortcuts)
- [Data Locations & Safety](#data-locations--safety)
- [Running from Source](#running-from-source)
- [Running the Tests](#running-the-tests)
- [Building the Windows Installer](#building-the-windows-installer)
- [Project Structure](#project-structure)
- [Tech Stack](#tech-stack)
- [In-App Updates](#in-app-updates)
- [Release Notes](#release-notes)
- [Copyright](#copyright)

---

## Features

### Slitting optimizer

- Finds every valid strip combination for **1 to 7 strip sizes** against a coil width, with configurable **minimum / maximum scrap** in mm and an optional **"At least one of each size"** rule.
- Uses exact integer arithmetic (0.01 mm precision) and prunes the search, so results are fast and exact.
- Calculations run in a **background thread** with live progress and a **Cancel** button — the UI never freezes.
- Handles very large result sets (up to **1,000,000 combinations**) and clearly labels results when the search stops at the limit.
- When no combination is possible, Slitra explains why and offers a **one-click suggestion** (for example, adjusting the scrap maximum).

### Working with results

- Sortable, filterable results table: sort by any column, filter by quantity of each size, number of strips, or scrap range.
- Step through combinations with the arrow keys or Alt+Left / Alt+Right; the **Selected Combination** area shows the strip plan, knife positions, weights and a visual strip bar.
- **Pin** combinations to memory and **compare up to 4 plans side by side**.
- **History** keeps the last results (up to 20 entries) so you can return to an earlier calculation without recalculating.
- Export is only allowed while the inputs still match the calculation the results came from.

### Material weight calculation

- Theoretical length: `weight × 1000 / (width × thickness × density)` — shown per coil and as the average per coil.
- Material types: **HR, CR, GI, GL, PPCR, CRBA** (steel, density 7.85 g/cm³).
- Thickness range: **0.10 – 12.00 mm**.
- Weight per strip, total strip weight, scrap weight per coil and total scrap weight, with a weight balance check.

### Job orders & PDF export

- **Initial Job Order** exports a **DRAFT** PDF without touching the database.
- **Final Job Order** saves the calculation and plan to the database and creates a numbered job order (**`JO-YYYY-NNNN`**) — the PDF carries the job number.
- The PDF includes job details, the coil list, the strip plan with a visual diagram, **knife positions**, a **knife sheet** with per-knife positions, clearance and shim stack, and a signature block.
- A **Job Orders** browser lists all job orders and lets you load a job's parameters back into the inputs, **mark a planned job as Done** (stock is debited atomically), or **cancel** it.

### Inventory & stock

- **Receive** consignments of coils with thickness, width, weight and notes — quick add, paste from Excel, fill-down.
- **Stock** tab with remaining weight per coil, reserved weight for planned jobs, status (full / low / empty), filters, sorting, movement history and **CSV export**. Consignments can be archived and restored.
- **Withdraw / Return** stock for one or many coils — all-or-nothing transactions, with a warning if a withdrawal would break an open job order.
- **From stock…** fills the inputs from coils already in stock; a final job order then uses exactly those coils.
- Stock can never go negative, and a coil can never hold more than the weight it was received with.

### Presets

- Save the current input parameters as a JSON preset and load them again later (or restore an earlier calculation from History).

### Data safety by design

- Everything is stored in one **SQLite** database with **WAL** journaling and `synchronous=FULL`.
- **Nothing is ever deleted**: deleting rows is blocked by database triggers; consignments are archived instead.
- The **stock ledger and event log are append-only**; coil identity and calculation inputs can never change.
- Stock movements, job completion and consignment entry are **all-or-nothing transactions**.
- **Verified automatic backups** (at most one per 24 hours, integrity-checked, newest 30 kept).
- Exporting a draft, or changing inputs, never modifies the database.

---

## Installation

1. Download **`SlitraSetup-4.2.1.exe`** from the [Releases](../../releases) page.
2. Run the installer. Windows will ask for administrator permission.
3. Launch **Slitra** from the Start Menu or the desktop shortcut.

**Requirements:** Windows 10 or 11 (64-bit). No separate Python installation is needed.

### Upgrading

- Upgrading keeps your data. Before new binaries are installed, the existing database (`slitra.db`, plus `-wal` / `-shm` if present) is backed up to `C:\ProgramData\Slitra\data\backups\`.
- Uninstalling never removes your data.
- On a first install, the installer creates only the normal data folder and never renames or replaces an existing data folder.

---

## How It Works

1. **Enter the inputs** in the left panel:
   - **Consignment** (auto-filled from the material type, or type your own; recent names autocomplete).
   - **Material type** and **Thickness (mm)** — used for theoretical length and weights.
   - **Number of coils** and **Coil weight(s)** — press `Insert` / `F2` or click **Edit…** to open the coil weights window (per-coil weights, paste from Excel, fill down). For one coil the weight is typed inline.
   - **Coil width (mm)** and **Strip sizes count** (0–7) with a width for each size.
   - **Scrap range (mm)** — minimum and maximum scrap, and optionally *At least one of each size*.
   - Or click **From stock…** to fill the inputs from coils already in the inventory.
2. **Calculate** (`Calculate`) — combinations are ranked by least scrap, then by fewest strips.
3. **Pick a formula** in the Results table. The Selected Combination area shows the plan, knife positions and weights.
4. **Export Job Order**:
   - Choose **Initial Job Order** in the top bar to save a **draft PDF** (nothing saved to the database), or
   - Choose **Final Job Order** to save the job order and get a job number in the PDF.
5. **View Job Orders** to load, complete (debiting stock) or cancel job orders; **Inventory** to receive coils, see stock and withdraw or return material.

---

## Keyboard Shortcuts

| Shortcut | Action |
| --- | --- |
| `Insert` / `F2` | Open the coil weights window |
| `F1` | Show the keyboard shortcuts help |
| `Up` / `Down` | Previous / next combination in the table |
| `Alt+Left` / `Alt+Right` | Previous / next combination |
| Click column header | Sort the combinations (click again to reverse) |
| Click row | Select a combination for details and export |
| `Ctrl+V` (in coil weights) | Paste an Excel column into the coil weights |
| `Ctrl+Return` (in coil weights) | Apply the coil weights and close the window |

---

## Data Locations & Safety

| Item | Path |
| --- | --- |
| Database (installed app) | `%PROGRAMDATA%\Slitra\data\slitra.db` |
| Database (running from source) | `C:\Slitra\data\slitra.db` |
| Automatic backups | `<data folder>\backups\` |
| Logs (installed app) | `%LOCALAPPDATA%\Slitra\slitra.log` |

- **Never commit or bundle a `.db` file.** The installer excludes `*.db`, `*.db-wal`, `*.db-shm` and `*.sqlite`, and `.gitignore` blocks them.
- **Never change the installer `AppId`** (`{8F4C2E9A-7B31-4D5F-A6C0-1E9D4B8A7301}`) in `installer.iss` — it is what makes upgrades replace the previous version while preserving data.
- Automatic backups run when the database is opened or closed if the newest backup is at least 24 hours old. Each backup is taken with SQLite's online backup API and verified with `PRAGMA integrity_check`.

---

## Running from Source

**Prerequisites:** 64-bit Python 3.11+ (the CI build uses Python 3.14) on Windows.

```bat
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
.venv\Scripts\python slitra_controller.py
```

Or launch the same entry point the frozen EXE uses (also sets up the log file):

```bat
.venv\Scripts\python launcher.py
```

> When running from source, the database is created at `C:\Slitra\data\slitra.db`.

---

## Running the Tests

The test suite runs the real window and controller against temporary databases (Qt in offscreen mode):

```bat
.venv\Scripts\python -m pytest tests\ -v
```

- **115 tests** cover the calculation engine, input rules, export guards, PDF generation, job orders, inventory/stock transactions, the results model, database recovery/migration and the in-app updater and UI flows.
- **3 PDF content tests require Poppler's `pdftotext` and `pdfinfo` on `PATH`.** They are skipped automatically when those tools are missing (the GitHub Actions workflow skips them for the same reason).

---

## Building the Windows Installer

**Prerequisites**

1. 64-bit Python 3.11+ with the packages from `requirements.txt` installed in `.venv` (`PySide6`, `reportlab`, `pillow`, `pyinstaller`, `pytest`).
2. **Inno Setup 6 or 7** (`ISCC.exe`) — the build script looks in the standard Program Files locations and on `PATH`.

**Build**

```bat
cmd /c "build.bat < nul"
```

The script:

1. Removes `build\` and `dist\`, then freezes the app with PyInstaller (`slitra.spec`, onedir build, entry point `launcher.py`).
2. Compiles `installer.iss` with Inno Setup.

**Outputs**

| Output | Path |
| --- | --- |
| Frozen application | `dist\Slitra\Slitra.exe` |
| Windows installer | `installer_output\SlitraSetup-4.2.1.exe` |

The GitHub Actions workflow **Build Windows Installer** (`.github/workflows/build-installer.yml`) runs the tests, builds the EXE and installer on `windows-latest`, and uploads the installer as an artifact on pushes to `main`, tags `v*`, and manual runs. On a `v*` tag it also creates `update.json` (version, installer URL, SHA-256, size) and publishes a GitHub Release with the installer and `update.json` — that release is what the in-app updater reads. The release changelog comes from the matching `### v<version>` section of this README.

See [`BUILD.txt`](BUILD.txt) for the full build and installer safety rules.

---

## Project Structure

| File | Responsibility |
| --- | --- |
| `launcher.py` | Frozen EXE entry point: AppUserModelID, icon, stdout/stderr and unhandled exceptions redirected to `%LOCALAPPDATA%\Slitra\slitra.log`. |
| `slitra_controller.py` | Controller: connects window signals to logic, runs calculations on a worker thread, validates inputs, handles export, presets, job orders, inventory and the in-app updater. |
| `slitra_update.py` | In-app update logic (no Qt): version parsing, release manifest validation, verified installer download (SHA-256), and elevated installer launch. This module has no widget dependencies. |
| `slitra_window.py` | Pure UI: main window, input panel, results panel/table model, dialogs (coil weights, filter, compare, shortcuts, job orders), widgets, palette. |
| `slitra_inventory.py` | Inventory window (Stock / Receive / Withdraw–Return tabs) and the *Recall from Stock* dialog. |
| `core.py` | Calculation engine: combination search, validation, theoretical length. |
| `material_calc.py` | Material density table and weight calculations (pure math, no Qt). |
| `view_models.py` | Pure view-model builders: plan view model, knife positions (single source for screen and PDF). |
| `state.py` | `MemoryStore` for pinned combinations. |
| `slitra_db.py` | SQLite data layer: schema, safety triggers, consignments/coils, stock ledger, calculations, jobs, events, backups. |
| `reports.py` | Builds the report data and hands it to the PDF renderer. |
| `job_order_pdf.py` | ReportLab canvas renderer for the Job Order PDF (draft / final / cancelled, knife sheet). |
| `app_info.py` | Application metadata: name, version, developer, factory, defaults, history limits, update manifest URL. |
| `slitra.spec` | PyInstaller spec (onedir, windowed, bundled `logo.png` and `slitra.ico`). |
| `installer.iss` | Inno Setup script: install layout, icons, upgrade backup and first-install data handling. |
| `build.bat` | One-command build: PyInstaller → Inno Setup. |
| `tests/` | pytest suite (`test_stage1.py`, `test_stage2.py`, `test_update.py`) with shared helpers. |

**Architecture in one line:** the window emits signals and displays view models; the controller owns all business logic and talks to `core`, `reports` and the database. `core.py`, `material_calc.py`, `view_models.py`, `state.py`, `slitra_db.py` and `job_order_pdf.py` have no widget dependencies.

---

## Tech Stack

- **Python 3.11+** (CI uses 3.14)
- **PySide6** — Qt 6 desktop UI
- **SQLite** (Python standard library `sqlite3`) — local database with WAL and triggers
- **ReportLab** — Job Order PDF rendering
- **Pillow** — image handling (bundled and used by ReportLab)
- **PyInstaller** — Windows executable
- **Inno Setup** — Windows installer
- **pytest** — test suite

---

## In-App Updates

Slitra checks for a newer release on startup (after 3 seconds) and every 24 hours:

```text
https://github.com/abdalhamedhahmed/Siltra/releases/latest/download/update.json
```

The release workflow generates `update.json` on every `v*` tag and publishes it together with `SlitraSetup-<version>.exe` in a GitHub Release. The manifest contains the version, installer URL, installer size and SHA-256 checksum.

When a newer version is found:

1. An in-app **Update Available** prompt shows the new version, release notes and installer size, with **Update Now** and **Later** buttons (offered once per version per session).
2. **Update Now** opens a progress window with a progress bar while the installer downloads to `%LOCALAPPDATA%\Slitra\updates\` (no admin rights needed for the download). The download can be cancelled before it finishes.
3. The downloaded EXE is verified against the manifest's size and SHA-256; a mismatch removes the partial file and shows an error while the app keeps working.
4. Slitra launches the verified installer with `/SILENT /CLOSEAPPLICATIONS /NORESTART /RELAUNCH=1` (elevation via UAC if needed), closes itself, and the installer:
   - backs up `slitra.db` (+ `-wal` / `-shm`) to `data\backups\` before replacing files (upgrade path),
   - installs the new version in place using the same AppId,
   - starts the new `Slitra.exe` again as the original (non-elevated) user.

If Windows cancels the installer launch or the download fails, Slitra stays open and shows the reason so the user can retry later. No network access and no other data is sent; update check failures are silently ignored. The legacy plain-text `latest_version.txt` remains in the repository for older 4.1.1 installations.

---

## Release Notes

### v4.2.1

- **Critical data-update fix:** the installer no longer renames an existing `%PROGRAMDATA%\Slitra\data` folder to `data_old_<timestamp>` or creates a replacement empty database. Every update keeps `slitra.db` at the same permanent location and backs it up before installing.
- **Upgrade detection:** an existing `slitra.db`, data folder, program directory or uninstall entry is treated as an upgrade even when the registry entry is missing.
- **Automatic recovery for the 4.2.0 installer bug:** on startup 4.2.1 safely detects an intact database accidentally left in `data_old_*`, verifies SQLite integrity, makes a backup of any empty live database, and restores the real database without deleting or renaming the old folder.
- **Database migration framework:** `SlitraDB._migrate()` now advances `PRAGMA user_version` transactionally and provides forward-only future migrations. Adding a new table, column or backfill in later releases will preserve all existing jobs, stock and history.
- Existing 4.2.0 databases advance to schema 2 when the application starts. Migration is idempotent and is not rerun when schema 2 is already active.

### v4.2.0

- **In-app updater:** when a newer release is published, Slitra shows an in-app notification with **Update Now** / **Later**. **Update Now** shows a download progress bar, verifies the installer's size and SHA-256 against the release manifest, runs the installer silently, backs up the database, and reopens Slitra automatically with the new version.
- Release workflow publishes `update.json` and the installer as a GitHub Release on `v*` tags; the app reads `releases/latest/download/update.json`.
- New `slitra_update.py` module and `tests/test_update.py` (46 tests: version/manifest validation, verified download, cancellation, installer launch, UI progress and flow). Total suite: **115 tests** (112 run + 3 Poppler PDF content tests skipped when Poppler is not installed).
- `slitra_controller.py`: update check now uses the release manifest and the in-app download/install flow; previous `latest_version.txt` check remains only for older installs.
- `installer.iss`: after a silent in-app update (`/RELAUNCH=1`), starts the new `Slitra.exe` again as the original user; normal installs keep the "Launch Slitra" option.

### v4.1.1

- **Installer fix:** setup no longer fails with `Runtime error (at 7:201): Type Mismatch` during installation. The timestamp used for data-folder backup/rename is now generated with the correct character arguments for Inno Setup.
- Verified both installer data paths on Windows: first install renames a leftover data folder to `data_old_<timestamp>`, and updates back up `slitra.db` (+ `-wal` / `-shm`) to `data\backups\` before installing new binaries.
- Windows installer rebuilt (`SlitraSetup-4.1.1.exe`).

---

## Copyright

© 2026 **Abdalhamed H. Ahmed** — ZAT AL-EMAD FACTORY
