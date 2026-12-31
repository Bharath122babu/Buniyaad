"""Rendering a :class:`~.model.Report` as Markdown, PDF (reportlab), DOCX (python-docx), XLSX (openpyxl),
CSV or PPTX (python-pptx). Every renderer returns the file's bytes; nothing here touches the disk.

Spreadsheet safety: text that a spreadsheet would run as a formula (starting with = + - @, or a tab or carriage
return) is written as text: in XLSX the cell's type is set to string, in CSV it gets a leading apostrophe (the
usual defence against CSV injection). Numbers stay numbers.

PDF fonts: reportlab's built-in Helvetica covers Latin-1 only, so the first of FF_REPORT_FONT, FreeSans, Noto
Sans and DejaVu Sans found on the system is embedded instead. reportlab places glyphs without complex-script
shaping, so Devanagari text is legible but its vowel signs and conjuncts may sit in the wrong place; DOCX, PPTX
and Markdown leave shaping to the reader's application and are the formats to use for Hindi reports.
"""
from __future__ import annotations

import csv
import io
import os
import re
from pathlib import Path
from xml.sax.saxutils import escape

from ff.tools.spec import ToolError

from .model import Cell, Report, Table

_FORMULA_START = ("=", "+", "-", "@", "\t", "\r")
FONT_CANDIDATES = (
    "/usr/share/fonts/truetype/freefont/FreeSans.ttf",
    "/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/Library/Fonts/Arial Unicode.ttf",
    "C:\\Windows\\Fonts\\arial.ttf",
)


def _need(module: str, extra: str = "docs"):
    import importlib
    try:
        return importlib.import_module(module)
    except ImportError:
        raise ToolError(f"the Python package for this format is not installed ({module}); install the "
                        f"backend's '{extra}' extra: pip install -e '.[{extra}]'") from None


def _text(cell: Cell) -> str:
    if cell is None:
        return ""
    if isinstance(cell, bool):
        return "yes" if cell else "no"
    if isinstance(cell, float) and cell.is_integer():
        return str(int(cell))
    return str(cell)


def _looks_formula(value: Cell) -> bool:
    return isinstance(value, str) and value.startswith(_FORMULA_START)


# -- Markdown --------------------------------------------------------------------------------------------
def _md_cell(cell: Cell) -> str:
    return _text(cell).replace("\\", "\\\\").replace("|", "\\|").replace("\n", "<br>")


def _md_table(t: Table) -> list[str]:
    lines = [f"**{t.title}**", ""] if t.title else []
    lines.append("| " + " | ".join(_md_cell(c) for c in t.columns) + " |")
    lines.append("| " + " | ".join("---" for _ in t.columns) + " |")
    lines += ["| " + " | ".join(_md_cell(c) for c in row) + " |" for row in t.rows]
    return lines + [""]


def to_markdown(r: Report) -> bytes:
    lines = [f"# {r.title}", ""]
    if r.subtitle:
        lines += [f"*{r.subtitle}*", ""]
    meta = " · ".join(x for x in (r.author, r.date) if x)
    if meta:
        lines += [meta, ""]
    if r.summary:
        lines += [r.summary, ""]
    for s in r.sections:
        lines += [f"{'#' * (s.level + 1)} {s.heading}", ""]
        for p in s.paragraphs:
            lines += [p, ""]
        if s.bullets:
            lines += [f"- {b}" for b in s.bullets] + [""]
        for t in s.tables:
            lines += _md_table(t)
    return ("\n".join(lines).rstrip() + "\n").encode("utf-8")


# -- CSV -------------------------------------------------------------------------------------------------
def to_csv(r: Report, table: int | None = None) -> bytes:
    tables = r.tables()
    if not tables:
        raise ToolError("a CSV report needs a table; this report has none")
    if table is None:
        if len(tables) > 1:
            names = ", ".join(f"{i}: {t.title or s.heading}" for i, (s, t) in enumerate(tables))
            raise ToolError(f"the report has {len(tables)} tables; pick one with csv_table ({names})")
        table = 0
    if not 0 <= table < len(tables):
        raise ToolError(f"csv_table must be 0-{len(tables) - 1}")
    t = tables[table][1]
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\r\n")
    writer.writerow(["'" + c if _looks_formula(c) else c for c in t.columns])
    for row in t.rows:
        writer.writerow(["'" + c if _looks_formula(c) else _text(c) for c in row])
    return buf.getvalue().encode("utf-8-sig")   # the BOM makes Excel read UTF-8 (Hindi) correctly


# -- XLSX ------------------------------------------------------------------------------------------------
def _sheet_name(raw: str, used: set[str]) -> str:
    base = re.sub(r"[\[\]:*?/\\]", " ", raw).strip()[:28] or "Table"
    name, n = base, 2
    while name.lower() in used:
        name = f"{base[:25]} {n}"
        n += 1
    used.add(name.lower())
    return name


