"""tests.run: run targeted tests (pytest node ids or vitest files) and get structured results.

Usage::

    tests = TestTools(root, terminals=session_manager, scratch=files.state.scratch)
    specs = tests.specs()

Only two runners are on the allow-list, each in a fixed command shape the tool builds itself (an agent passes
targets and options, never a command line):

- pytest: ``<python> -m pytest -q --tb=short -p no:cacheprovider --junitxml=<scratch> [-k ...] [--maxfail n]
  [--cov=. --cov-report=json:<scratch>] -- <targets>``. ``<python>`` is FF_TEST_PYTHON, else the workspace's own
  ``.venv``/``venv`` interpreter, else ``python3`` on PATH. Coverage needs pytest-cov in that interpreter.
- vitest: the project's own ``node_modules/.bin/vitest run --reporter=json --outputFile=<scratch> [-t ...]
  [--bail n] [--coverage...] <targets>`` (never downloaded with npx). Coverage needs @vitest/coverage-v8 or
  @vitest/coverage-istanbul in the project.

The command runs in the run's own "tests" terminal session (the founder sees it in the terminal panel), in the
workspace root, and its machine-readable report (JUnit XML or vitest JSON) is parsed into counts and failures
with their messages. Running a project's tests runs its code, as the terminal's test allow-list does, so this is
T1. With FF_AGENT_ISOLATE_TESTS=1 the founder has asked that Python tests never run on this computer, so pytest
runs are refused here (``terminal.run`` sends the approved suite to Docker).
"""
from __future__ import annotations

import json
import os
import re
import shutil
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from ff.agentsys.config import AgentConfig
from ff.devices.terminal import SessionManager
from ff.devices.terminal.named import NamedSessions
from ff.tools.fs.paths import Confined
from ff.tools.fs.truncate import ScratchSpace
from ff.tools.proc import base_env, run
from ff.tools.spec import Hints, ToolContext, ToolError, ToolSpec

DEFAULT_TIMEOUT = 300
MAX_TIMEOUT = 900
MAX_FAILURES = 50
MAX_TARGETS = 50
_KEYWORD = re.compile(r"^[\w\s().:\[\]\-]{1,200}$")
_PATTERN = re.compile(r"^[\w./*\-\[\]{}@+]{1,300}$")
_NODE_PART = re.compile(r"^[^\n\r\x00]{1,500}$")


def _short(text: str | None, limit: int) -> str:
    text = (text or "").strip()
    return text if len(text) <= limit else text[:limit - 3] + "..."


def parse_junit(path: Path, root: Path) -> dict[str, Any]:
    """Counts and failures from a pytest JUnit XML (xunit1) report."""
    tree = ET.parse(path)
    counts = {"total": 0, "passed": 0, "failed": 0, "errors": 0, "skipped": 0}
    failures: list[dict[str, Any]] = []
    duration = 0.0
    for case in tree.getroot().iter("testcase"):
        counts["total"] += 1
        duration += float(case.get("time") or 0)
        file = case.get("file") or ""
        classname, name = case.get("classname") or "", case.get("name") or ""
        module = file[:-3].replace("/", ".") if file.endswith(".py") else ""
        cls = classname[len(module) + 1:] if module and classname.startswith(module + ".") else ""
        node = "::".join(x for x in (file or classname, *cls.split("."), name) if x)
        outcome = "passed"
        for child in case:
            if child.tag in ("failure", "error"):
                outcome = "failed" if child.tag == "failure" else "errors"
                failures.append({"id": node, "kind": child.tag, "file": file or None,
                                 "line": int(case.get("line")) + 1 if (case.get("line") or "").isdigit() else None,
                                 "message": _short(child.get("message"), 500),
                                 "details": _short(child.text, 2000)})
            elif child.tag == "skipped":
                outcome = "skipped"
        counts[outcome] += 1
    return {"counts": counts, "failures": failures, "duration_s": round(duration, 3)}


