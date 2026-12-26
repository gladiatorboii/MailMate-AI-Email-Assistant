from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
from xml.sax.saxutils import escape

from . import store
from .config import REPORTS


def _safe(v):
    # Text starting with these would run as a formula in Excel.
    return "'" + v if isinstance(v, str) and v[:1] in "=+-@" and v else v


def label(col):
    return col.replace("_", " ").capitalize()


def create(user_id, dataset, fmt):
    rid = store.new_id("rep")
    path = REPORTS / f"{rid}.{fmt}"
    cols, rows, title = dataset["columns"], dataset["rows"], dataset["title"]
    if fmt == "xlsx":
        wb = Workbook()
        ws = wb.active
        ws.title = "Report"
        ws.append([label(c) for c in cols])
        for r in rows:
            ws.append([_safe(v) for v in r])
        for cell in ws[1]:
            cell.font, cell.fill = Font(bold=True, color="FFFFFF"), PatternFill("solid", fgColor="1F4E78")
        for i, c in enumerate(cols):
            width = max([len(label(c))] + [len(str(r[i])) for r in rows])
            ws.column_dimensions[get_column_letter(i + 1)].width = min(width + 3, 45)
        ws.freeze_panes, ws.auto_filter.ref = "A2", ws.dimensions
        wb.save(path)
    else:
        st = getSampleStyleSheet()
        cell = st["BodyText"].clone("cell", fontSize=7, leading=9)
        head = cell.clone("head", textColor=colors.white, fontName="Helvetica-Bold")
        body = [[Paragraph(label(c), head) for c in cols]]
        body += [[Paragraph(escape("" if v is None else str(v)), cell) for v in r] for r in rows]
        weights = [max([len(c) * .7] + [min(len(str(r[i])), 32) for r in rows]) + 3 for i, c in enumerate(cols)]
        doc = SimpleDocTemplate(str(path), pagesize=landscape(A4), margins=36, title=title)
        t = Table(body, repeatRows=1, colWidths=[doc.width * w / sum(weights) for w in weights])
        t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1F4E78")),
                               ("GRID", (0, 0), (-1, -1), .4, colors.lightgrey),
                               ("VALIGN", (0, 0), (-1, -1), "TOP")]))
        doc.build([Paragraph(escape(title), st["Title"]),
                   Paragraph(f"{len(rows)} rows. Demo data.", st["Normal"]), Spacer(1, 10), t])
    return rid, _record(rid, user_id, title, fmt, dataset["sensitive"])


def _record(rid, user_id, title, fmt, sensitive):
    filename = ("".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in title)[:80] or "Document") + f".{fmt}"
    with store.db() as con:
        con.execute("INSERT INTO reports VALUES(?,?,?,?,?)", (rid, user_id, filename, int(sensitive), store.now()))
    return filename


def _text_font():
    """Arial covers the rupee sign and accents; the PDF built-in font does not."""
    if "Arial" not in pdfmetrics.getRegisteredFontNames():
        path = Path("C:/Windows/Fonts/arial.ttf")
        if not path.exists():
            return "Helvetica"
        pdfmetrics.registerFont(TTFont("Arial", str(path)))
    return "Arial"


def create_document(user_id, title, text, sensitive=False):
    """A PDF of text the AI wrote, such as an email summary."""
    rid = store.new_id("rep")
    title, text = (s.translate({0x202F: " ", 0xA0: " ", 0x2009: " ", 0x2011: "-"}) for s in (title, text))
    st, font = getSampleStyleSheet(), _text_font()
    body = st["BodyText"].clone("body", fontName=font, fontSize=11, leading=16, spaceAfter=8)
    note = body.clone("note", fontSize=9, textColor=colors.grey)
    parts = [Paragraph(escape(line), body) for line in text.splitlines() if line.strip()]
    SimpleDocTemplate(str(REPORTS / f"{rid}.pdf"), pagesize=A4, title=title).build(
        [Paragraph(escape(title), st["Title"].clone("t", fontName=font, fontSize=17, leading=22)),
         Paragraph("Written by the AI assistant. Please check it against the original.", note), Spacer(1, 8), *parts])
    return rid, _record(rid, user_id, title, "pdf", sensitive)


def path_of(report):
    return REPORTS / f"{report['id']}.{report['filename'].rsplit('.', 1)[1]}"
