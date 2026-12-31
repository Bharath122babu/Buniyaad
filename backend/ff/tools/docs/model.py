"""The structured report model shared by docs.write_report, comms.drop_report and the Scribe.

A report is a title, optional subtitle/author/date/summary, and sections; a section has a heading and any of
paragraphs, bullets and tables (columns plus rows of text, numbers, booleans or empty cells). The JSON Schema
below is what the model sees; :func:`parse_report` turns a validated dict into dataclasses and enforces the
limits the schema cannot express (every row as wide as its columns).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from ff.tools.spec import ToolError

FORMATS = ("md", "pdf", "docx", "xlsx", "csv", "pptx")
EXTENSIONS = {"md": ".md", "pdf": ".pdf", "docx": ".docx", "xlsx": ".xlsx", "csv": ".csv", "pptx": ".pptx"}
MAX_SECTIONS = 100
MAX_ROWS = 5000
MAX_COLUMNS = 50
CELL_CHARS = 2000

_TEXT = {"type": "string", "maxLength": 20_000}
_CELL = {"type": ["string", "number", "boolean", "null"], "maxLength": CELL_CHARS}
TABLE_SCHEMA: dict[str, Any] = {
    "type": "object", "additionalProperties": False, "required": ["columns", "rows"],
    "properties": {
        "title": {"type": "string", "maxLength": 200},
        "columns": {"type": "array", "minItems": 1, "maxItems": MAX_COLUMNS,
                    "items": {"type": "string", "maxLength": 200}},
        "rows": {"type": "array", "maxItems": MAX_ROWS,
                 "items": {"type": "array", "maxItems": MAX_COLUMNS, "items": _CELL}},
    },
}
REPORT_SCHEMA: dict[str, Any] = {
    "type": "object", "additionalProperties": False, "required": ["title", "sections"],
    "properties": {
        "title": {"type": "string", "minLength": 1, "maxLength": 300},
        "subtitle": {"type": "string", "maxLength": 300},
        "author": {"type": "string", "maxLength": 200},
        "date": {"type": "string", "maxLength": 40},
        "summary": _TEXT,
        "sections": {"type": "array", "minItems": 1, "maxItems": MAX_SECTIONS, "items": {
            "type": "object", "additionalProperties": False, "required": ["heading"],
            "properties": {
                "heading": {"type": "string", "minLength": 1, "maxLength": 300},
                "level": {"type": "integer", "minimum": 1, "maximum": 3},
                "paragraphs": {"type": "array", "maxItems": 200, "items": _TEXT},
                "bullets": {"type": "array", "maxItems": 200, "items": {"type": "string", "maxLength": 2000}},
                "tables": {"type": "array", "maxItems": 20, "items": TABLE_SCHEMA},
            }}},
    },
}

Cell = str | int | float | bool | None


@dataclass
class Table:
    columns: list[str]
    rows: list[list[Cell]]
    title: str = ""


@dataclass
class Section:
    heading: str
    level: int = 1
    paragraphs: list[str] = field(default_factory=list)
    bullets: list[str] = field(default_factory=list)
    tables: list[Table] = field(default_factory=list)


@dataclass
class Report:
    title: str
    sections: list[Section]
    subtitle: str = ""
    author: str = ""
    date: str = ""
    summary: str = ""

    def tables(self) -> list[tuple[Section, Table]]:
        return [(s, t) for s in self.sections for t in s.tables]


def parse_report(data: dict[str, Any]) -> Report:
    """A Report from a dict shaped like REPORT_SCHEMA (call after schema validation)."""
    if not isinstance(data, dict) or not isinstance(data.get("sections"), list) or not data.get("title"):
        raise ToolError("a report needs a title and at least one section")
    sections = []
    for i, s in enumerate(data["sections"], 1):
        tables = []
        for j, t in enumerate(s.get("tables") or [], 1):
            columns = [str(c) for c in t.get("columns") or []]
            if not columns:
                raise ToolError(f"section {i} table {j} has no columns")
            rows = []
            for k, row in enumerate(t.get("rows") or [], 1):
                if len(row) > len(columns):
                    raise ToolError(f"section {i} table {j} row {k} has {len(row)} cells but the table has "
                                    f"{len(columns)} columns")
                cells = [c if c is None or isinstance(c, (bool, int, float)) else str(c)[:CELL_CHARS] for c in row]
                rows.append(cells + [None] * (len(columns) - len(cells)))
            tables.append(Table(columns, rows, str(t.get("title") or "")))
        sections.append(Section(str(s["heading"]), int(s.get("level") or 1), [str(p) for p in s.get("paragraphs") or []],
                                [str(b) for b in s.get("bullets") or []], tables))
    if not sections:
        raise ToolError("a report needs at least one section")
    return Report(str(data["title"]), sections, str(data.get("subtitle") or ""), str(data.get("author") or ""),
                  str(data.get("date") or ""), str(data.get("summary") or ""))
