"""The git tools against real temporary repositories (and a bare repository as the remote)."""
from __future__ import annotations

import json
import shutil
import stat
import sys
from pathlib import Path

import pytest

from ff.tools.fs import FileTools
from ff.tools.git import GitTools, redact_url
from ff.tools.spec import NeedsApproval, ToolError

from .conftest import approved, git


@pytest.fixture
def tools(repo, scratch):
    g = GitTools(repo, scratch=scratch, author=("Agent Smith", "agent@example.invalid"))
    by_name = {s.name: s for s in g.specs()}

    def call(_tool, _ctx, **args):
        return by_name[_tool].handler(_ctx, args)

    call.git = g
    call.specs = by_name
    return call


def test_catalogue_tiers(tools):
    tiers = {n: s.tier for n, s in tools.specs.items()}
    assert {n for n, t in tiers.items() if t == "T0"} == {"git.status", "git.diff", "git.log", "git.blame", "git.show"}
    assert {n for n, t in tiers.items() if t == "T2"} == {"git.push", "git.open_pr"}
    assert all(s.group == "git" for s in tools.specs.values())
    assert tools.specs["git.commit"].resource_ids({}) == ("git:workspace",)


def test_status_lists_changes_and_hides_secrets(repo, tools, ctx):
    (repo / "app.py").write_text("def hello():\n    return 'hello'\n")
    (repo / "new.py").write_text("x = 1\n")
    (repo / ".env").write_text("TOKEN=abc\n")
    git(repo, "add", "new.py")
    out = tools("git.status", ctx)
    assert out["branch"] == "main" and not out["detached"] and out["has_commits"]
    by_path = {f["path"]: f for f in out["files"]}
    assert by_path["app.py"]["worktree"] == "modified" and by_path["app.py"]["index"] == "unmodified"
    assert by_path["new.py"]["index"] == "added"
    assert ".env" not in by_path and out["hidden"] == 1
    assert out["counts"] == {"staged": 1, "unstaged": 1}
    assert not out["clean"]


def test_status_clean_repo(tools, ctx):
    out = tools("git.status", ctx)
    assert out["clean"] and out["files"] == [] and out["hidden"] == 0


def test_not_a_repository(ws, scratch, ctx):
    with pytest.raises(ToolError, match="not a git repository"):
        GitTools(ws, scratch=scratch).status(ctx)


def test_workspace_inside_a_larger_repo_is_refused(repo, scratch, ctx):
    sub = repo / "pkg"
    sub.mkdir()
    with pytest.raises(ToolError, match="inside a larger git repository"):
        GitTools(sub, scratch=scratch).status(ctx)


def test_diff_modes_and_path_filter(repo, tools, ctx):
    (repo / "app.py").write_text("def hello():\n    return 'hello'\n")
    (repo / "README.md").write_text("# Demo\n\nMore.\n")
    work = tools("git.diff", ctx)
    assert {f["path"] for f in work["files"]} == {"app.py", "README.md"}
    assert "-    return 'hi'" in work["diff"] and "+    return 'hello'" in work["diff"]
    only = tools("git.diff", ctx, paths=["README.md"])
    assert [f["path"] for f in only["files"]] == ["README.md"] and "app.py" not in only["diff"]
    git(repo, "add", "app.py")
    staged = tools("git.diff", ctx, mode="staged")
    assert [f["path"] for f in staged["files"]] == ["app.py"]
    head = tools("git.diff", ctx, mode="head", stat_only=True)
    assert head["diff"] == "" and head["additions"] == 3 and head["deletions"] == 1


def test_diff_between_refs_and_size_cap(repo, tools, ctx, scratch):
    (repo / "big.txt").write_text("".join(f"line {i}\n" for i in range(5000)))
    git(repo, "add", "big.txt")
    git(repo, "commit", "-q", "-m", "big")
    out = tools("git.diff", ctx, mode="refs", base="HEAD~1", head="HEAD", max_bytes=4096)
    assert out["files"] == [{"path": "big.txt", "additions": 5000, "deletions": 0, "binary": False}]
    assert out["truncated"] and len(out["diff"].encode()) < 4096 + 600
    spilled = Path(out["spilled_to"])
    assert spilled.is_file() and spilled.is_relative_to(scratch.base) and "line 4999" in spilled.read_text()


