"""Astra builds in memory. Inputs are never interpreted as filesystem paths."""
from io import BytesIO
from pathlib import Path
import hashlib
import re
from zipfile import ZipFile, ZIP_DEFLATED

from ff.tools.spec import ToolError

STARTERS = ("stock", "tasks", "landing")
SCHEMA = {"type": "object", "additionalProperties": False, "required": ["name", "kind"],
          "properties": {"name": {"type": "string", "maxLength": 48, "minLength": 1},
                         "kind": {"type": "string", "enum": list(STARTERS)}}}


def bundle(name: str, kind: str) -> tuple[bytes, dict]:
    if kind not in STARTERS or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 _-]{0,47}", name):
        raise ToolError("Use stock, tasks or landing and a short public project name in letters and numbers.")
    page = (Path(__file__).parent / "starters" / (kind + ".html")).read_text(encoding="utf8")
    page = page.replace("ASTRA_PROJECT_NAME", name)
    if "<h1>" not in page or name not in page:
        raise ToolError("Template check failed")
    buf = BytesIO()
    with ZipFile(buf, "w", ZIP_DEFLATED) as z:
        z.writestr("index.html", page)
        z.writestr("README.md", f"# {name}\n\nOffline {kind} starter. Extract and open index.html. "
                   "Generated from a local template. No cloud service or authentication. "
                   "Use synthetic data. Keep a backup before clearing browser storage.\n")
    with ZipFile(buf) as check:
        if check.testzip() or check.read("index.html").decode() != page:
            raise ToolError("Archive verification failed")
    data = buf.getvalue()
    return data, {"template": kind, "files": ["index.html", "README.md"], "bytes": len(data),
                  "sha256": hashlib.sha256(data).hexdigest(), "scope": "offline starter, ZIP integrity checked"}


def archive(files: dict[str, str]) -> bytes:
    """Text snapshots only. Never read a path from the server."""
    seen = set()
    total = 0
    buf = BytesIO()
    with ZipFile(buf, "w", ZIP_DEFLATED) as z:
        for path, content in files.items():
            parts = path.lower().split("/")
            if (path.lower() in seen or len(path) > 200 or
                    not re.search(r"\.(?:md|txt|html|css|jsx?|tsx?|json|py|rs|go|java|toml|ya?ml|sql|csv|c|cpp|h)$", path.lower())
                    or any(not re.fullmatch(r"[a-z0-9_][a-z0-9_. -]*", s) or s.endswith((".", " "))
                           or s.split(".")[0] in {"con", "prn", "aux", "nul", "node_modules", "venv"}
                           or re.match(r"(com|lpt)[0-9](\.|$)", s) for s in parts)
                    or re.search("credential|secret|password|id_rsa|private.key", path.lower())
                    or "\x00" in content or re.search(r"(?i)BEGIN [A-Z ]*PRIVATE KEY|(?:api[_-]?key|password|secret|access_token)[\"']?\s*[:=]\s*\S|sk-[a-z0-9_-]{20}", content)):
                raise ValueError("Unsupported path, duplicate or possible secret in selection.")
            total += len(content.encode())
            if total > 1000000:
                raise ValueError("Select less than 1 MB of text.")
            seen.add(path.lower())
            z.writestr(path, content)
    with ZipFile(buf) as check:
        if check.testzip() or len(check.namelist()) != len(files):
            raise ValueError("Archive verification failed.")
    return buf.getvalue()
