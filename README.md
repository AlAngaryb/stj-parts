# STJ Parts

Spare parts tracking for the St Johns maintenance shop: scan a label, see the part,
check it in or out. Runs on one Windows PC with a USB barcode scanner and a Brady BMP71
label printer. No server or internet needed.

## What works now (v0.2)

- Scan anywhere: a known barcode opens the part; an unknown one offers "Create new part".
  Works with scanners that press Enter after a scan and ones that don't.
- Add parts (only the name is required), with the next `STJ-000001` number assigned automatically.
  Manufacturer barcodes can be added to a part, so either label opens it.
- Check out (who, quantity, work order) and check in (who, quantity, PO), with a warning when
  stock drops to the minimum. Stock can never go below zero.
- Parts library: search every field, typos allowed, filter by room, brand and stock, sort four ways.
- Activity log colored by what's left, with a "To order only" view.
- Vendors list, people list, merging duplicate parts (old labels keep working).
- Label printing to the Brady BMP71 through its normal Windows driver: live preview, four label sizes
  (editable), optional name and location, copies, and a PDF download. If the printer is off or out of
  tape, jobs wait in a queue on the home screen until you press Print now.
- Excel import and export (Parts library > Excel import / export). Import reads the app's own export
  or the STJ Spare Parts Template/Starter sheet, shows what each row will do (add, update, skip, fix)
  and saves only when you press Import. Existing parts are matched by STJ part no., then brand and
  part number, then name, so importing the same sheet twice doesn't make duplicates.
- Documents and photos on each part: manuals, quotes (with price and valid-until), datasheets,
  drawings and photos. Each file is stored once in the `files` folder next to the database; the
  same file attached again (even renamed) is linked, and "Already in the system" attaches one
  manual to many parts. Photos are shrunk to 1600 px. Merging parts keeps their documents.

Next up: photos and documents, locations, Excel import/export, supervisor login,
daily report. The full design is in `docs/spec.md`.

## Set up a development PC (Windows)

Install once: **VS Code**, **Python 3.12** (tick "Add python.exe to PATH"), **Git for Windows**.

1. In VS Code: *Clone Repository* → `https://github.com/AlAngaryb/stj-parts`.
2. Accept the recommended extensions when VS Code offers them.
3. *Terminal → Run Task → Set up (first time)*. This creates `.venv` and installs everything.
4. Press **F5** ("Run STJ Parts (test data)"). The app opens in a window. Test data goes in the
   `data` folder of the repo, so it never touches the real shop database.
5. *Terminal → Run Task → Run tests* runs the automatic tests.

Or from a terminal:

```
py -3.12 -m venv .venv
.venv\Scripts\python -m pip install -r requirements-dev.txt
.venv\Scripts\python -m stjparts
```

## Getting the Windows app

Every push to `main` runs the tests on Windows and Linux, builds `STJParts.exe`, and checks that it starts.
Download it from the repo's **Actions** tab → latest run → *STJParts-windows*. Unzip and run `STJParts.exe`.
An installer with a desktop shortcut and tray icon comes later.

Real data lives in `%LOCALAPPDATA%\STJParts` (database `parts.db`). Set `STJ_PARTS_DATA` to use another folder.

## How the code is laid out

| Path | What it is |
|---|---|
| `stjparts/db.py` | SQLite file and numbered migrations (never edit a shipped migration; add one) |
| `stjparts/excel.py` | Reading and writing parts spreadsheets (.xlsx) |
| `stjparts/services.py` | All the rules: parts, stock moves, search, merge, vendors, people |
| `stjparts/api.py` | HTTP API the screens use (`/api/...`); a phone app could use the same one later |
| `stjparts/web/` | The screens: plain HTML, CSS and JavaScript, no build step |
| `stjparts/web/scanner.js` | Tells scanner input apart from typing |
| `stjparts/main.py` | Starts the server and opens the app window |
| `tests/` | Automatic tests (`pytest`) |

## Comment style

Every function has a description directly above it (above any `@` decorator line) in this layout.
A test (`tests/test_comment_style.py`) fails if a function is missing one.

Python:

```python
# Description: Takes parts out of stock and logs who took them and for which work order.
#     For example, "Confirm check out" on the check-out screen calls this ...
# Parameters:
#     1: conn - [sqlite3.Connection] The open database.
#     2: part_id - [int] The part's database ID.
#     ...
# Returns: [dict] The part after the change.
# Raises: ServiceError if there aren't enough on hand.
def check_out(conn, part_id, qty, who, ref=""):
```

JavaScript (a `/** ... */` block just above the function):

```js
/**
 * Description: What happens after any scan: ...
 * Parameters:
 *   1: code - [string] The scanned or typed code.
 * Returns: [Promise] Resolves when the next screen has been chosen.
 */
async function handleScan(code) { ... }
```

Larger groups of functions are introduced by a boxed section header (`# ====`) saying what that part of the file covers.
