# OpenCode source study and adaptations

Source: user-supplied `opencode-dev.zip`; repository root `opencode-dev/`. The attached repository is OpenCode, not OpenGOAL. Its root license is MIT, copyright (c) 2025 opencode. License included in `OPEN_CODE_LICENSE.txt`. The SOVEREIGN implementation is an independent Python adaptation of the design patterns below; no TypeScript modules or dependencies from the archive are imported.

| Source inspected (under packages/core/src/) | Observed mechanism | SOVEREIGN implementation |
|---|---|---|
| `instance.ts`, `filesystem.ts`, `database/path.ts` | Directory-bound instances, canonical paths, path normalization and filesystem checks | `Workspace.path`, `canonical`, per-run workspace binding and normalized log directory keys |
| `tool/read-filesystem.ts`, `tool/plugin/read.ts` | Bounded text pages with continuation offsets | `Workspace.read`, `next_start`, PDF page continuation |
| `tool/plugin/glob.ts`, `tool/plugin/grep.ts` | Scoped searches, limit/truncation, timeouts, relative result paths | `Workspace.glob/search`, folder and pattern filters, next offset, cancellation and bounds. Pure Python glob matching and literal grep, not ripgrep or full gitignore semantics |
| `tool/plugin/edit.ts`, `tool/plugin/patch.ts` | Targeted matching and patching; original line-ending preservation | `Workspace.edit`, single exact match against normalized LF view, revision guards, diff, untouched byte preservation. Replacement region uses a dominant line ending; not OpenCode's full mixed-line-ending alignment or fuzzy matching |
| `tool/runtime.ts` | Schema conversion, argument validation and output checks | One Tool definition, argument validation, JSON result validation, shared execution for native and constrained calls |
| `session/runner/step.ts`, `session/runner/retry.ts`, `session/runner/max-steps.ts` | Typed tool events, retry decisions, termination controls | Bounded transport retry for selected HTTP errors, typed action/observation flow, existing completion gates and step budget |
| `session/run-coordinator.ts` | Per-session ownership and interruption | Existing single desktop run at a time, cooperative stop; per-workspace run metadata journal. No distributed coordination or full restart/replay |

## Scope intentionally excluded

Provider catalogs, plugins, MCP, sandbox redesign, multiple agents, model orchestration, compaction, external permission requests, full LSP, arbitrary shell, durable session replay, worktree orchestration, and extra environments. Only General, Coding and Research remain. Existing editor detection and Windows shortcut are retained, not redesigned. OpenCode's entire source tree was not reviewed; this is a targeted runtime review, not a feature parity port.

## v3 follow-up

The excluded items above describe **v2**, not v3. v3 adds trusted shell execution, read-oriented Git tools, native Git ignore-aware discovery, an optional stdio LSP client, root repository guidance, bounded in-loop transcript retention, streamed model response handling, automatic initial tool-protocol selection, revision-guarded rollback-capable batch edits and checkpoint-assisted resume. These are independent Python implementations of the requested mechanisms, not a direct port of OpenCode's remaining modules. The v2 MIT attribution is retained. See the v3 README for exact limits: no persistent LSP indexing, nested instructions, crash-atomic batch writes, full session replay, model-specific tuning or plugin/sandbox infrastructure.
