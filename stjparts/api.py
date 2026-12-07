"""HTTP API used by the screens. Everything the UI does goes through here,
so a phone app or another tool can use the same endpoints later."""
from __future__ import annotations

import sqlite3
import threading
from datetime import date
from pathlib import Path
from typing import Any, Iterator, Optional

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import __version__, barcodes, db, excel, labels, services
from .services import NotFound, ServiceError

WEB_DIR = Path(__file__).parent / "web"


# Data the screen sends: Fields the Add part screen sends. Only name is required; who is the person's initials and barcodes lists extra codes.
class PartIn(BaseModel):
    name: str = ""
    part_no: str = ""
    brand: str = ""
    mfr_part_no: str = ""
    size_spec: str = ""
    usage: str = ""
    description: str = ""
    room: str = ""
    location_text: str = ""
    qty: int = 0
    min_qty: Optional[int] = None
    max_qty: Optional[int] = None
    vendor_id: Optional[int] = None
    supplier_part_no: str = ""
    notes: str = ""
    who: str = ""
    barcodes: list[str] = Field(default_factory=list)


# Data the screen sends: Fields that can be changed on an existing part. Anything else (like qty) is refused.
class PartPatch(BaseModel):
    model_config = {"extra": "forbid"}
    name: Optional[str] = None
    brand: Optional[str] = None
    mfr_part_no: Optional[str] = None
    size_spec: Optional[str] = None
    usage: Optional[str] = None
    description: Optional[str] = None
    room: Optional[str] = None
    location_text: Optional[str] = None
    min_qty: Optional[int] = None
    max_qty: Optional[int] = None
    vendor_id: Optional[int] = None
    supplier_part_no: Optional[str] = None
    notes: Optional[str] = None
    who: str = ""


# Data the screen sends: A check out or check in: how many, who, and the work order or PO number.
class MoveIn(BaseModel):
    qty: int = 1
    who: str = ""
    ref: str = ""


# Data the screen sends: A count correction: the real count, who counted, and why.
class AdjustIn(BaseModel):
    qty: int
    who: str = ""
    note: str = ""


# Data the screen sends: An extra barcode for a part, and what kind it is.
class BarcodeIn(BaseModel):
    code: str
    kind: str = "other"


# Data the screen sends: Which part to keep and which duplicate to fold into it.
class MergeIn(BaseModel):
    keep_id: int
    remove_id: int
    who: str = ""


# Data the screen sends: A vendor's details. Only the name is required.
class VendorIn(BaseModel):
    name: str
    rep: str = ""
    phone: str = ""
    email: str = ""
    after_hours: str = ""
    website: str = ""
    account_no: str = ""
    lead_time: str = ""
    notes: str = ""


# Data the screen sends: A label size: name, width and height in inches, and whether name/location print by default.
class PresetIn(BaseModel):
    name: str
    description: str = ""
    width_in: float
    height_in: float
    show_name: bool = True
    show_location: bool = True
    sort: int = 0


# Data the screen sends: A print request: label size, copies, whether to show name and location, and who printed.
class PrintIn(BaseModel):
    preset_id: int
    copies: int = 1
    show_name: bool = True
    show_location: bool = True
    who: str = ""


# Data the screen sends: The Windows printer name to use for labels.
class PrinterIn(BaseModel):
    name: str


# Data the screen sends: Documents already in the system to link to a part, by their IDs.
class LinkDocsIn(BaseModel):
    document_ids: list[int]


# Data the screen sends: A person for the check-out list: initials (1-4 letters), name and role.
class PersonIn(BaseModel):
    initials: str
    name: str = ""
    role: str = ""


