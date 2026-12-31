"""Reading documents as text: PDF (pypdf), DOCX (python-docx), XLSX (openpyxl, cached values, never formulas),
CSV, PPTX (python-pptx), Markdown, plain text and HTML (visible text only).

Every reader takes the file's bytes and returns ``(text, meta)``. Office files are zip archives: before one is
opened its members are counted and their uncompressed size summed, so a zip bomb is refused rather than
expanded. Spreadsheets are read with ``data_only=True``: a cell shows the value Excel last calculated, never the
formula, and a formula that was never calculated (a file written by a script, not saved by Excel) reads as
empty.
"""
from __future__ import annotations

import csv
import io
import zipfile
from typing import Any

from ff.tools.spec import ToolError

from .write import _need

MAX_PDF_PAGES = 200
DEFAULT_PDF_PAGES = 50
MAX_SHEETS = 20
DEFAULT_ROWS = 200
MAX_ROWS = 2000
MAX_COLUMNS = 50
ZIP_MAX_UNCOMPRESSED = 200_000_000
ZIP_MAX_MEMBERS = 10_000
ZIP_MAX_RATIO = 200

READERS = {".pdf": "pdf", ".docx": "docx", ".xlsx": "xlsx", ".xlsm": "xlsx", ".csv": "csv", ".tsv": "csv",
           ".pptx": "pptx", ".md": "markdown", ".markdown": "markdown", ".txt": "text", ".html": "html",
           ".htm": "html"}


def check_zip(data: bytes, what: str) -> None:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            infos = z.infolist()
    except zipfile.BadZipFile:
        raise ToolError(f"this {what} file is damaged or not really a {what} (it is not a valid zip archive)") from None
    if len(infos) > ZIP_MAX_MEMBERS:
        raise ToolError(f"this {what} has {len(infos)} parts; files with more than {ZIP_MAX_MEMBERS} are refused")
    total = sum(i.file_size for i in infos)
    packed = sum(i.compress_size for i in infos) or 1
    if total > ZIP_MAX_UNCOMPRESSED or total / packed > ZIP_MAX_RATIO and total > 10_000_000:
        raise ToolError(f"this {what} would expand to {total // 1_000_000} MB; it looks like a zip bomb and was "
                        "not opened")


def _pages(spec: str | None, count: int) -> list[int]:
    """1-based page numbers from "3", "2-5" or "1,4,7-9" (default: the first DEFAULT_PDF_PAGES)."""
    if not spec:
        return list(range(1, min(count, DEFAULT_PDF_PAGES) + 1))
    out: list[int] = []
    for part in spec.replace(" ", "").split(","):
        if not part:
            continue
        lo, _, hi = part.partition("-")
        try:
            a, b = int(lo), int(hi or lo)
        except ValueError:
            raise ToolError(f"pages must look like 3, 2-5 or 1,4,7-9 (got {spec!r})") from None
        if a < 1 or b < a:
            raise ToolError(f"bad page range {part!r}")
        out.extend(p for p in range(a, b + 1) if p <= count)
    out = sorted(set(out))
    if not out:
        raise ToolError(f"the document has {count} page(s); none of {spec!r} exist")
    if len(out) > MAX_PDF_PAGES:
        raise ToolError(f"at most {MAX_PDF_PAGES} pages per call")
    return out


def read_pdf(data: bytes, pages: str | None = None) -> tuple[str, dict[str, Any]]:
    pypdf = _need("pypdf")
    from pypdf.errors import PdfReadError
    try:
        reader = pypdf.PdfReader(io.BytesIO(data))
        if reader.is_encrypted and not reader.decrypt(""):
            raise ToolError("the PDF is password-protected; it cannot be read without the password (ask the founder "
                            "for an unprotected copy)")
        count = len(reader.pages)
    except PdfReadError as e:
        raise ToolError(f"the PDF could not be read: {e}") from None
    chosen = _pages(pages, count)
    parts, empty = [], 0
    for n in chosen:
        try:
            text = reader.pages[n - 1].extract_text() or ""
        except Exception as e:   # noqa: BLE001 - one broken page must not lose the rest
            text = f"(page could not be read: {type(e).__name__})"
        if not text.strip():
            empty += 1
        parts.append(f"--- page {n} ---\n{text.strip()}")
    meta: dict[str, Any] = {"pages": count, "pages_read": chosen if len(chosen) <= 20 else [chosen[0], chosen[-1]],
                            "pages_without_text": empty}
    info = reader.metadata
    if info and info.title:
        meta["title"] = str(info.title)[:200]
    if count > len(chosen) and not pages:
        meta["note"] = f"read pages 1-{len(chosen)} of {count}; pass pages for the rest"
    if empty == len(chosen):
        meta["note"] = ("no text layer on these pages: it may be a scan. Export the pages as images and use "
                        "ocr.image to read them")
    return "\n\n".join(parts), meta


