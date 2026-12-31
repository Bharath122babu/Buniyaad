"""tests.run with real pytest through a real terminal session, and vitest through a scripted fake binary."""
from __future__ import annotations

import json
import os
import shutil
import stat
import sys
from pathlib import Path

import pytest

from ff.agentsys.config import AgentConfig
from ff.devices.terminal import SessionManager
from ff.tools.spec import ToolError
from ff.tools.testing import TestTools

pytestmark = pytest.mark.skipif(os.name == "nt" or shutil.which("bash") is None,
                                reason="terminal sessions need POSIX and bash")

TESTS = '''import pytest


def test_ok():
    assert 1 + 1 == 2


def test_broken():
    assert {"a": 1} == {"a": 2}, "totals differ"


@pytest.mark.skip(reason="later")
def test_later():
    pass


class TestCart:
    @pytest.mark.parametrize("n", [1, 2])
    def test_count(self, n):
        assert n == 1
'''


@pytest.fixture
def manager(ws, scratch):
    m = SessionManager(ws, scratch=scratch)
    yield m
    m.close_all()


@pytest.fixture
def project(ws):
    (ws / "tests").mkdir()
    (ws / "tests" / "test_cart.py").write_text(TESTS)
    (ws / "tests" / "test_other.py").write_text("def test_fine():\n    assert True\n")
    return ws


@pytest.fixture
def tests(project, manager, scratch):
    return TestTools(project, terminals=manager, scratch=scratch, python=sys.executable)


def test_targeted_pytest_run(tests, ctx, manager):
    out = tests.run(ctx, "pytest", ["tests/test_cart.py"])
    assert out["counts"] == {"total": 5, "passed": 2, "failed": 2, "errors": 0, "skipped": 1}
    assert not out["passed"] and out["exit_code"] == 1
    ids = [f["id"] for f in out["failures"]]
    assert ids == ["tests/test_cart.py::test_broken", "tests/test_cart.py::TestCart::test_count[2]"]
    broken = out["failures"][0]
    assert broken["line"] == 8 and "totals differ" in broken["message"] and broken["kind"] == "failure"
    assert "--junitxml=" in out["command"] and out["session"] in {s["session"] for s in manager.sessions()}
    assert (tests.root / ".pytest_cache").exists() is False


def test_node_ids_keyword_and_maxfail(tests, ctx):
    one = tests.run(ctx, "pytest", ["tests/test_cart.py::test_ok", "tests/test_other.py"])
    assert one["passed"] and one["counts"]["total"] == 2 and one["failures"] == []
    kw = tests.run(ctx, "pytest", ["tests"], keyword="count and not broken")
    assert kw["counts"]["total"] == 2 and kw["counts"]["failed"] == 1
    stop = tests.run(ctx, "pytest", ["tests/test_cart.py"], max_failures=1)
    assert stop["counts"]["failed"] == 1


def test_session_is_reused_per_run(tests, ctx, manager):
    first = tests.run(ctx, "pytest", ["tests/test_other.py"])
    second = tests.run(ctx, "pytest", ["tests/test_other.py"])
    assert first["session"] == second["session"] and len(manager.sessions()) == 1


def test_coverage_without_plugin_is_noted(tests, ctx, monkeypatch):
    monkeypatch.setattr(TestTools, "_has_module", lambda self, py, mod: False)
    out = tests.run(ctx, "pytest", ["tests/test_other.py"], coverage=True)
    assert out["passed"] and "pytest-cov is not installed" in out["note"] and "coverage" not in out


def test_targets_are_checked(tests, ctx):
    for bad in (["--rootdir=/"], ["../outside.py"], ["tests/missing.py"]):
        with pytest.raises(ToolError):
            tests.run(ctx, "pytest", bad)
    with pytest.raises(ToolError, match="keyword"):
        tests.run(ctx, "pytest", ["tests"], keyword="x; rm -rf /")
    with pytest.raises(ToolError, match="runner must be"):
        tests.run(ctx, "jest", [])
    with pytest.raises(ToolError, match="timeout"):
        tests.run(ctx, "pytest", [], timeout=5)


def test_collection_error_and_no_tests(tests, project, ctx):
    (project / "tests" / "test_syntax.py").write_text("def broken(:\n")
    out = tests.run(ctx, "pytest", ["tests/test_syntax.py"])
    assert not out["passed"] and out["counts"]["errors"] == 1 and "SyntaxError" in out["failures"][0]["details"]
    (project / "empty").mkdir()
    (project / "empty" / "test_none.py").write_text("x = 1\n")
    none = tests.run(ctx, "pytest", ["empty"])
    assert none["counts"]["total"] == 0 and "no tests were collected" in none["note"] and not none["passed"]


