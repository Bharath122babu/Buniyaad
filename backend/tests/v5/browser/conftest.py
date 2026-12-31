"""Shared fixtures for the browser device tests: the real indexer.js running in node + jsdom."""
from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Iterator

import pytest

from ff.devices.browser.actor import BrowserActor
from ff.devices.browser.node_backend import NodeBackend
from ff.devices.browser.policy import DomainPolicy, MappingSecretStore

from .helpers import FIXTURES


@pytest.fixture
def backend_factory(tmp_path: Path) -> Iterator[Callable[..., NodeBackend]]:
    made: list[NodeBackend] = []

    def make(**kw: Any) -> NodeBackend:
        kw.setdefault("fixture_dir", FIXTURES)
        kw.setdefault("downloads_dir", tmp_path / "downloads")
        b = NodeBackend(**kw)
        made.append(b)
        return b

    yield make
    for b in made:
        b.close()


@pytest.fixture
def make_actor(backend_factory: Callable[..., NodeBackend], tmp_path: Path) -> Iterator[Callable[..., BrowserActor]]:
    actors: list[BrowserActor] = []

    def make(backend: NodeBackend | None = None, **kw: Any) -> BrowserActor:
        kw.setdefault("domains", DomainPolicy(deny=("evil.example", "*.blocked.test"), resolver=None))
        kw.setdefault("require_fence", False)
        kw.setdefault("secrets", MappingSecretStore({"partner_key": "pk-live-7731", "username": "sunita.tiffins"}))
        kw.setdefault("upload_roots", (tmp_path / "uploads",))
        actor = BrowserActor(backend or backend_factory(), **kw).start()
        actors.append(actor)
        return actor

    yield make
    for a in actors:
        a.stop()

