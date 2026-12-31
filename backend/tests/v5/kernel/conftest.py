"""Fixtures for the kernel tests: a file SQLite kernel (real WAL concurrency) with a clock that runs in
real time but can be pushed forward, so TTL and visibility tests need no sleeping."""
from __future__ import annotations

import pytest

from ff.kernel import Kernel

from .helpers import FAST, SteppableClock


@pytest.fixture
def clock() -> SteppableClock:
    return SteppableClock()


@pytest.fixture
def db_url(tmp_path) -> str:
    return f"sqlite:///{tmp_path / 'kernel.db'}"


@pytest.fixture
def kernel(db_url, clock):
    k = Kernel.open(db_url, laws=FAST, clock=clock)
    yield k
    k.close()


@pytest.fixture
def run(kernel) -> str:
    return kernel.open_run("run_test")
