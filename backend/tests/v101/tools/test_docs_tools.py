"""Document tools: every report format written and read back with the real libraries, the readers' limits."""
from __future__ import annotations

import csv
import io
import zipfile
from pathlib import Path

import pytest

from ff.tools.docs import DocTools, render_report
from ff.tools.docs.model import parse_report
from ff.tools.fs import FileTools
from ff.tools.spec import ToolError

REPORT = {
    "title": "Tiffin business — March review",
    "subtitle": "Sales and costs",
    "author": "Scribe",
    "date": "2026-03-31",
    "summary": "Sales grew; costs held.",
    "sections": [
        {"heading": "Sales", "paragraphs": ["Plates sold rose to 412.", "थाली की बिक्री बढ़ी।"],
         "bullets": ["Weekdays strongest", "Sunday closed"],
         "tables": [{"title": "Weekly sales", "columns": ["Week", "Plates", "Revenue (₹)"],
                     "rows": [["W1", 98, 7840], ["W2", 104, 8320.5], ["=HYPERLINK(\"x\")", None, True]]}]},
        {"heading": "Next steps", "level": 2, "bullets": ["Add a lunch combo"]},
    ],
}


@pytest.fixture
def docs(ws, scratch):
    files = FileTools(ws, diagnose=None, scratch=scratch)
    return DocTools(ws, state=files.state)


@pytest.mark.parametrize("fmt", ["md", "pdf", "docx", "xlsx", "pptx"])
def test_write_then_read_back(fmt, docs, ws, ctx):
    out = docs.write(ctx, f"reports/march.{fmt}", fmt, REPORT)
    assert out["created"] and (ws / "reports" / f"march.{fmt}").is_file()
    read = docs.read(ctx, f"reports/march.{fmt}")
    text = read["text"]
    assert "Tiffin business" in text and "Weekdays strongest" in text and "Add a lunch combo" in text
    assert "W2" in text and "7840" in text
    if fmt != "pdf":   # reportlab places Devanagari without shaping; the other formats keep the text exactly
        assert "थाली की बिक्री बढ़ी।" in text


def test_markdown_shape(ctx):
    md = render_report(REPORT, "md").decode()
    assert md.startswith("# Tiffin business — March review\n\n*Sales and costs*\n\nScribe · 2026-03-31")
    assert "## Sales" in md and "### Next steps" in md and "- Sunday closed" in md
    assert "| Week | Plates | Revenue (₹) |" in md and "| W2 | 104 | 8320.5 |" in md
    assert "| =HYPERLINK(\"x\") |  | yes |" in md


def test_csv_needs_one_table_and_defuses_formulas(ctx):
    data = render_report(REPORT, "csv")
    assert data.startswith(b"\xef\xbb\xbf")
    rows = list(csv.reader(io.StringIO(data.decode("utf-8-sig"))))
    assert rows[0] == ["Week", "Plates", "Revenue (₹)"] and rows[2] == ["W2", "104", "8320.5"]
    assert rows[3][0] == "'=HYPERLINK(\"x\")"
    two = {**REPORT, "sections": [REPORT["sections"][0], {"heading": "B", "tables": [{"columns": ["x"], "rows": [[1]]}]}]}
    with pytest.raises(ToolError, match="pick one with csv_table"):
        render_report(two, "csv")
    assert render_report(two, "csv", csv_table=1).decode("utf-8-sig").splitlines() == ["x", "1"]
    with pytest.raises(ToolError, match="needs a table"):
        render_report({"title": "t", "sections": [{"heading": "h"}]}, "csv")


def test_xlsx_keeps_numbers_and_writes_formula_text_as_text(docs, ws, ctx):
    import openpyxl
    docs.write(ctx, "r.xlsx", "xlsx", REPORT)
    wb = openpyxl.load_workbook(ws / "r.xlsx")
    assert wb.sheetnames == ["Report", "Weekly sales"]
    sheet = wb["Weekly sales"]
    assert [c.value for c in sheet[1]] == ["Week", "Plates", "Revenue (₹)"]
    assert sheet["B2"].value == 98 and sheet["C3"].value == 8320.5
    assert sheet["A4"].data_type == "s" and sheet["A4"].value == "=HYPERLINK(\"x\")"


def test_docx_has_real_headings_bullets_and_table(docs, ws, ctx):
    import docx
    docs.write(ctx, "r.docx", "docx", REPORT)
    d = docx.Document(str(ws / "r.docx"))
    styles = [(p.style.name, p.text) for p in d.paragraphs if p.text]
    assert ("Title", REPORT["title"]) in styles and ("Heading 1", "Sales") in styles
    assert ("List Bullet", "Sunday closed") in styles and ("Heading 2", "Next steps") in styles
    assert d.tables[0].rows[2].cells[2].text == "8320.5"


def test_pptx_slides(docs, ws, ctx):
    import pptx
    docs.write(ctx, "r.pptx", "pptx", REPORT)
    prs = pptx.Presentation(str(ws / "r.pptx"))
    titles = [s.shapes.title.text for s in prs.slides]
    assert titles == [REPORT["title"], "Sales", "Weekly sales", "Next steps"]
    read = docs.read(ctx, "r.pptx")
    assert read["meta"]["slides"] == 4 and "--- slide 3 ---" in read["text"]


def test_pdf_is_a_pdf_with_unicode_font(docs, ws, ctx):
    docs.write(ctx, "r.pdf", "pdf", REPORT)
    data = (ws / "r.pdf").read_bytes()
    assert data.startswith(b"%PDF")
    read = docs.read(ctx, "r.pdf")
    assert read["meta"]["pages"] >= 1 and "₹" in read["text"]