def read_docx(data: bytes) -> tuple[str, dict[str, Any]]:
    check_zip(data, "DOCX")
    docx = _need("docx")
    from docx.table import Table
    from docx.text.paragraph import Paragraph
    try:
        doc = docx.Document(io.BytesIO(data))
    except Exception as e:   # noqa: BLE001 - python-docx raises many types for a malformed package
        raise ToolError(f"the DOCX could not be read: {type(e).__name__}: {e}") from None
    lines: list[str] = []
    paragraphs = tables = 0
    for element in doc.element.body.iterchildren():
        tag = element.tag.rsplit("}", 1)[-1]
        if tag == "p":
            p = Paragraph(element, doc)
            text = p.text.strip()
            if not text:
                continue
            paragraphs += 1
            style = (p.style.name if p.style is not None else "") or ""
            if style == "Title":
                lines.append(f"# {text}")
            elif style.startswith("Heading"):
                level = style.split()[-1]
                lines.append(f"{'#' * (int(level) + 1 if level.isdigit() else 2)} {text}")
            elif "List" in style:
                lines.append(f"- {text}")
            else:
                lines.append(text)
        elif tag == "tbl":
            tables += 1
            for i, row in enumerate(Table(element, doc).rows):
                lines.append("| " + " | ".join(c.text.strip().replace("\n", " ") for c in row.cells) + " |")
                if i == 0:
                    lines.append("| " + " | ".join("---" for _ in row.cells) + " |")
            lines.append("")
    meta = {"paragraphs": paragraphs, "tables": tables}
    if doc.core_properties.title:
        meta["title"] = doc.core_properties.title[:200]
    return "\n".join(lines), meta


def _cell_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).replace("\n", " ").replace("|", "\\|")


def read_xlsx(data: bytes, sheet: str | None = None, max_rows: int = DEFAULT_ROWS) -> tuple[str, dict[str, Any]]:
    check_zip(data, "XLSX")
    openpyxl = _need("openpyxl")
    try:
        wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception as e:   # noqa: BLE001 - openpyxl raises many types for a malformed workbook
        raise ToolError(f"the XLSX could not be read: {type(e).__name__}: {e}") from None
    try:
        names = wb.sheetnames
        if sheet is not None and sheet not in names:
            raise ToolError(f"no sheet named {sheet!r}; the sheets are: {', '.join(names)}")
        chosen = [sheet] if sheet else names[:MAX_SHEETS]
        parts, info = [], []
        for name in chosen:
            ws = wb[name]
            rows_out, total, cut_cols = [], 0, False
            for row in ws.iter_rows(values_only=True):
                total += 1
                if len(rows_out) < max_rows:
                    values = list(row)
                    while values and values[-1] is None:
                        values.pop()
                    if len(values) > MAX_COLUMNS:
                        values, cut_cols = values[:MAX_COLUMNS], True
                    rows_out.append(values)
            while rows_out and not rows_out[-1]:
                rows_out.pop()
            width = max((len(r) for r in rows_out), default=0)
            lines = [f"## Sheet: {name}"]
            for i, values in enumerate(rows_out):
                cells = [_cell_text(v) for v in values] + [""] * (width - len(values))
                lines.append("| " + " | ".join(cells) + " |")
                if i == 0 and width:
                    lines.append("| " + " | ".join("---" for _ in range(width)) + " |")
            if total > len(rows_out) and total > max_rows:
                lines.append(f"(showing {len(rows_out)} of {total} rows; raise max_rows, at most {MAX_ROWS})")
            parts.append("\n".join(lines))
            info.append({"name": name, "rows": total, "rows_shown": len(rows_out), "columns_cut": cut_cols})
        meta = {"sheets": names, "read": info, "values": "cached values (formulas are not shown)"}
        if len(names) > len(chosen):
            meta["note"] = f"read the first {len(chosen)} of {len(names)} sheets; pass sheet for another"
        return "\n\n".join(parts), meta
    finally:
        wb.close()