def parse_vitest(path: Path, root: Path) -> dict[str, Any]:
    """Counts and failures from vitest's JSON reporter (Jest-compatible shape)."""
    data = json.loads(path.read_text(encoding="utf-8"))
    counts = {"total": int(data.get("numTotalTests", 0)), "passed": int(data.get("numPassedTests", 0)),
              "failed": int(data.get("numFailedTests", 0)), "errors": 0,
              "skipped": int(data.get("numPendingTests", 0)) + int(data.get("numTodoTests", 0))}
    failures = []
    duration = 0.0
    for suite in data.get("testResults", []):
        file = suite.get("name", "")
        try:
            file = Path(file).resolve().relative_to(root).as_posix()
        except (ValueError, OSError):
            pass
        if suite.get("status") == "failed" and not suite.get("assertionResults"):
            counts["errors"] += 1
            failures.append({"id": file, "kind": "error", "file": file, "line": None,
                             "message": _short(suite.get("message"), 500), "details": _short(suite.get("message"), 3000)})
        for test in suite.get("assertionResults", []):
            duration += float(test.get("duration") or 0) / 1000
            if test.get("status") == "failed":
                messages = "\n".join(test.get("failureMessages") or [])
                loc = test.get("location") or {}
                failures.append({"id": f"{file} > {test.get('fullName') or test.get('title')}", "kind": "failure",
                                 "file": file, "line": loc.get("line"),
                                 "message": _short(messages.splitlines()[0] if messages else "", 500),
                                 "details": _short(messages, 2000)})
    return {"counts": counts, "failures": failures, "duration_s": round(duration, 3)}


