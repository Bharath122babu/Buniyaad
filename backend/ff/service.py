"""Wiring: one object that owns the store, graph, AI, speech, facts and blobs."""
from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any

from sqlalchemy.orm import sessionmaker

from . import db
from .ai import AI
from .blobs import BlobStore
from .compiler import BuildContext, Graph
from .compiler.engine import Emit
from .facts import FactStore, SchemeBook, load_facts, load_schemes
from .nodes import default_graph
from .providers import LLMClient, SpeechClient, load_llm, load_speech
from .store import Store


@dataclass
class Services:
    sessions: sessionmaker
    store: Store
    graph: Graph
    ai: AI
    llm: LLMClient
    speech: SpeechClient
    facts: FactStore
    schemes: SchemeBook
    blobs: BlobStore
    env: str = "development"

    def context(self, emit: Emit | None = None) -> BuildContext:
        return BuildContext(
            versions={"facts_version": self.facts.version, "schemes_version": self.schemes.version},
            emit=emit, ai=self.ai, speech=self.speech, facts=self.facts, schemes=self.schemes, blobs=self.blobs,
        )

    @property
    def is_production(self) -> bool:
        return self.env == "production"


def make_services(database_url: str | None = None, llm: LLMClient | None = None,
                  speech: SpeechClient | None = None, graph: Graph | None = None,
                  ai_kwargs: dict[str, Any] | None = None) -> Services:
    url = database_url or os.environ.get("FF_DATABASE_URL", "sqlite:///./founders_factory.db")
    engine = db.make_engine(url)
    db.create_all(engine)
    sessions = db.make_sessionmaker(engine)
    llm = llm or load_llm()
    return Services(
        sessions=sessions, store=Store(sessions), graph=graph or default_graph(),
        ai=AI(llm, **(ai_kwargs or {})), llm=llm, speech=speech or load_speech(),
        facts=load_facts(), schemes=load_schemes(), blobs=BlobStore(sessions),
        env=os.environ.get("FF_ENV", "development"),
    )