def read_csv(data: bytes, max_rows: int = DEFAULT_ROWS, tab: bool = False) -> tuple[str, dict[str, Any]]:
    text = data.decode("utf-8-sig", errors="replace")
    sample = text[:8192]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters="\t" if tab else ",;\t|")
    except csv.Error:
        dialect = csv.excel_tab if tab else csv.excel
    rows, total = [], 0
    for row in csv.reader(io.StringIO(text), dialect):
        total += 1
        if len(rows) < max_rows:
            rows.append(row[:MAX_COLUMNS])
    width = max((len(r) for r in rows), default=0)
    lines = []
    for i, row in enumerate(rows):
        lines.append("| " + " | ".join(_cell_text(c) for c in row + [""] * (width - len(row))) + " |")
        if i == 0 and width:
            lines.append("| " + " | ".join("---" for _ in range(width)) + " |")
    if total > len(rows):
        lines.append(f"(showing {len(rows)} of {total} rows; raise max_rows, at most {MAX_ROWS})")
    return "\n".join(lines), {"rows": total, "rows_shown": len(rows), "columns": width,
                              "delimiter": getattr(dialect, "delimiter", ",")}


def read_pptx(data: bytes) -> tuple[str, dict[str, Any]]:
    check_zip(data, "PPTX")
    pptx = _need("pptx")
    try:
        prs = pptx.Presentation(io.BytesIO(data))
    except Exception as e:   # noqa: BLE001 - python-pptx raises many types for a malformed package
        raise ToolError(f"the PPTX could not be read: {type(e).__name__}: {e}") from None
    parts = []
    for n, slide in enumerate(prs.slides, 1):
        lines = [f"--- slide {n} ---"]
        title = slide.shapes.title
        if title is not None and title.has_text_frame and title.text_frame.text.strip():
            lines.append(f"# {title.text_frame.text.strip()}")
        for shape in slide.shapes:
            if title is not None and shape.shape_id == title.shape_id:
                continue
            if shape.has_text_frame:
                for para in shape.text_frame.paragraphs:
                    text = "".join(run.text for run in para.runs).strip()
                    if text:
                        lines.append(("  " * para.level) + f"- {text}")
            if getattr(shape, "has_table", False) and shape.has_table:
                for i, row in enumerate(shape.table.rows):
                    lines.append("| " + " | ".join(c.text.strip().replace("\n", " ") for c in row.cells) + " |")
                    if i == 0:
                        lines.append("| " + " | ".join("---" for _ in row.cells) + " |")
        if slide.has_notes_slide:
            notes = slide.notes_slide.notes_text_frame.text.strip()
            if notes:
                lines.append(f"Notes: {notes}")
        parts.append("\n".join(lines))
    return "\n\n".join(parts), {"slides": len(prs.slides)}


def read_html(data: bytes) -> tuple[str, dict[str, Any]]:
    from ff.tools.web.fetch import page_text
    title, text = page_text(data, "text/html; charset=utf-8")
    return text, ({"title": title} if title else {})


def read_bytes(data: bytes, kind: str, *, pages: str | None = None, sheet: str | None = None,
               max_rows: int = DEFAULT_ROWS, tab: bool = False) -> tuple[str, dict[str, Any]]:
    if not 1 <= max_rows <= MAX_ROWS:
        raise ToolError(f"max_rows must be 1-{MAX_ROWS}")
    if kind == "pdf":
        return read_pdf(data, pages)
    if kind == "docx":
        return read_docx(data)
    if kind == "xlsx":
        return read_xlsx(data, sheet, max_rows)
    if kind == "csv":
        return read_csv(data, max_rows, tab)
    if kind == "pptx":
        return read_pptx(data)
    if kind == "html":
        return read_html(data)
    if kind in ("markdown", "text"):
        if b"\0" in data[:8192]:
            raise ToolError("this file holds binary data, not text")
        return data.decode("utf-8-sig", errors="replace"), {}
    raise ToolError(f"unsupported document type {kind!r}")