class TestTools:
    __test__ = False   # not a pytest test class, despite the name

    def __init__(self, root: str | Path, *, terminals: SessionManager, scratch: ScratchSpace | None = None,
                 config: AgentConfig | None = None, python: str | None = None):
        self.confined = Confined(root)
        self.root = self.confined.root
        self.sessions = NamedSessions(terminals, "tests")
        self.scratch = scratch if scratch is not None else (terminals.scratch or ScratchSpace())
        self.config = config if config is not None else terminals.config
        self._python = python
        self._seq = 0

    # -- runners -------------------------------------------------------------------------------------
    def python(self) -> str:
        configured = self._python or os.environ.get("FF_TEST_PYTHON", "").strip()
        if configured:
            return configured
        for folder in (".venv", "venv"):
            for sub in ("bin/python", "Scripts/python.exe"):
                candidate = self.root / folder / sub
                if candidate.is_file() and os.access(candidate, os.X_OK):
                    return str(candidate)
        found = shutil.which("python3") or shutil.which("python")
        if not found:
            raise ToolError("no Python interpreter found for pytest (set FF_TEST_PYTHON)")
        return found

    def vitest(self) -> Path:
        exe = self.root / "node_modules" / ".bin" / ("vitest.cmd" if os.name == "nt" else "vitest")
        if not exe.is_file():
            raise ToolError("vitest is not installed in this project (no node_modules/.bin/vitest); install the "
                            "project's packages first (npm install)")
        return exe

    def _has_module(self, python: str, module: str) -> bool:
        try:
            done = run([python, "-c", f"import {module}"], cwd=self.root, timeout=30, env=base_env())
        except ToolError:
            return False
        return done.ok

    def _pytest_targets(self, targets: list[str]) -> list[str]:
        out = []
        for raw in targets:
            if raw.startswith("-"):
                raise ToolError(f"{raw!r} is not a test target (options are not accepted)")
            path, _, rest = raw.partition("::")
            _, rel = self.confined.resolve(path, directory=True)
            if not (self.root / rel).exists():
                raise ToolError(f"no test file or folder {rel}")
            if rest and not all(_NODE_PART.match(p) for p in rest.split("::")):
                raise ToolError(f"{raw!r} is not a pytest node id")
            out.append(rel + (f"::{rest}" if rest else ""))
        return out

    def _vitest_targets(self, targets: list[str]) -> list[str]:
        out = []
        for raw in targets:
            if raw.startswith("-") or not _PATTERN.match(raw) or ".." in raw.split("/"):
                raise ToolError(f"{raw!r} is not a test file or pattern")
            if not any(c in raw for c in "*[]{}"):
                self.confined.resolve(raw, directory=True)
            out.append(raw)
        return out

    def _report_path(self, ctx: ToolContext, suffix: str) -> Path:
        self._seq += 1
        folder = self.scratch.dir(ctx.run_id) / "tests"
        folder.mkdir(exist_ok=True)
        return folder / f"{time.strftime('%H%M%S')}-{self._seq}{suffix}"

    # -- the run -------------------------------------------------------------------------------------
    def run(self, ctx: ToolContext, runner: str, targets: list[str] | None = None, *, keyword: str | None = None,
            max_failures: int | None = None, coverage: bool = False, timeout: int = DEFAULT_TIMEOUT) -> dict[str, Any]:
        if not 10 <= timeout <= MAX_TIMEOUT:
            raise ToolError(f"timeout must be 10-{MAX_TIMEOUT} seconds")
        if keyword is not None and (keyword.startswith("-") or not _KEYWORD.match(keyword)):
            raise ToolError("keyword may hold names, spaces, and/or/not, parentheses and brackets only")
        notes: list[str] = []
        cov_report: Path | None = None
        if runner == "pytest":
            if self.config.isolate_tests:
                raise ToolError("FF_AGENT_ISOLATE_TESTS=1: the founder asked that Python tests never run on this "
                                "computer, so targeted pytest runs are off; terminal.run sends the approved suite to "
                                "Docker")
            python = self.python()
            report = self._report_path(ctx, ".xml")
            argv = [python, "-m", "pytest", "-q", "--tb=short", "--color=no", "-p", "no:cacheprovider",
                    f"--junitxml={report}", "-o", "junit_family=xunit1"]
            if keyword:
                argv += ["-k", keyword]
            if max_failures:
                argv.append(f"--maxfail={max_failures}")
            if coverage:
                if self._has_module(python, "pytest_cov"):
                    cov_report = self._report_path(ctx, "-coverage.json")
                    argv += ["--cov=.", f"--cov-report=json:{cov_report}", "--cov-report="]
                else:
                    notes.append("coverage was skipped: pytest-cov is not installed in the project's Python")
            argv += ["--", *self._pytest_targets(targets or [])]
        elif runner == "vitest":
            exe = self.vitest()
            report = self._report_path(ctx, ".json")
            argv = [str(exe), "run", "--reporter=json", f"--outputFile={report}", "--color=false"]
            if keyword:
                argv += ["-t", keyword]
            if max_failures:
                argv.append(f"--bail={max_failures}")
            if coverage:
                modules = self.root / "node_modules" / "@vitest"
                if (modules / "coverage-v8").is_dir() or (modules / "coverage-istanbul").is_dir():
                    cov_dir = self._report_path(ctx, "-coverage")
                    cov_report = cov_dir / "coverage-summary.json"
                    argv += ["--coverage.enabled=true", "--coverage.reporter=json-summary",
                             f"--coverage.reportsDirectory={cov_dir}"]
                else:
                    notes.append("coverage was skipped: @vitest/coverage-v8 is not installed in the project")
            argv += self._vitest_targets(targets or [])
        else:
            raise ToolError("runner must be pytest or vitest")
        env = {"PYTHONDONTWRITEBYTECODE": "1", "CI": "1", "NO_COLOR": "1", "FORCE_COLOR": "0",
               # coverage's data file goes to the scratch folder, not into the workspace
               "COVERAGE_FILE": str(self._report_path(ctx, ".coverage-data"))}
        result = self.sessions.run(ctx, argv, cwd=self.root, timeout=timeout, env=env)
        out: dict[str, Any] = {"runner": runner, "command": result["command"], "session": result["session"],
                               "exit_code": result.get("exit_code"), "timed_out": result.get("timed_out", False),
                               "seconds": result.get("seconds")}
        parsed: dict[str, Any] | None = None
        if report.is_file() and report.stat().st_size:
            try:
                parsed = (parse_junit if runner == "pytest" else parse_vitest)(report, self.root)
            except (ET.ParseError, ValueError, OSError) as e:
                notes.append(f"the test report could not be read ({type(e).__name__})")
        if parsed is None:
            out.update(counts=None, failures=[], passed=False)
            notes.append("no test report was written: the run did not start or stopped early; see output_tail")
        else:
            failures = parsed["failures"]
            out.update(counts=parsed["counts"], failures=failures[:MAX_FAILURES],
                       failures_truncated=len(failures) > MAX_FAILURES, duration_s=parsed["duration_s"],
                       passed=result.get("exit_code") == 0 and parsed["counts"]["total"] > 0
                       and not failures and not out["timed_out"])
            if parsed["counts"]["total"] == 0:
                notes.append("no tests were collected for these targets")
        if cov_report is not None:
            out["coverage"] = self._coverage(cov_report, runner)
        if out["timed_out"]:
            notes.append(f"the run was stopped after {timeout} s")
        out["note"] = "; ".join(notes)
        failures = out.pop("failures")   # the long parts last, so a clipped result keeps the counts and notes
        out["failures"] = failures
        out["output_tail"] = "\n".join(result.get("output", "").rstrip().splitlines()[-60:])
        return out

    def _coverage(self, path: Path, runner: str) -> dict[str, Any]:
        if not path.is_file():
            return {"available": False, "reason": "the coverage report was not written"}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            return {"available": False, "reason": "the coverage report could not be read"}
        if runner == "pytest":
            totals = data.get("totals", {})
            files = [{"path": name, "percent": round(float(info["summary"].get("percent_covered", 0)), 1),
                      "missing_lines": int(info["summary"].get("missing_lines", 0))}
                     for name, info in (data.get("files") or {}).items()]
            percent = float(totals.get("percent_covered", 0))
        else:
            total = data.get("total", {}).get("lines", {})
            files = []
            for name, info in data.items():
                if name == "total":
                    continue
                try:
                    rel = Path(name).resolve().relative_to(self.root).as_posix()
                except (ValueError, OSError):
                    rel = name
                lines = info.get("lines", {})
                files.append({"path": rel, "percent": round(float(lines.get("pct", 0)), 1),
                              "missing_lines": int(lines.get("total", 0)) - int(lines.get("covered", 0))})
            percent = float(total.get("pct", 0))
        files.sort(key=lambda f: (f["percent"], f["path"]))
        return {"available": True, "percent": round(percent, 1), "least_covered": files[:15], "files": len(files)}

    def specs(self) -> list[ToolSpec]:
        def handler(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
            return self.run(ctx, args["runner"], args.get("targets"), keyword=args.get("keyword"),
                            max_failures=args.get("max_failures"), coverage=args.get("coverage", False),
                            timeout=args.get("timeout", DEFAULT_TIMEOUT))

        return [ToolSpec(
            "tests.run", "tests", "T1",
            "Run targeted tests and get counts and each failure's message. runner: pytest (targets are node ids "
            "like tests/test_api.py::test_login or folders) or vitest (test files or patterns). Run only the tests "
            "for what you changed; leave targets out to run the whole suite. keyword filters by name (pytest -k / "
            "vitest -t); max_failures stops early; coverage adds a coverage summary when the plugin is installed.",
            {"type": "object", "additionalProperties": False, "required": ["runner"], "properties": {
                "runner": {"type": "string", "enum": ["pytest", "vitest"]},
                "targets": {"type": "array", "maxItems": MAX_TARGETS,
                            "items": {"type": "string", "minLength": 1, "maxLength": 600}},
                "keyword": {"type": "string", "minLength": 1, "maxLength": 200},
                "max_failures": {"type": "integer", "minimum": 1, "maximum": 100},
                "coverage": {"type": "boolean"},
                "timeout": {"type": "integer", "minimum": 10, "maximum": MAX_TIMEOUT}}},
            handler, Hints(read_only=False, destructive=False, idempotent=True, open_world=False),
            resources=("tests:workspace",))]


def tools(root: str | Path, **kwargs: Any) -> list[ToolSpec]:
    return TestTools(root, **kwargs).specs()


__all__ = ["TestTools", "parse_junit", "parse_vitest", "tools"]
