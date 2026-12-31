# SOVEREIGN runtime (vendored)

This package is Bharath's SOVEREIGN-Integrated runtime, brought into Founders Factory as the base of
the v4 agent system. The Tk desktop (`desktop.py`) and its preview (`preview.py`) are left out; the
rest is copied unchanged. Founders Factory's own agent code lives in `ff/agentsys/` and uses this
package for schema validation (`harness.validate`), safe workspace paths and revision-checked edits
(`workspace.Workspace`), process control (`host.run_process`) and Docker-isolated tests
(`isolation`).

SOVEREIGN adapts code from OpenCode, OpenHands and Persistent Agent, all MIT licensed. Their licence
texts are in `licenses/`.