def test_diff_refuses_option_like_refs_and_unknown_refs(tools, ctx):
    with pytest.raises(ToolError, match="is not a ref"):
        tools("git.diff", ctx, mode="refs", base="--output=/tmp/x")
    with pytest.raises(ToolError, match="no commit named"):
        tools("git.diff", ctx, mode="refs", base="does-not-exist")
    with pytest.raises(ToolError, match="needs base"):
        tools("git.diff", ctx, mode="refs")


def test_diff_hides_excluded_files(repo, tools, ctx):
    (repo / "secrets.json").write_text("{}\n")
    git(repo, "add", "-f", "secrets.json")
    out = tools("git.diff", ctx, mode="staged")
    assert out["files"] == [] and out["hidden"] == 1 and "secrets" not in json.dumps(out["files"])


def test_paths_outside_workspace_are_refused(tools, ctx):
    with pytest.raises(ToolError, match="inside the workspace"):
        tools("git.diff", ctx, paths=["../outside.txt"])
    with pytest.raises(ToolError):
        tools("git.blame", ctx, path="/etc/passwd")


def test_log_and_blame_and_show(repo, tools, ctx):
    (repo / "app.py").write_text("def hello():\n    return 'hello'\n")
    git(repo, "commit", "-q", "-am", "change greeting\n\nLonger body.")
    log = tools("git.log", ctx, n=5)
    assert [c["subject"] for c in log["commits"]] == ["change greeting", "first commit"]
    assert log["commits"][0]["body"] == "Longer body." and log["commits"][0]["author"] == "Test"
    assert len(log["commits"][0]["parents"]) == 1
    assert tools("git.log", ctx, n=1, path="README.md")["commits"][0]["subject"] == "first commit"
    blame = tools("git.blame", ctx, path="app.py", start=1, end=2)
    assert [(b["line"], b["summary"]) for b in blame["lines"]] == [(1, "first commit"), (2, "change greeting")]
    assert blame["lines"][1]["text"] == "    return 'hello'" and blame["lines"][0]["date"].startswith("20")
    old = tools("git.show", ctx, ref="HEAD~1", path="app.py")
    assert old["content"] == "def hello():\n    return 'hi'\n" and not old["binary"]
    commit = tools("git.show", ctx, ref="HEAD")
    assert commit["subject"] == "change greeting" and commit["files"][0]["path"] == "app.py"
    assert "+    return 'hello'" in commit["diff"]
    with pytest.raises(ToolError, match="does not exist"):
        tools("git.show", ctx, ref="HEAD", path="missing.py")


def test_blame_range_limit(tools, ctx):
    with pytest.raises(ToolError, match="at most 500"):
        tools("git.blame", ctx, path="app.py", start=1, end=900)


def test_add_commit_and_empty_commit_refused(repo, tools, ctx):
    with pytest.raises(ToolError, match="nothing is staged"):
        tools("git.commit", ctx, message="nothing")
    (repo / "src").mkdir()
    (repo / "src" / "lib.py").write_text("y = 2\n")
    (repo / "src" / ".env").write_text("KEY=1\n")
    (repo / "src" / "id_rsa").write_text("private\n")
    out = tools("git.add", ctx, paths=["src"])
    assert out["staged"] == ["src/lib.py"]
    assert set(out["refused"]) == {"src/.env", "src/id_rsa"}
    done = tools("git.commit", ctx, message="add lib\n\nWith body")
    assert done["subject"] == "add lib" and done["author"] == "Agent Smith <agent@example.invalid>"
    assert [f["path"] for f in done["files"]] == ["src/lib.py"]
    shown = git(repo, "log", "-1", "--format=%an|%ae|%cn|%s")
    assert shown.strip() == "Agent Smith|agent@example.invalid|Agent Smith|add lib"
    tracked = git(repo, "ls-files").split()
    assert "src/.env" not in tracked and "src/id_rsa" not in tracked