def test_overwrite_rules_and_snapshot(docs, ws, ctx):
    docs.write(ctx, "r.md", "md", REPORT)
    with pytest.raises(ToolError, match="already exists"):
        docs.write(ctx, "r.md", "md", REPORT)
    first = (ws / "r.md").read_bytes()
    docs.write(ctx, "r.md", "md", {**REPORT, "title": "New"}, overwrite=True)
    assert (ws / "r.md").read_text().startswith("# New")
    snap = docs.state.before(ctx.run_id, "r.md")
    assert snap is not None and not snap.existed      # the run created it, so its before-state is "absent"
    assert first != (ws / "r.md").read_bytes()


def test_write_refuses_bad_paths(docs, ctx):
    with pytest.raises(ToolError, match="must end with .pdf"):
        docs.write(ctx, "r.docx", "pdf", REPORT)
    with pytest.raises(ToolError):
        docs.write(ctx, "../outside.md", "md", REPORT)
    with pytest.raises(ToolError):
        docs.write(ctx, ".github/r.md", "md", REPORT)
    with pytest.raises(ToolError, match="format must be"):
        docs.write(ctx, "r.odt", "odt", REPORT)


def test_report_model_limits():
    with pytest.raises(ToolError, match="has 3 cells but the table has 2 columns"):
        parse_report({"title": "t", "sections": [{"heading": "h", "tables": [{"columns": ["a", "b"],
                                                                             "rows": [[1, 2, 3]]}]}]})
    short = parse_report({"title": "t", "sections": [{"heading": "h", "tables": [{"columns": ["a", "b"],
                                                                                 "rows": [[1]]}]}]})
    assert short.sections[0].tables[0].rows == [[1, None]]


def test_read_csv_xlsx_caps(docs, ws, ctx):
    (ws / "big.csv").write_text("name;qty\n" + "".join(f"item{i};{i}\n" for i in range(500)))
    out = docs.read(ctx, "big.csv", max_rows=10)
    assert out["meta"]["delimiter"] == ";" and out["meta"]["rows"] == 501 and out["meta"]["rows_shown"] == 10
    assert "| item8 | 8 |" in out["text"] and "item20" not in out["text"]
    import openpyxl
    wb = openpyxl.Workbook()
    wb.active.title = "Stock"
    for i in range(1, 301):
        wb.active.append([f"r{i}", i, f"=B{i}*2"])
    wb.create_sheet("Other").append(["x"])
    wb.save(ws / "stock.xlsx")
    out = docs.read(ctx, "stock.xlsx", sheet="Stock", max_rows=5)
    assert out["meta"]["read"][0]["rows"] == 300 and "| r5 | 5 |" in out["text"]
    assert "=B" not in out["text"]          # formulas are never shown; this file has no cached values
    with pytest.raises(ToolError, match="no sheet named"):
        docs.read(ctx, "stock.xlsx", sheet="Nope")


def test_read_pdf_pages_and_html_and_text(docs, ws, ctx):
    pages = {"title": "P", "sections": [{"heading": f"Part {i}", "paragraphs": ["word " * 600]} for i in range(6)]}
    docs.write(ctx, "long.pdf", "pdf", pages)
    total = docs.read(ctx, "long.pdf")["meta"]["pages"]
    assert total >= 3
    out = docs.read(ctx, "long.pdf", pages="2")
    assert out["text"].startswith("--- page 2 ---") and "--- page 1 ---" not in out["text"]
    with pytest.raises(ToolError, match="none of"):
        docs.read(ctx, "long.pdf", pages="900")
    (ws / "page.html").write_text("<html><head><title>T</title><script>evil()</script></head>"
                                  "<body><p>Hello <b>there</b></p></body></html>")
    html = docs.read(ctx, "page.html")
    assert "Hello there" in html["text"] and "evil" not in html["text"] and html["meta"]["title"] == "T"
    (ws / "notes.md").write_text("# Notes\n")
    assert docs.read(ctx, "notes.md")["text"] == "# Notes\n"


def test_read_refuses_other_types_damaged_files_and_zip_bombs(docs, ws, ctx):
    (ws / "img.png").write_bytes(b"\x89PNG")
    with pytest.raises(ToolError, match="ocr.image"):
        docs.read(ctx, "img.png")
    (ws / "bad.docx").write_bytes(b"not a zip")
    with pytest.raises(ToolError, match="not a valid zip"):
        docs.read(ctx, "bad.docx")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("word/document.xml", b"\0" * 20_000_000)
    (ws / "bomb.docx").write_bytes(buf.getvalue())
    with pytest.raises(ToolError, match="zip bomb"):
        docs.read(ctx, "bomb.docx")
    with pytest.raises(ToolError, match="File not found"):
        docs.read(ctx, "missing.pdf")


def test_long_text_spills_to_scratch(docs, ws, ctx):
    (ws / "long.txt").write_text("".join(f"line {i}\n" for i in range(5000)))
    out = docs.read(ctx, "long.txt")
    assert out["truncated"] and out["spilled_to"] and "line 4999" in Path(out["spilled_to"]).read_text()


def test_specs(docs, ctx):
    specs = {s.name: s for s in docs.specs()}
    assert specs["docs.read"].tier == "T0" and specs["docs.write_report"].tier == "T1"
    assert specs["docs.write_report"].resource_ids({"path": "a/b.md"}) == ("file:a/b.md",)
    out = specs["docs.write_report"].handler(ctx, {"path": "x.md", "format": "md", "report": REPORT})
    assert out["format"] == "md"
