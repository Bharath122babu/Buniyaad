"""The runtime: a company of agents on the kernel, with real devices (docs/V5_PLAN.md, docs/V1_01_PLAN.md).

    rt = Runtime(orchestrator)                    # built by ff.api.create_app; devices from the environment
    rt.start_run(founder_id, "/code fix the bug in calc.py", None, None)

Modules: agents (the roster and its loader), prompts, registry, loop, models, router, comms (comms.yaml and the
mailbox), goals, office (copies, queue, spawning), controls (the founder's controls and commands), recovery,
office_store and backup (v1.01 tables, migrations, backups), scripted, devices, store, runtime, api, mcp_tools.
"""
from .runtime import Runtime

__all__ = ["Runtime"]