def test_add_all_and_deleted_files(repo, tools, ctx):
    (repo / "README.md").unlink()
    (repo / "extra.txt").write_text("e\n")
    (repo / "node_modules").mkdir()
    (repo / "node_modules" / "x.js").write_text("1\n")
    out = tools("git.add", ctx, all=True)
    assert out["staged"] == ["README.md", "extra.txt"] and out["refused"] == ["node_modules/x.js"]
    status = {f["path"]: f["index"] for f in tools("git.status", ctx)["files"] if f["kind"] != "untracked"}
    assert status == {"README.md": "deleted", "extra.txt": "added"}
    with pytest.raises(ToolError, match="name the paths"):
        tools("git.add", ctx)


def test_commit_never_runs_hooks(repo, tools, ctx):
    hook = repo / ".git" / "hooks" / "pre-commit"
    marker = repo.parent / "hook-ran"
    hook.write_text(f"#!/bin/sh\ntouch {marker}\nexit 1\n")
    hook.chmod(hook.stat().st_mode | stat.S_IXUSR)
    (repo / "a.txt").write_text("a\n")
    tools("git.add", ctx, paths=["a.txt"])
    tools("git.commit", ctx, message="with hook present")
    assert not marker.exists()


def test_initial_commit_in_empty_repo(ws, scratch, ctx):
    git(ws, "init", "-q", "-b", "main")
    g = GitTools(ws, scratch=scratch)
    assert g.log(ctx)["commits"] == []
    assert g.status(ctx)["has_commits"] is False
    (ws / "one.txt").write_text("1\n")
    g.add(ctx, ["one.txt"])
    done = g.commit(ctx, "initial")
    assert done["author"] == "Founders Factory Agent <agent@founders-factory.invalid>"
    assert g.log(ctx)["commits"][0]["subject"] == "initial"


def test_author_from_env(repo, scratch, ctx):
    g = GitTools(repo, scratch=scratch, env={"FF_GIT_AUTHOR_NAME": "Env Bot", "FF_GIT_AUTHOR_EMAIL": "bot@x.invalid",
                                             "FF_GIT_REMOTE": "upstream"})
    assert g.author == ("Env Bot", "bot@x.invalid") and g.remote == "upstream"


def test_branch_list_create_switch(repo, tools, ctx):
    out = tools("git.branch", ctx, action="create", name="feature/login")
    assert out["current"] == "feature/login"
    names = {b["name"]: b["current"] for b in tools("git.branch", ctx, action="list")["branches"]}
    assert names == {"main": False, "feature/login": True}
    tools("git.branch", ctx, action="create", name="side", switch=False)
    assert tools.git.current_branch(ctx) == "feature/login"
    assert tools("git.branch", ctx, action="switch", name="main")["current"] == "main"
    with pytest.raises(ToolError, match="already exists"):
        tools("git.branch", ctx, action="create", name="side")
    with pytest.raises(ToolError, match="not a valid branch name"):
        tools("git.branch", ctx, action="create", name="bad..name")
    with pytest.raises(ToolError, match="no local branch"):
        tools("git.branch", ctx, action="switch", name="nope")


def test_switch_refused_when_changes_would_be_lost(repo, tools, ctx):
    tools("git.branch", ctx, action="create", name="other")
    (repo / "app.py").write_text("def hello():\n    return 'other'\n")
    git(repo, "commit", "-q", "-am", "other change")
    tools("git.branch", ctx, action="switch", name="main")
    (repo / "app.py").write_text("def hello():\n    return 'local'\n")
    with pytest.raises(ToolError, match="refused to switch"):
        tools("git.branch", ctx, action="switch", name="other")
    assert "local" in (repo / "app.py").read_text()


