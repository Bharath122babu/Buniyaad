"""Application execution service: one owner for persistence, runtime and UI events.

No Tk imports. Frontends consume committed events; no side effect starts if its
start event cannot be committed. Interrupted operations require reconciliation.
"""
from dataclasses import dataclass
import threading
from .runtime import AgentEngine, Outcome, RuntimeFault
from .harness import ResultStore


class DurableResults(ResultStore):
    """Run-scoped, bounded, durable observations. Never cross conversation scope."""

    def __init__(self, store, run_id):
        super().__init__()
        self.store = store
        self.run_id = run_id
        self.last_ref = None

    def preview(self, result):
        self.last_ref = self.store.save_result(self.run_id, result)
        preview = self.describe(result, self.last_ref)
        return preview

    def read(self, output_ref, offset=0, count=4000):
        from .runtime import ToolFault
        if not isinstance(offset, int) or not 1 <= count <= 4000:
            raise ToolFault('Invalid result range')
        try:
            raw = self.store.raw_result(self.run_id, output_ref)
        except ValueError as exc:
            raise ToolFault(str(exc)) from exc
        if not 0 <= offset <= len(raw):
            raise ToolFault('Invalid result range')
        end = min(len(raw), offset + count)
        return {'text': raw[offset:end], 'next_offset': end if end < len(raw) else None,
                'length': len(raw)}


@dataclass(frozen=True)
class RunOptions:
    selected: str = 'auto'
    previous: str | None = None
    allow_edits: bool = False
    allow_tests: bool = False
    allow_host: bool = False
    isolated_image: str | None = None
    disabled_tools: tuple[str, ...] = ()


class ExecutionService:
    def __init__(self, store, publish=lambda event: None):
        self.store = store
        self.publish = publish

    def execute(self, run_id, client, workspace, objective, options=None,
                history=(), cancel=None, resume=None):
        options = options or RunOptions()
        cancel = cancel or threading.Event()
        self.store.validate_execution(run_id, objective, workspace.root if workspace else None)
        results = DurableResults(self.store, run_id)

        def emit(event):
            # Persist first. UI notifications are never the source of truth.
            try:
                saved = self.store.event(run_id, event)
            except Exception as exc:
                raise RuntimeFault('Execution ledger unavailable; stopped before further actions') from exc
            self.publish(saved)

        def checkpoint(item):
            self.store.checkpoint(run_id, item)

        try:
            emit({'kind': 'run_started', 'status': 'running'})
            result = AgentEngine(client, workspace, emit=emit, max_steps=40,
                                 deadline=900, result_store=results).run(
                objective, options.selected, options.previous, history,
                options.allow_edits, options.allow_tests, cancel,
                options.allow_host, resume, checkpoint,
                isolated_image=options.isolated_image,
                disabled_tools=options.disabled_tools)
        except Exception as exc:
            result = Outcome('incomplete', options.previous or 'general',
                             'Execution stopped: ' + str(exc), 0)
        # An unsettled tool call must remain unknown, never reported successful.
        try:
            unknown=self.store.mark_unknown(run_id)
            for event in unknown: self.publish(event)
            if unknown and result.status in ('answered','completed'):
                result=Outcome('incomplete',result.environment,'Execution contains an unresolved tool call; inspect workspace.',result.steps,result.evidence)
            saved = self.store.finish(run_id, result)
        except Exception as exc:
            return result, 'Run finalization failed: ' + str(exc)
        self.publish(saved)
        return result, None