def test_isolated_tests_refuse_host_pytest(project, manager, scratch, ctx):
    t = TestTools(project, terminals=manager, scratch=scratch, config=AgentConfig(isolate_tests=True))
    with pytest.raises(ToolError, match="FF_AGENT_ISOLATE_TESTS=1"):
        t.run(ctx, "pytest", ["tests"])


VITEST_REPORT = {
    "numTotalTests": 3, "numPassedTests": 1, "numFailedTests": 1, "numPendingTests": 1, "numTodoTests": 0,
    "success": False,
    "testResults": [{"name": "WS/src/cart.test.ts", "status": "failed", "assertionResults": [
        {"fullName": "cart adds items", "title": "adds items", "status": "passed", "duration": 3},
        {"fullName": "cart totals", "title": "totals", "status": "failed", "duration": 5,
         "failureMessages": ["AssertionError: expected 3 to be 4\n    at src/cart.test.ts:9:5"],
         "location": {"line": 9, "column": 5}},
        {"fullName": "cart later", "title": "later", "status": "pending"}]}],
}


def _fake_vitest(project: Path, report: dict) -> Path:
    bindir = project / "node_modules" / ".bin"
    bindir.mkdir(parents=True)
    script = bindir / "vitest"
    body = json.dumps(report).replace("WS", str(project))
    script.write_text(f"#!{sys.executable}\nimport json, sys\nargs = sys.argv[1:]\n"
                      f"open({str(project.parent / 'vitest-args.json')!r}, 'w').write(json.dumps(args))\n"
                      "out = next(a.split('=', 1)[1] for a in args if a.startswith('--outputFile='))\n"
                      f"open(out, 'w').write({body!r})\nsys.exit(1)\n")
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    return project.parent / "vitest-args.json"


def test_vitest_run_parses_json(tests, project, ctx):
    (project / "src").mkdir()
    (project / "src" / "cart.test.ts").write_text("// test\n")
    args_file = _fake_vitest(project, VITEST_REPORT)
    out = tests.run(ctx, "vitest", ["src/cart.test.ts"], keyword="cart", max_failures=2)
    assert out["counts"] == {"total": 3, "passed": 1, "failed": 1, "errors": 0, "skipped": 1}
    assert out["failures"] == [{"id": "src/cart.test.ts > cart totals", "kind": "failure", "file": "src/cart.test.ts",
                                "line": 9, "message": "AssertionError: expected 3 to be 4",
                                "details": "AssertionError: expected 3 to be 4\n    at src/cart.test.ts:9:5"}]
    args = json.loads(args_file.read_text())
    assert args[:2] == ["run", "--reporter=json"] and "-t" in args and "--bail=2" in args
    assert args[-1] == "src/cart.test.ts"


def test_vitest_missing(tests, ctx):
    with pytest.raises(ToolError, match="vitest is not installed"):
        tests.run(ctx, "vitest", [])


def test_spec(tests):
    spec = tests.specs()[0]
    assert spec.name == "tests.run" and spec.tier == "T1" and spec.resource_ids({}) == ("tests:workspace",)


def test_coverage_summaries(tests, project, tmp_path):
    py = tmp_path / "cov.json"
    py.write_text(json.dumps({"totals": {"percent_covered": 81.25}, "files": {
        "app/a.py": {"summary": {"percent_covered": 50.0, "missing_lines": 10}},
        "app/b.py": {"summary": {"percent_covered": 100.0, "missing_lines": 0}}}}))
    out = tests._coverage(py, "pytest")
    assert out["percent"] == 81.2 and out["least_covered"][0] == {"path": "app/a.py", "percent": 50.0,
                                                                   "missing_lines": 10}
    js = tmp_path / "coverage-summary.json"
    js.write_text(json.dumps({"total": {"lines": {"pct": 64.5}},
                              str(project / "src" / "a.ts"): {"lines": {"pct": 40, "total": 10, "covered": 4}}}))
    out = tests._coverage(js, "vitest")
    assert out["percent"] == 64.5 and out["least_covered"] == [{"path": "src/a.ts", "percent": 40.0,
                                                                "missing_lines": 6}]
    assert tests._coverage(tmp_path / "none.json", "pytest")["available"] is False