def test_stash_push_list_pop(repo, tools, ctx):
    assert tools("git.stash", ctx, action="push")["stashed"] is False
    (repo / "app.py").write_text("changed\n")
    (repo / "fresh.txt").write_text("new\n")
    out = tools("git.stash", ctx, action="push", message="wip", include_untracked=True)
    assert out["stashed"] and "wip" in out["stashes"][0]["message"]
    assert not (repo / "fresh.txt").exists() and (repo / "app.py").read_text().startswith("def hello")
    assert len(tools("git.stash", ctx, action="list")["stashes"]) == 1
    popped = tools("git.stash", ctx, action="pop")
    assert popped["dropped"] and (repo / "fresh.txt").read_text() == "new\n"
    with pytest.raises(ToolError, match="there is no stash"):
        tools("git.stash", ctx, action="pop", index=3)


def test_revert_creates_a_new_commit(repo, tools, ctx):
    (repo / "app.py").write_text("broken\n")
    git(repo, "commit", "-q", "-am", "break it")
    bad = git(repo, "rev-parse", "HEAD").strip()
    out = tools("git.revert", ctx, commit=bad)
    assert out["reverted"] == bad and out["commit"] != bad
    assert (repo / "app.py").read_text() == "def hello():\n    return 'hi'\n"
    assert git(repo, "log", "-1", "--format=%s").startswith('Revert "break it"')


def test_revert_refuses_dirty_tree_and_aborts_conflicts(repo, tools, ctx):
    (repo / "app.py").write_text("v2\n")
    git(repo, "commit", "-q", "-am", "v2")
    target = git(repo, "rev-parse", "HEAD").strip()
    (repo / "app.py").write_text("v3\n")
    git(repo, "commit", "-q", "-am", "v3")
    (repo / "app.py").write_text("dirty\n")
    with pytest.raises(ToolError, match="uncommitted changes"):
        tools("git.revert", ctx, commit=target)
    git(repo, "checkout", "--", "app.py")
    with pytest.raises(ToolError, match="did not apply cleanly"):
        tools("git.revert", ctx, commit=target)
    assert tools("git.status", ctx)["clean"] and (repo / "app.py").read_text() == "v3\n"


def test_restore_keeps_a_backup_and_snapshot(repo, scratch, ctx):
    files = FileTools(repo, diagnose=None, scratch=scratch)
    g = GitTools(repo, state=files.state)
    (repo / "app.py").write_text("my unsaved work\n")
    out = g.restore(ctx, ["app.py"])
    assert out["restored"] == ["app.py"]
    assert (repo / "app.py").read_text() == "def hello():\n    return 'hi'\n"
    assert Path(out["backups"]["app.py"]).read_text() == "my unsaved work\n"
    assert files.state.before(ctx.run_id, "app.py").data == b"my unsaved work\n"


def test_restore_staged_and_from_source(repo, tools, ctx):
    (repo / "app.py").write_text("staged change\n")
    git(repo, "add", "app.py")
    out = tools("git.restore", ctx, paths=["app.py"], staged=True, worktree=False)
    assert out["restored"] == ["app.py"] and out["backups"] == {}
    assert (repo / "app.py").read_text() == "staged change\n"
    assert tools("git.status", ctx)["counts"] == {"unstaged": 1}
    git(repo, "commit", "-q", "-am", "second")
    tools("git.restore", ctx, paths=["app.py"], source="HEAD~1")
    assert (repo / "app.py").read_text() == "def hello():\n    return 'hi'\n"
    assert tools("git.restore", ctx, paths=["README.md"])["restored"] == []


def test_push_needs_approval_then_pushes(repo, tools, ctx, tmp_path):
    remote = tmp_path / "remote.git"
    git(tmp_path, "init", "-q", "--bare", str(remote))
    git(repo, "remote", "add", "origin", str(remote))
    with pytest.raises(NeedsApproval) as asked:
        tools("git.push", ctx)
    assert asked.value.kind == "git_push" and "Commits to send: 1" in asked.value.detail
    assert "never forces" in asked.value.detail
    out = tools("git.push", approved(ctx))
    assert out["pushed"] and out["branch"] == "main"
    assert git(remote, "log", "-1", "--format=%s", "main").strip() == "first commit"
    again = tools("git.push", ctx)    # nothing new: no approval needed, nothing sent
    assert again["pushed"] is False