def _put(ws, row: int, col: int, value: Cell, bold: bool = False):
    from openpyxl.styles import Font
    cell = ws.cell(row=row, column=col)
    if isinstance(value, str):
        cell.value = value
        if _looks_formula(value):
            cell.data_type = "s"
    else:
        cell.value = value
    if bold:
        cell.font = Font(bold=True)
    return cell


def to_xlsx(r: Report) -> bytes:
    openpyxl = _need("openpyxl")
    from openpyxl.styles import Font
    from openpyxl.utils import get_column_letter
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Report"
    used = {"report"}
    row = 1
    _put(ws, row, 1, r.title).font = Font(bold=True, size=14)
    row += 1
    for extra in (r.subtitle, " · ".join(x for x in (r.author, r.date) if x), r.summary):
        if extra:
            _put(ws, row, 1, extra)
            row += 1
    links = []
    for s in r.sections:
        row += 1
        _put(ws, row, 1, s.heading, bold=True)
        row += 1
        for p in s.paragraphs:
            _put(ws, row, 1, p)
            row += 1
        for b in s.bullets:
            _put(ws, row, 1, f"• {b}")
            row += 1
        for t in s.tables:
            name = _sheet_name(t.title or s.heading, used)
            links.append(name)
            _put(ws, row, 1, f"Table: see sheet '{name}'")
            row += 1
            tsheet = wb.create_sheet(name)
            for c, col in enumerate(t.columns, 1):
                _put(tsheet, 1, c, col, bold=True)
            for rr, values in enumerate(t.rows, 2):
                for c, value in enumerate(values, 1):
                    _put(tsheet, rr, c, value)
            tsheet.freeze_panes = "A2"
            for c, col in enumerate(t.columns, 1):
                width = max([len(col)] + [len(_text(v[c - 1])) for v in t.rows[:200]])
                tsheet.column_dimensions[get_column_letter(c)].width = min(60, max(8, width + 2))
    ws.column_dimensions["A"].width = 100
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


# -- DOCX ------------------------------------------------------------------------------------------------
def to_docx(r: Report) -> bytes:
    docx = _need("docx")
    doc = docx.Document()
    doc.core_properties.title = r.title[:255]
    if r.author:
        doc.core_properties.author = r.author[:255]
    doc.add_heading(r.title, level=0)
    if r.subtitle:
        doc.add_paragraph(r.subtitle, style="Subtitle")
    meta = " · ".join(x for x in (r.author, r.date) if x)
    if meta:
        doc.add_paragraph(meta)
    if r.summary:
        doc.add_paragraph(r.summary)
    for s in r.sections:
        doc.add_heading(s.heading, level=s.level)
        for p in s.paragraphs:
            doc.add_paragraph(p)
        for b in s.bullets:
            doc.add_paragraph(b, style="List Bullet")
        for t in s.tables:
            if t.title:
                doc.add_paragraph(t.title, style="Caption")
            table = doc.add_table(rows=1, cols=len(t.columns))
            table.style = "Table Grid"
            for cell, name in zip(table.rows[0].cells, t.columns):
                cell.text = ""
                cell.paragraphs[0].add_run(name).bold = True
            for values in t.rows:
                cells = table.add_row().cells
                for cell, value in zip(cells, values):
                    cell.text = _text(value)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


# -- PPTX ------------------------------------------------------------------------------------------------
SLIDE_ITEMS = 10
SLIDE_ROWS = 12
SLIDE_COLUMNS = 8


def to_pptx(r: Report) -> bytes:
    pptx = _need("pptx")
    from pptx.util import Inches, Pt
    prs = pptx.Presentation()
    prs.slide_width, prs.slide_height = Inches(13.333), Inches(7.5)
    title_layout, body_layout, only_title = prs.slide_layouts[0], prs.slide_layouts[1], prs.slide_layouts[5]
    first = prs.slides.add_slide(title_layout)
    first.shapes.title.text = r.title
    sub = " · ".join(x for x in (r.subtitle, r.author, r.date) if x)
    if len(first.placeholders) > 1:
        first.placeholders[1].text = sub or r.summary[:300]
    for s in r.sections:
        items = [(p, 0) for p in s.paragraphs] + [(b, 1) for b in s.bullets]
        chunks = [items[i:i + SLIDE_ITEMS] for i in range(0, len(items), SLIDE_ITEMS)] or ([] if s.tables else [[]])
        for n, chunk in enumerate(chunks):
            slide = prs.slides.add_slide(body_layout)
            slide.shapes.title.text = s.heading + (f" ({n + 1}/{len(chunks)})" if len(chunks) > 1 else "")
            body = slide.placeholders[1].text_frame
            body.clear()
            for k, (text, level) in enumerate(chunk):
                para = body.paragraphs[0] if k == 0 else body.add_paragraph()
                para.text = text[:1000]
                para.level = level
                para.font.size = Pt(18 if level == 0 else 16)
        for t in s.tables:
            cols = t.columns[:SLIDE_COLUMNS]
            pages = [t.rows[i:i + SLIDE_ROWS] for i in range(0, len(t.rows), SLIDE_ROWS)] or [[]]
            for n, rows in enumerate(pages):
                slide = prs.slides.add_slide(only_title)
                label = t.title or s.heading
                slide.shapes.title.text = label + (f" ({n + 1}/{len(pages)})" if len(pages) > 1 else "")
                shape = slide.shapes.add_table(len(rows) + 1, len(cols), Inches(0.5), Inches(1.5), Inches(12.3),
                                               Inches(0.4) * (len(rows) + 1))
                grid = shape.table
                for c, name in enumerate(cols):
                    grid.cell(0, c).text = name
                for rr, values in enumerate(rows, 1):
                    for c in range(len(cols)):
                        grid.cell(rr, c).text = _text(values[c])[:200]
            if len(t.columns) > SLIDE_COLUMNS:
                note = prs.slides[-1].notes_slide.notes_text_frame
                note.text = f"Only the first {SLIDE_COLUMNS} of {len(t.columns)} columns fit on the slide."
    buf = io.BytesIO()
    prs.save(buf)
    return buf.getvalue()


