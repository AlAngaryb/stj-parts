"""Send label images to a Windows printer (the Brady BMP71 driver).

Uses the normal Windows printing system, so any printer with a driver works.
On other systems (and in tests) printing reports itself as unavailable and
labels wait in the print queue instead.
"""
from __future__ import annotations

import sys

from PIL import Image


# Printing can't happen right now. The message is shown to the person.
class PrinterUnavailable(RuntimeError):
    pass


# Description: Checks whether this PC can print through Windows (it must be Windows and the
#     pywin32 library must be installed). The cloud test machines and Linux return False.
# Parameters: None.
# Returns: [bool] True if printing can be attempted.
def available() -> bool:
    if sys.platform != "win32":
        return False
    try:
        import win32print  # noqa: F401
    except ImportError:
        return False
    return True


# Description: Lists the printers Windows knows about, both local and network.
# Parameters: None.
# Returns: [list of str] Printer names exactly as Windows shows them (empty if not on Windows).
def list_printers() -> list[str]:
    if not available():
        return []
    import win32print

    flags = win32print.PRINTER_ENUM_LOCAL | win32print.PRINTER_ENUM_CONNECTIONS
    return [p[2] for p in win32print.EnumPrinters(flags)]


# Description: Chooses which printer gets labels: the saved one if it is still connected,
#     otherwise the first printer with "Brady" or "BMP" in its name.
# Parameters:
#     1: saved - [str] The printer name saved in settings ("" if none).
# Returns: [str or None] The printer to use, or None if no suitable printer is found.
def pick_printer(saved: str = "") -> str | None:
    names = list_printers()
    if saved and saved in names:
        return saved
    for n in names:
        if "brady" in n.lower() or "bmp" in n.lower():
            return n
    return None


# Description: Works out where a label goes on the page the printer driver gives us. Brady
#     drivers use the size of the cartridge that is loaded, which can be turned sideways or be
#     a different size than the label chosen on screen. So: if the label is wide and the page
#     is tall (or the other way round), the label is turned a quarter turn; then it is centered
#     on the page, and shrunk only if it wouldn't fit.
#     For example, a 2 x 1 in label on a page the driver reports as 1 x 2 in is turned and
#     fills the page; on a 1.5 x 1 in page it is shrunk to 1.5 x 0.75 in and centered.
# Parameters:
#     1: label_px - [tuple of (int, int)] Label width and height in printer dots, at true size.
#     2: page_px - [tuple of (int, int)] Whole page (the loaded label) width and height in dots.
#     3: offset_px - [tuple of (int, int)] Where the printable area starts on the page, in dots.
# Returns: [tuple of (bool, tuple)] (turn, (left, top, right, bottom)): whether to turn the
#     image a quarter turn, and where to draw it, measured from the printable area's corner.
def place_on_page(label_px, page_px, offset_px):
    lw, lh = label_px
    pw, ph = page_px
    turn = (lw > lh) != (pw > ph) and lw != lh and pw != ph
    if turn:
        lw, lh = lh, lw
    scale = min(1.0, pw / lw, ph / lh)
    w, h = round(lw * scale), round(lh * scale)
    left = (pw - w) // 2 - offset_px[0]
    top = (ph - h) // 2 - offset_px[1]
    return turn, (left, top, left + w, top + h)


# Description: Decides what page size to ask the driver for, given the label that is loaded.
#     Die-cut labels: keep the driver's size. Continuous tape (the driver reports something
#     like 1 x 40 in): keep the tape width and ask for just enough length for one label,
#     with the label's short side across the tape, so each label is cut to its own length.
#     For example, a 2 x 1 in label on 1 in tape asks for a 1 x 2 in page; a 2 x 2 in label on
#     1 in tape is shrunk to 1 x 1 in.
# Parameters:
#     1: label_in - [tuple of (float, float)] Label width and height in inches.
#     2: page_in - [tuple of (float, float)] Page width and height the driver reports, in inches.
# Returns: [tuple or None] (width, height) in inches to ask for, or None to keep the driver's size.
def page_for_label(label_in, page_in):
    short, long_ = sorted(page_in)
    if long_ < 3 * short and long_ < 6:
        return None  # die-cut label: the page already is the label
    scale = min(1.0, short / min(label_in))
    along = round(max(label_in) * scale, 2)
    return (short, along) if page_in[0] <= page_in[1] else (along, short)