def test_push_without_remote(tools, ctx):
    with pytest.raises(ToolError, match="no git remote named 'origin'"):
        tools("git.push", approved(ctx))


def test_redact_url():
    assert redact_url("https://user:ghp_secret@github.com/a/b.git") == "https://***@github.com/a/b.git"
    assert redact_url("git@github.com:a/b.git") == "git@github.com:a/b.git"
    assert redact_url("https://github.com/a/b.git") == "https://github.com/a/b.git"


def _fake_gh(folder: Path) -> tuple[Path, Path]:
    folder.mkdir()
    log = folder / "gh-calls.jsonl"
    script = folder / "gh"
    script.write_text(f"#!{sys.executable}\nimport json, sys\nbody = sys.stdin.read()\n"
                      f"open({str(log)!r}, 'a').write(json.dumps({{'argv': sys.argv[1:], 'body': body}}) + '\\n')\n"
                      "print('https://github.com/acme/demo/pull/7')\n")
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    return script, log


def test_open_pr_through_gh(repo, scratch, ctx, tmp_path):
    remote = tmp_path / "remote.git"
    git(tmp_path, "init", "-q", "--bare", str(remote))
    git(repo, "remote", "add", "origin", str(remote))
    gh, log = _fake_gh(tmp_path / "bin")
    g = GitTools(repo, scratch=scratch, gh=str(gh))
    g.branch(ctx, "create", "feature")
    (repo / "f.txt").write_text("f\n")
    g.add(ctx, ["f.txt"])
    g.commit(ctx, "feature work")
    with pytest.raises(ToolError, match="push feature first"):
        g.open_pr(approved(ctx), "Add feature", "Body")
    g.push(approved(ctx))
    with pytest.raises(NeedsApproval) as asked:
        g.open_pr(ctx, "Add feature", "Adds f.txt", base="main")
    assert asked.value.kind == "pull_request" and "Into: main" in asked.value.detail
    out = g.open_pr(approved(ctx), "Add feature", "Adds f.txt", base="main", draft=True)
    assert out["url"] == "https://github.com/acme/demo/pull/7"
    call = json.loads(log.read_text().splitlines()[0])
    assert call["argv"] == ["pr", "create", "--title", "Add feature", "--body-file", "-", "--head", "feature",
                            "--base", "main", "--draft"]
    assert call["body"] == "Adds f.txt"


def test_open_pr_without_gh(repo, scratch, ctx, monkeypatch):
    real_git = shutil.which("git")
    monkeypatch.setattr("shutil.which", lambda name, *a, **k: None)
    g = GitTools(repo, scratch=scratch, git=real_git)
    with pytest.raises(ToolError, match="gh` CLI is not installed"):
        g.open_pr(approved(ctx), "title", "body")


def test_git_missing(repo, scratch, ctx, monkeypatch):
    monkeypatch.setattr("shutil.which", lambda name, *a, **k: None)
    g = GitTools(repo, scratch=scratch)
    assert g.available() == (False, "git is not installed")
    with pytest.raises(ToolError, match="git is not installed"):
        g.status(ctx)


def test_restore_skips_untracked_and_restores_a_removed_index_entry(repo, tools, ctx):
    (repo / "scratch.txt").write_text("new\n")
    assert tools("git.restore", ctx, paths=["scratch.txt"], staged=True)["restored"] == []
    assert (repo / "scratch.txt").exists()
    git(repo, "rm", "-q", "--cached", "README.md")
    out = tools("git.restore", ctx, paths=["README.md"], staged=True, worktree=False)
    assert out["restored"] == ["README.md"] and "README.md" in git(repo, "ls-files")