# -- PDF -------------------------------------------------------------------------------------------------
def pdf_font() -> tuple[str, str | None]:
    """(font name, file) for PDF text: FF_REPORT_FONT or the first Unicode TTF found, else Helvetica."""
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    configured = os.environ.get("FF_REPORT_FONT", "").strip()
    for path in ((configured,) if configured else ()) + FONT_CANDIDATES:
        if path and Path(path).is_file():
            name = "FFReport-" + re.sub(r"\W", "", Path(path).stem)[:30]
            if name not in pdfmetrics.getRegisteredFontNames():
                try:
                    pdfmetrics.registerFont(TTFont(name, path))
                except Exception:   # noqa: BLE001, S112 - an unreadable font file falls through to the next one
                    continue
            return name, path
    return "Helvetica", None


def to_pdf(r: Report) -> bytes:
    _need("reportlab")
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import ListFlowable, ListItem, Paragraph, SimpleDocTemplate, Spacer, TableStyle
    from reportlab.platypus import Table as PdfTable

    font, _ = pdf_font()
    base = getSampleStyleSheet()
    body = ParagraphStyle("FFBody", parent=base["BodyText"], fontName=font, fontSize=10.5, leading=14)
    small = ParagraphStyle("FFSmall", parent=body, fontSize=8.5, leading=10.5)
    head = {lvl: ParagraphStyle(f"FFH{lvl}", parent=base[f"Heading{lvl + 1}"], fontName=font) for lvl in (1, 2, 3)}
    title = ParagraphStyle("FFTitle", parent=base["Title"], fontName=font)

    def para(text: str, style=body) -> Paragraph:
        return Paragraph(escape(text).replace("\n", "<br/>"), style)

    story: list = [para(r.title, title)]
    for extra in (r.subtitle, " · ".join(x for x in (r.author, r.date) if x), r.summary):
        if extra:
            story.append(para(extra))
    for s in r.sections:
        story += [Spacer(1, 4 * mm), para(s.heading, head[s.level])]
        story += [para(p) for p in s.paragraphs]
        if s.bullets:
            story.append(ListFlowable([ListItem(para(b), leftIndent=12) for b in s.bullets], bulletType="bullet",
                                      start="•", leftIndent=12))
        for t in s.tables:
            if t.title:
                story.append(para(t.title, head[3]))
            data = [[para(c, small) for c in t.columns]] + [[para(_text(v), small) for v in row] for row in t.rows]
            width = (A4[0] - 40 * mm) / len(t.columns)
            table = PdfTable(data, colWidths=[width] * len(t.columns), repeatRows=1)
            table.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.4, colors.grey),
                                       ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e8eef7")),
                                       ("VALIGN", (0, 0), (-1, -1), "TOP")]))
            story += [Spacer(1, 2 * mm), table]
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, title=r.title[:200], author=r.author[:200],
                            leftMargin=20 * mm, rightMargin=20 * mm, topMargin=18 * mm, bottomMargin=18 * mm)
    doc.build(story)
    return buf.getvalue()


def render(report: Report, fmt: str, *, csv_table: int | None = None) -> bytes:
    """The bytes of ``report`` in ``fmt`` (md, pdf, docx, xlsx, csv, pptx)."""
    if fmt == "md":
        return to_markdown(report)
    if fmt == "csv":
        return to_csv(report, csv_table)
    if fmt == "xlsx":
        return to_xlsx(report)
    if fmt == "docx":
        return to_docx(report)
    if fmt == "pptx":
        return to_pptx(report)
    if fmt == "pdf":
        return to_pdf(report)
    raise ToolError("format must be md, pdf, docx, xlsx, csv or pptx")
