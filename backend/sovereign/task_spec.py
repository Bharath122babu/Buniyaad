"""Validated execution contract shared between runner and UI.

The router supplies a coarse route, deterministic objective guards supply named
obligations, and only explicit user permissions authorize effects. This is not a
semantic parser or a guarantee that inferred target roles are correct.
"""
from dataclasses import asdict, dataclass


@dataclass(frozen=True)
class TaskSpec:
    environment: str
    objective: str
    requirement: str
    operations: tuple[str, ...]
    targets: tuple[str, ...]
    sources: tuple[str, ...]
    protected: tuple[str, ...]
    allow_edits: bool
    allow_host: bool
    allow_tests: bool
    isolated_tests: bool

    def wire(self):
        return asdict(self)


def task_spec(route, objective, flags, targets, sources, protected,
              allow_edits, allow_host, allow_tests, isolated_image, requires_edit):
    operations=[]
    if route.requirement!='answer' or sources or flags['artifact']:
        operations.append('inspect')
    if requires_edit: operations.append('edit')
    if route.requirement=='test': operations.append('test')
    if route.requirement=='evidence' or sources: operations.append('cite')
    if flags['artifact']: operations.append('export')
    if not operations: operations.append('answer')
    return TaskSpec(route.environment, objective, route.requirement, tuple(operations),
                    tuple(sorted(targets)), tuple(sorted(sources)), tuple(sorted(protected)),
                    allow_edits, allow_host, allow_tests, bool(isolated_image))