# Description: Sends label images to a Windows printer. It asks the driver what is loaded,
#     sets the page length for continuous tape (see page_for_label), then prints each image
#     turned and centered to suit (see place_on_page).
#     For example, services._run_job() calls this to print a queued job on the Brady.
# Parameters:
#     1: printer - [str] The printer name as Windows lists it.
#     2: images - [list of PIL.Image.Image] One image per label to print.
#     3: width_in - [float] Label width in inches.
#     4: height_in - [float] Label height in inches.
#     5: title - [str] Job name shown in the Windows print queue.
# Returns: [dict] "page" (width, height) in inches as printed, "tape" (True for continuous
#     tape) and "loaded" (the size the driver first reported), so the app can warn when the
#     label had to be shrunk.
# Raises: PrinterUnavailable with a readable reason (not on Windows, printer not connected,
#     or an error reported by the driver such as out of tape).
def print_labels(printer: str, images: list[Image.Image], width_in: float, height_in: float, title: str = "STJ Parts labels") -> dict:
    if not available():
        raise PrinterUnavailable("Printing only works on the Windows shop PC.")
    import win32con
    import win32gui
    import win32print
    import win32ui
    from PIL import ImageWin

    if printer not in list_printers():
        raise PrinterUnavailable(f"Printer \"{printer}\" isn't connected.")

    # Description: Reads the page the driver set up: dots per inch, whole page size in dots,
    #     and where the printable area starts.
    # Parameters:
    #     1: dc - [PyCDC] The printer drawing surface.
    # Returns: [tuple] (dpi (x, y), page size (w, h), offset (x, y)), all in dots.
    def page_of(dc):
        dpi = (dc.GetDeviceCaps(win32con.LOGPIXELSX), dc.GetDeviceCaps(win32con.LOGPIXELSY))
        px = (dc.GetDeviceCaps(win32con.PHYSICALWIDTH), dc.GetDeviceCaps(win32con.PHYSICALHEIGHT))
        off = (dc.GetDeviceCaps(win32con.PHYSICALOFFSETX), dc.GetDeviceCaps(win32con.PHYSICALOFFSETY))
        return dpi, px, off

    try:
        # First ask with the driver's own settings: Brady drivers report the loaded cartridge.
        hprinter = win32print.OpenPrinter(printer)
        try:
            devmode = win32print.GetPrinter(hprinter, 2)["pDevMode"]
        finally:
            win32print.ClosePrinter(hprinter)
        dc = win32ui.CreateDCFromHandle(win32gui.CreateDC("WINSPOOL", printer, devmode))
        dpi, px, off = page_of(dc)
        loaded = (round(px[0] / dpi[0], 2), round(px[1] / dpi[1], 2))
        want = page_for_label((width_in, height_in), loaded)
        if want:
            # Continuous tape: ask for one label's length (sizes are in tenths of a millimetre).
            dc.DeleteDC()
            devmode.Fields |= win32con.DM_PAPERWIDTH | win32con.DM_PAPERLENGTH | win32con.DM_PAPERSIZE
            devmode.PaperSize = 256  # DMPAPER_USER: custom size
            devmode.PaperWidth = round(want[0] * 254)
            devmode.PaperLength = round(want[1] * 254)
            dc = win32ui.CreateDCFromHandle(win32gui.CreateDC("WINSPOOL", printer, devmode))
            dpi, px, off = page_of(dc)
            if px[1] / dpi[1] > want[1] + 0.5 and px[0] / dpi[0] < px[1] / dpi[1]:
                # The driver ignored the length: still fit the label at the start of the tape.
                px = (px[0], round(want[1] * dpi[1]))
        turn, box = place_on_page((round(width_in * dpi[0]), round(height_in * dpi[1])), px, off)
        dc.StartDoc(title)
        try:
            for img in images:
                dc.StartPage()
                img = img.convert("RGB")
                if turn:
                    img = img.transpose(Image.Transpose.ROTATE_90)
                ImageWin.Dib(img).draw(dc.GetHandleOutput(), box)
                dc.EndPage()
            dc.EndDoc()
        except Exception:
            dc.AbortDoc()
            raise
        finally:
            dc.DeleteDC()
        return {"page": (round(px[0] / dpi[0], 2), round(px[1] / dpi[1], 2)), "tape": bool(want), "loaded": loaded}
    except PrinterUnavailable:
        raise
    except Exception as exc:  # driver errors: out of tape, offline, wrong cartridge...
        raise PrinterUnavailable(f"The printer reported a problem: {exc}") from exc