# Description: Builds the web app: opens the database, sets up every /api address the screens
#     use, turns rule errors into readable messages, and serves the screens from the web folder.
#     For example, main() calls create_app() at startup, and each test builds its own with a
#     temporary database.
# Parameters:
#     1: db_file - [Path, str or None] Database file to use; None means the real one.
# Returns: [FastAPI] The app, ready for the server (uvicorn) to run.
def create_app(db_file: Path | str | None = None) -> FastAPI:
    app = FastAPI(title="STJ Parts", version=__version__)
    conn = db.connect(db_file)
    app.state.conn = conn

    lock = threading.Lock()  # a plain Lock: FastAPI may release it from a different thread

    # Description: Hands the shared database connection to each request, one request at a time,
    #     so two changes can never interleave. The shop PC serves one screen, so waiting is
    #     never noticeable. A plain Lock is used because FastAPI may finish a request on a
    #     different thread than it started on.
    # Parameters: None.
    # Returns: [sqlite3.Connection] Yields the connection for the length of one request.
    def get_conn():
        # One shared connection; requests take turns so transactions never interleave.
        # The shop PC serves one screen, so this costs nothing noticeable.
        with lock:
            yield conn

    # Description: Turns a rule error from services.py into an answer the screens can show:
    #     HTTP 404 for "doesn't exist", HTTP 400 for everything else, with the plain message
    #     in "error". For example, "Only 1 on hand..." appears on the check-out screen this way.
    # Parameters:
    #     1: _ - [Request] The request that failed (not used).
    #     2: exc - [ServiceError] The error raised by the rule.
    # Returns: [JSONResponse] {"error": message} with the right status code.
    @app.exception_handler(ServiceError)
    async def _service_error(_: Request, exc: ServiceError):
        status = 404 if isinstance(exc, NotFound) else 400
        return JSONResponse({"error": str(exc)}, status_code=status)

    # ======================================================================================
    # SCANNING AND PARTS
    # Scan lookups, the parts library search, adding/editing parts and stock moves.
    # ======================================================================================
    # Description: GET /api/scan/CODE. Looks up a scanned barcode.
    #     The home screen calls this on every scan to decide between the part page and the
    #     "Unregistered barcode" screen.
    # Parameters:
    #     1: code - [str] The barcode from the address (may contain slashes).
    #     2: c - [sqlite3.Connection] The database, supplied automatically by get_conn.
    # Returns: [dict] "code" (cleaned), "found" (bool) and "part" (the part or None).
    @app.get("/api/scan/{code:path}")
    def scan(code: str, c=Depends(get_conn)) -> dict[str, Any]:
        part = services.lookup_code(c, code)
        return {"code": services.normalize_code(code), "found": part is not None, "part": part}

    # Description: GET /api/parts. The parts library search, with filters and sorting.
    # Parameters:
    #     1: q - [str] Search text or a scanned code.
    #     2: room - [str] Room filter.  3: brand - [str] Brand filter.
    #     4: stock - [str] "out", "low", "ok" or "".
    #     5: sort - [str] "name", "stock", "used" or "added".
    #     6: limit - [int] Most rows (capped at 500).
    #     7: c - [sqlite3.Connection] The database, supplied automatically by get_conn.
    # Returns: [dict] See services.search_parts().
    @app.get("/api/parts")
    def search(q: str = "", room: str = "", brand: str = "", stock: str = "", sort: str = "name",
               limit: int = 100, c=Depends(get_conn)):
        return services.search_parts(c, q, room=room, brand=brand, stock=stock, sort=sort, limit=min(limit, 500))

    # Description: GET /api/parts/facets. Rooms and brands in use, for dropdowns and suggestions.
    # Parameters:
    #     1: c - [sqlite3.Connection] The database, supplied automatically by get_conn.
    # Returns: [dict] "rooms" and "brands".
    @app.get("/api/parts/facets")
    def facets(c=Depends(get_conn)):
        return services.facets(c)

    # Description: POST /api/parts. Saves a new part from the Add part screen.
    # Parameters:
    #     1: body - [PartIn] The part's fields, plus "who" (initials) and "barcodes" (extra codes).
    #     2: c - [sqlite3.Connection] The database, supplied automatically by get_conn.
    # Returns: [dict] The new part (HTTP 201).
    @app.post("/api/parts", status_code=201)
    def create_part(body: PartIn, c=Depends(get_conn)):
        data = body.model_dump(exclude={"who", "barcodes"})
        return services.create_part(c, data, body.who, body.barcodes)

    # Description: GET /api/parts/ID. Everything the part page shows.
    # Parameters:
    #     1: part_id - [int] The part's database ID (from the web address).
    #     2: c - [sqlite3.Connection] The database, supplied automatically by get_conn.
    # Returns: [dict] See services.get_part(). HTTP 404 if the part doesn't exist.
    @app.get("/api/parts/{part_id}")
    def get_part(part_id: int, c=Depends(get_conn)):
        return services.get_part(c, part_id)

    # Description: PATCH /api/parts/ID. Changes some of a part's details. Quantity can't be
    #     changed here (use check out, check in or adjust), so unknown fields are refused.
    # Parameters:
    #     1: part_id - [int] The part's database ID (from the web address).
    #     2: body - [PartPatch] Only the fields to change, plus "who".
    #     3: c - [sqlite3.Connection] The database, supplied automatically by get_conn.
    # Returns: [dict] The updated part.
    @app.patch("/api/parts/{part_id}")
    def update_part(part_id: int, body: PartPatch, c=Depends(get_conn)):
        data = body.model_dump(exclude_unset=True, exclude={"who"})
        return services.update_part(c, part_id, data, body.who)

    # Description: POST /api/parts/ID/checkout. Takes parts out of stock.
    # Parameters:
    #     1: part_id - [int] The part's database ID (from the web address).
    #     2: body - [MoveIn] "qty", "who" (initials) and "ref" (work order).
    #     3: c - [sqlite3.Connection] The database, supplied automatically by get_conn.
    # Returns: [dict] The part after the change. HTTP 400 with a message if not enough on hand.
    @app.post("/api/parts/{part_id}/checkout")
    def checkout(part_id: int, body: MoveIn, c=Depends(get_conn)):
        return services.check_out(c, part_id, body.qty, body.who, body.ref)

    # Description: POST /api/parts/ID/checkin. Adds parts back into stock.
    # Parameters:
    #     1: part_id - [int] The part's database ID (from the web address).
    #     2: body - [MoveIn] "qty", "who" (initials) and "ref" (PO number).
    #     3: c - [sqlite3.Connection] The database, supplied automatically by get_conn.
    # Returns: [dict] The part after the change.
    @app.post("/api/parts/{part_id}/checkin")
    def checkin(part_id: int, body: MoveIn, c=Depends(get_conn)):
        return services.check_in(c, part_id, body.qty, body.who, body.ref)

    # Description: POST /api/parts/ID/adjust. Sets the on-hand count after a physical count.
    # Parameters:
    #     1: part_id - [int] The part's database ID (from the web address).
    #     2: body - [AdjustIn] "qty" (the real count), "who" and "note".
    #     3: c - [sqlite3.Connection] The database, supplied automatically by get_conn.
    # Returns: [dict] The part after the change.
    @app.post("/api/parts/{part_id}/adjust")
    def adjust(part_id: int, body: AdjustIn, c=Depends(get_conn)):
        return services.adjust_count(c, part_id, body.qty, body.who, body.note)

    # Description: POST /api/parts/ID/barcodes. Attaches another barcode to a part.
    # Parameters:
    #     1: part_id - [int] The part's database ID (from the web address).
    #     2: body - [BarcodeIn] "code" and "kind" ("mfr", "internal" or "other").
    #     3: c - [sqlite3.Connection] The database, supplied automatically by get_conn.
    # Returns: [dict] The part with its updated barcode list (HTTP 201).
    @app.post("/api/parts/{part_id}/barcodes", status_code=201)
    def add_code(part_id: int, body: BarcodeIn, c=Depends(get_conn)):
        services.add_barcode(c, part_id, body.code, body.kind)
        return services.get_part(c, part_id)

    # Description: POST /api/parts/merge. Folds a duplicate part into the one to keep.
    # Parameters:
    #     1: body - [MergeIn] "keep_id", "remove_id" and "who".
    #     2: c - [sqlite3.Connection] The database, supplied automatically by get_conn.
    # Returns: [dict] The kept part.
    @app.post("/api/parts/merge")
    def merge(body: MergeIn, c=Depends(get_conn)):
        return services.merge_parts(c, body.keep_id, body.remove_id, body.who)

    # Description: Reads an uploaded spreadsheet into rows. Shared by the two import endpoints.
    # Parameters:
    #     1: file - [UploadFile] The .xlsx file the Import screen sent.
    # Returns: [dict] What excel.read_parts() returns (sheet, rows, ignored).
    # Raises: ServiceError with a plain message if the file can't be read.
    def _read_upload(file: UploadFile) -> dict[str, Any]:
        try:
            return excel.read_parts(file.file.read())
        except ValueError as e:
            raise ServiceError(str(e)) from None

    # Description: POST /api/import/preview. Shows what importing a spreadsheet would do,
    #     row by row, without saving anything.
    # Parameters:
    #     1: file - [UploadFile] The .xlsx file (form field "file").
    #     2: c - [sqlite3.Connection] The database, supplied automatically by get_conn.
    # Returns: [dict] services.plan_import() plus "sheet" and "ignored" (unused headings).
    @app.post("/api/import/preview")
    def import_preview(file: UploadFile = File(...), c=Depends(get_conn)):
        sheet = _read_upload(file)
        plan = services.plan_import(c, sheet["rows"])
        for item in plan["rows"]:
            item.pop("data", None)
        return {**plan, "sheet": sheet["sheet"], "ignored": sheet["ignored"]}

    # Description: POST /api/import. Imports the spreadsheet (the same file as the preview).
    # Parameters:
    #     1: file - [UploadFile] The .xlsx file (form field "file").
    #     2: who - [str] Initials of the person importing (form field "who").
    #     3: c - [sqlite3.Connection] The database, supplied automatically by get_conn.
    # Returns: [dict] Counts from services.run_import().
    @app.post("/api/import")
    def import_parts(file: UploadFile = File(...), who: str = Form(""), c=Depends(get_conn)):
        return services.run_import(c, _read_upload(file)["rows"], who)

    # Description: GET /api/export.xlsx. Every part as an Excel download, named with today's
    #     date, e.g. "STJ Parts 2026-11-24.xlsx".
    # Parameters:
    #     1: c - [sqlite3.Connection] The database, supplied automatically by get_conn.
    # Returns: [Response] The .xlsx file.
    @app.get("/api/export.xlsx")
    def export_xlsx(c=Depends(get_conn)):
        name = f"STJ Parts {date.today().isoformat()}.xlsx"
        return Response(
            excel.write_parts(services.export_parts(c)),
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": f'attachment; filename="{name}"'},
        )

    # Description: POST /api/parts/ID/documents. Uploads a file (manual, quote, photo...) and
    #     attaches it to the part. A file already in the system is linked, not saved twice.
    # Parameters:
    #     1: part_id - [int] The part (from the web address).
    #     2: file - [UploadFile] The file (form field "file").
    #     3: title, kind, price, valid_until, who - [str] Form fields from the attach window.
    #     4: c - [sqlite3.Connection] The database, supplied automatically by get_conn.
    # Returns: [dict] "document" and "existing" (True if it was only linked).
    @app.post("/api/parts/{part_id}/documents")
    def upload_document(part_id: int, file: UploadFile = File(...), title: str = Form(""), kind: str = Form("Other"),
                        price: str = Form(""), valid_until: str = Form(""), who: str = Form(""), c=Depends(get_conn)):
        data = file.file.read(services.MAX_UPLOAD + 1)
        return services.add_document(c, part_id, data, file.filename or "", file.content_type or "", title, kind,
                                     who, price, valid_until)

    # Description: POST /api/parts/ID/documents/link. Links documents already in the system.
    # Parameters:
    #     1: part_id - [int] The part (from the web address).
    #     2: body - [LinkDocsIn] "document_ids".
    #     3: c - [sqlite3.Connection] The database, supplied automatically by get_conn.
    # Returns: [list of dict] The part's documents afterwards.
    @app.post("/api/parts/{part_id}/documents/link")
    def link_docs(part_id: int, body: LinkDocsIn, c=Depends(get_conn)):
        services.link_documents(c, part_id, body.document_ids)
        return services.part_documents(c, part_id)

    # Description: DELETE /api/parts/ID/documents/DOC_ID. Takes a document off a part (the file
    #     stays in the system for other parts).
    # Parameters:
    #     1: part_id - [int] The part.
    #     2: doc_id - [int] The document.
    #     3: c - [sqlite3.Connection] The database, supplied automatically by get_conn.
    # Returns: [list of dict] The part's documents afterwards.
    @app.delete("/api/parts/{part_id}/documents/{doc_id}")
    def unlink_doc(part_id: int, doc_id: int, c=Depends(get_conn)):
        services.unlink_document(c, part_id, doc_id)
        return services.part_documents(c, part_id)

    # Description: GET /api/documents. Searches documents already in the system, for the attach window.
    # Parameters:
    #     1: q - [str] Words to look for (optional).
    #     2: part_id - [int or None] The part being attached to (same brand first, its own left out).
    #     3: c - [sqlite3.Connection] The database, supplied automatically by get_conn.
    # Returns: [list of dict] Matching documents.
    @app.get("/api/documents")
    def documents(q: str = "", part_id: Optional[int] = None, c=Depends(get_conn)):
        return services.list_documents(c, q, part_id)

    # Description: GET /api/documents/ID/file. Opens the file in the browser (PDFs and pictures)
    #     or downloads it (Word, Excel, drawings), under its original name.
    # Parameters:
    #     1: doc_id - [int] The document.
    #     2: download - [bool] True always downloads instead of opening.
    #     3: c - [sqlite3.Connection] The database, supplied automatically by get_conn.
    # Returns: [FileResponse] The file.
    @app.get("/api/documents/{doc_id}/file")
    def document_file(doc_id: int, download: bool = False, c=Depends(get_conn)):
        path, doc = services.document_file(c, doc_id)
        inline = not download and (doc["mime"].startswith("image/") or doc["mime"] in ("application/pdf", "text/plain"))
        return FileResponse(path, media_type=doc["mime"], filename=doc["filename"],
                            content_disposition_type="inline" if inline else "attachment")

    # Description: GET /api/barcode/CODE.svg. A barcode picture for the screen.
    # Parameters:
    #     1: code - [str] The text to encode.
    #     2: text - [bool] Also show the code as text under the bars.
    # Returns: [Response] An SVG image.
    @app.get("/api/barcode/{code:path}.svg")
    def barcode_svg(code: str, text: bool = False):
        code = services.normalize_code(code)
        if not code:
            raise HTTPException(400, "Empty code")
        return Response(barcodes.code128_svg(code, text), media_type="image/svg+xml")

    # ======================================================================================
    # ACTIVITY, HOME, PEOPLE, VENDORS
    # Data for the home screen, the activity log, the check-out people list and vendors.
    # ======================================================================================
    # Description: GET /api/activity. Activity log lines, newest first.
    # Parameters:
    #     1: limit - [int] Most lines (capped at 1000).
    #     2: to_order - [bool] Only lines that left a part out or low.
    #     3: day - [str or None] Only this date, "YYYY-MM-DD".
    #     4: c - [sqlite3.Connection] The database, supplied automatically by get_conn.
    # Returns: [list of dict] See services.recent_activity().
    @app.get("/api/activity")
    def activity(limit: int = 50, to_order: bool = False, day: str | None = None, c=Depends(get_conn)):
        return services.recent_activity(c, min(limit, 1000), to_order, day)

    # Description: GET /api/summary. Counts for the home screen tiles.
    # Parameters:
    #     1: c - [sqlite3.Connection] The database, supplied automatically by get_conn.
    # Returns: [dict] "parts", "out", "low", "vendors".
    @app.get("/api/summary")
    def summary(c=Depends(get_conn)):
        return services.summary(c)

    # Description: GET /api/people. People shown as buttons on the check-out screen.
    # Parameters:
    #     1: c - [sqlite3.Connection] The database, supplied automatically by get_conn.
    # Returns: [list of dict] Active people.
    @app.get("/api/people")
    def people(c=Depends(get_conn)):
        return services.list_people(c)

    # Description: POST /api/people. Adds or updates a person on the check-out list.
    # Parameters:
    #     1: body - [PersonIn] "initials", "name" and "role".
    #     2: c - [sqlite3.Connection] The database, supplied automatically by get_conn.
    # Returns: [dict] The saved person (HTTP 201).
    @app.post("/api/people", status_code=201)
    def add_person(body: PersonIn, c=Depends(get_conn)):
        return services.add_person(c, body.initials, body.name, body.role)

    # Description: GET /api/vendors. The vendor list, optionally searched.
    # Parameters:
    #     1: q - [str] Text to look for in name, rep or phone.
    #     2: c - [sqlite3.Connection] The database, supplied automatically by get_conn.
    # Returns: [list of dict] Vendors with part counts.
    @app.get("/api/vendors")
    def vendors(q: str = "", c=Depends(get_conn)):
        return services.list_vendors(c, q)

    # Description: POST /api/vendors. Adds a vendor.
    # Parameters:
    #     1: body - [VendorIn] The vendor's details; "name" is required.
    #     2: c - [sqlite3.Connection] The database, supplied automatically by get_conn.
    # Returns: [dict] The saved vendor (HTTP 201).
    @app.post("/api/vendors", status_code=201)
    def add_vendor(body: VendorIn, c=Depends(get_conn)):
        return services.create_vendor(c, body.model_dump())

    # Description: GET /api/vendors/ID. One vendor and the parts bought from them.
    # Parameters:
    #     1: vendor_id - [int] The vendor's database ID.
    #     2: c - [sqlite3.Connection] The database, supplied automatically by get_conn.
    # Returns: [dict] See services.get_vendor().
    @app.get("/api/vendors/{vendor_id}")
    def vendor(vendor_id: int, c=Depends(get_conn)):
        return services.get_vendor(c, vendor_id)

    # ======================================================================================
    # LABELS AND PRINTING
    # Label sizes, previews, PDF downloads, printing and the print queue.
    # ======================================================================================
    # Description: GET /api/labels/presets. The label sizes for the print screen.
    # Parameters:
    #     1: c - [sqlite3.Connection] The database, supplied automatically by get_conn.
    # Returns: [list of dict] Label sizes in display order.
    @app.get("/api/labels/presets")
    def presets(c=Depends(get_conn)):
        return services.list_presets(c)

    # Description: POST /api/labels/presets. Adds a label size.
    # Parameters:
    #     1: body - [PresetIn] Name, width and height in inches, and default name/location.
    #     2: c - [sqlite3.Connection] The database, supplied automatically by get_conn.
    # Returns: [dict] The saved size (HTTP 201).
    @app.post("/api/labels/presets", status_code=201)
    def add_preset(body: PresetIn, c=Depends(get_conn)):
        return services.save_preset(c, body.model_dump())

    # Description: PUT /api/labels/presets/ID. Changes a label size.
    # Parameters:
    #     1: preset_id - [int] The label size's ID.
    #     2: body - [PresetIn] The new values.
    #     3: c - [sqlite3.Connection] The database, supplied automatically by get_conn.
    # Returns: [dict] The saved size.
    @app.put("/api/labels/presets/{preset_id}")
    def edit_preset(preset_id: int, body: PresetIn, c=Depends(get_conn)):
        return services.save_preset(c, body.model_dump(), preset_id)

    # Description: GET /api/parts/ID/label.png. The label preview image on the print screen.
    # Parameters:
    #     1: part_id - [int] The part's database ID (from the web address).
    #     2: preset - [int] Label size ID.
    #     3: name - [bool or None] Show the part name (None = the size's default).
    #     4: loc - [bool or None] Show the location (None = the size's default).
    #     5: c - [sqlite3.Connection] The database, supplied automatically by get_conn.
    # Returns: [Response] A PNG image. HTTP 400 with a message if the barcode won't fit.
    @app.get("/api/parts/{part_id}/label.png")
    def label_png(part_id: int, preset: int, name: Optional[bool] = None, loc: Optional[bool] = None, c=Depends(get_conn)):
        img = services.label_image(c, part_id, preset, name, loc)
        return Response(labels.to_png(img), media_type="image/png", headers={"Cache-Control": "no-store"})

    # Description: GET /api/parts/ID/label.pdf. Labels as a PDF download, one per page.
    # Parameters:
    #     1: part_id - [int] The part's database ID (from the web address).
    #     2: preset - [int] Label size ID.
    #     3: copies - [int] Number of pages (1 to 200).
    #     4: name - [bool or None] Show the part name.
    #     5: loc - [bool or None] Show the location.
    #     6: c - [sqlite3.Connection] The database, supplied automatically by get_conn.
    # Returns: [Response] A PDF file named label-PARTNO.pdf.
    @app.get("/api/parts/{part_id}/label.pdf")
    def label_pdf(part_id: int, preset: int, copies: int = 1, name: Optional[bool] = None, loc: Optional[bool] = None,
                  c=Depends(get_conn)):
        img = services.label_image(c, part_id, preset, name, loc)
        pdf = labels.to_pdf([img] * max(1, min(copies, 200)), int(services.get_setting(c, "label_dpi")))
        part_no = services.get_part(c, part_id)["part_no"]
        return Response(pdf, media_type="application/pdf",
                        headers={"Content-Disposition": f'attachment; filename="label-{part_no}.pdf"'})

    # Description: POST /api/parts/ID/print. Prints labels now, or queues them if the printer
    #     isn't available.
    # Parameters:
    #     1: part_id - [int] The part's database ID (from the web address).
    #     2: body - [PrintIn] "preset_id", "copies", "show_name", "show_location", "who".
    #     3: c - [sqlite3.Connection] The database, supplied automatically by get_conn.
    # Returns: [dict] "printed", "queued", "error", "job_id".
    @app.post("/api/parts/{part_id}/print")
    def print_label(part_id: int, body: PrintIn, c=Depends(get_conn)):
        return services.print_label(c, part_id, body.preset_id, body.copies, body.show_name, body.show_location, body.who)

    # Description: GET /api/printer. Printer status for the print screen and home screen.
    # Parameters:
    #     1: c - [sqlite3.Connection] The database, supplied automatically by get_conn.
    # Returns: [dict] See services.printer_status().
    @app.get("/api/printer")
    def printer(c=Depends(get_conn)):
        return services.printer_status(c)

    # Description: PUT /api/printer. Saves which Windows printer to use for labels.
    # Parameters:
    #     1: body - [PrinterIn] "name" (blank = pick the Brady automatically).
    #     2: c - [sqlite3.Connection] The database, supplied automatically by get_conn.
    # Returns: [dict] The updated printer status.
    @app.put("/api/printer")
    def choose_printer(body: PrinterIn, c=Depends(get_conn)):
        services.set_label_printer(c, body.name)
        return services.printer_status(c)

    # Description: GET /api/print-jobs. Print jobs in one state (the "Waiting to print" list).
    # Parameters:
    #     1: status - [str] "waiting", "printed" or "cancelled".
    #     2: c - [sqlite3.Connection] The database, supplied automatically by get_conn.
    # Returns: [list of dict] The jobs.
    @app.get("/api/print-jobs")
    def print_jobs(status: str = "waiting", c=Depends(get_conn)):
        return services.list_print_jobs(c, status)

    # Description: POST /api/print-jobs/retry. Tries to print every waiting job ("Print now").
    # Parameters:
    #     1: c - [sqlite3.Connection] The database, supplied automatically by get_conn.
    # Returns: [dict] "printed", "waiting", "error".
    @app.post("/api/print-jobs/retry")
    def retry_jobs(c=Depends(get_conn)):
        return services.retry_print_jobs(c)

    # Description: POST /api/print-jobs/ID/cancel. Removes a waiting job from the queue.
    # Parameters:
    #     1: job_id - [int] The print job's ID.
    #     2: c - [sqlite3.Connection] The database, supplied automatically by get_conn.
    # Returns: [dict] "cancelled" with the job ID.
    @app.post("/api/print-jobs/{job_id}/cancel")
    def cancel_job(job_id: int, c=Depends(get_conn)):
        services.cancel_print_job(c, job_id)
        return {"cancelled": job_id}

    # Description: GET /api/settings. Every setting with defaults filled in.
    # Parameters:
    #     1: c - [sqlite3.Connection] The database, supplied automatically by get_conn.
    # Returns: [dict] Setting name -> value.
    @app.get("/api/settings")
    def settings(c=Depends(get_conn)):
        return services.all_settings(c)

    # Description: GET /api/version. The app's version number (used by the build check).
    # Parameters: None.
    # Returns: [dict] "version", e.g. "0.2.0", and "code_dir", the folder this copy runs from
    #     (so a second start can tell whether the same copy is already running).
    @app.get("/api/version")
    def version():
        return {"version": __version__, "code_dir": str(Path(__file__).resolve().parent)}

    # ======================================================================================
    # SCREENS
    # Serves index.html and the files in the web folder (styles, scripts).
    # ======================================================================================
    app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")

    # Description: Tells the browser to check for a newer copy of the screens every time,
    #     so after an update (or switching git branches) nobody sees an old cached screen.
    #     The files are tiny and come from this PC, so this costs nothing noticeable.
    # Parameters:
    #     1: request - [Request] The incoming request.
    #     2: call_next - [function] Hands the request on and returns the response.
    # Returns: [Response] The response, with "Cache-Control: no-cache" on screen files.
    @app.middleware("http")
    async def no_stale_screens(request: Request, call_next):
        response = await call_next(request)
        if request.url.path == "/" or request.url.path.startswith("/static/"):
            response.headers["Cache-Control"] = "no-cache"
        return response

    # Description: GET /. Sends the main page (index.html); the screens load from there.
    # Parameters: None.
    # Returns: [FileResponse] The HTML page.
    @app.get("/", include_in_schema=False)
    def index():
        return FileResponse(WEB_DIR / "index.html")

    return app
