"""Local inference accounting. Remote billing has no verified conversion yet."""
import json
import sqlite3
from contextlib import closing
from contextvars import ContextVar
from functools import wraps
from pathlib import Path

LIMIT = 250_000_000
agent_name = ContextVar("agent_name", default="embedding")
attempt_number = ContextVar("attempt_number", default=0)
route = ContextVar("route", default="primary")


class Ledger:
    def __init__(self, path=None):
        self.path = path or Path.home() / ".astra" / "usage.sqlite3"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS usage(
                id INTEGER PRIMARY KEY, created TEXT DEFAULT CURRENT_TIMESTAMP,
                agent TEXT, model TEXT, kind TEXT, attempt INTEGER, route TEXT,
                reserved INTEGER, input INTEGER, output INTEGER, cached INTEGER,
                reasoning INTEGER, total INTEGER)""")

    def reserve(self, amount, model, kind):
        if type(amount) is not int or not 0 < amount <= LIMIT:
            raise ValueError("Invalid reservation")
        with closing(sqlite3.connect(self.path, timeout=15)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            used = db.execute("SELECT coalesce(sum(coalesce(total,reserved)),0) FROM usage").fetchone()[0]
            if agent_name.get() == "astra-smoke":
                smoke = db.execute("SELECT coalesce(sum(coalesce(total,reserved)),0) FROM usage "
                                   "WHERE agent='astra-smoke'").fetchone()[0]
                if smoke + amount > 100_000:
                    raise ValueError("Discovery and smoke allocation exhausted")
            if used + amount > LIMIT:
                raise ValueError("Global token allocation exhausted")
            return db.execute("""INSERT INTO usage(agent,model,kind,attempt,route,reserved)
                VALUES(?,?,?,?,?,?)""", (agent_name.get(), model, kind, attempt_number.get(),
                                         route.get(), amount)).lastrowid

    def reconcile(self, idx, usage, embedding=False):
        if not isinstance(usage, dict):
            return
        i = usage.get("prompt_tokens")
        o = usage.get("completion_tokens", 0 if embedding else None)
        valid = lambda n: type(n) is int and 0 <= n < 2**60
        if not valid(i) or not valid(o):
            return
        total = usage.get("total_tokens", i + o)
        if not valid(total) or total < i + o:
            return
        def detail(group, key, bound):
            obj = usage.get(group)
            n = obj.get(key) if isinstance(obj, dict) else None
            return n if valid(n) and n <= bound else None
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("""UPDATE usage SET input=?, output=?, cached=?, reasoning=?, total=?
                WHERE id=? AND total IS NULL""",
                (i, o, detail("prompt_tokens_details","cached_tokens",i),
                 detail("completion_tokens_details","reasoning_tokens",o), total, idx))

    def report(self):
        with closing(sqlite3.connect(self.path)) as db:
            db.row_factory = sqlite3.Row
            rows = [dict(r) for r in db.execute("""SELECT agent,model,kind,route,attempt,
                count(*) requests, sum(input) input, sum(output) output, sum(cached) cached,
                sum(reasoning) reasoning, coalesce(sum(total),0) confirmed,
                sum(CASE WHEN total IS NULL THEN reserved ELSE 0 END) held
                FROM usage GROUP BY agent,model,kind,route,attempt""")]
        used = sum(r["confirmed"] + r["held"] for r in rows)
        return dict(limit=LIMIT, remaining=LIMIT-used, provider_charges=None,
                    warnings=[p for p in (50,70,85,95) if used*100 >= LIMIT*p], groups=rows)


def metered(send):
    @wraps(send)
    def wrapper(self, body, *args, **kwargs):
        from .providers import ProviderError
        if self._host not in ("127.0.0.1", "::1"):
            raise ProviderError("Remote inference disabled pending verified provider accounting")
        embedding = "input" in body
        amount = len(json.dumps(body).encode()) + 512 + body.get("max_tokens", 0)
        try:
            ledger = Ledger()
            idx = ledger.reserve(amount, body.get("model"), "embedding" if embedding else "chat")
        except (ValueError, OSError, sqlite3.Error) as exc:
            raise ProviderError("Cannot reserve inference budget") from exc
        result = send(self, body, *args, **kwargs)
        ledger.reconcile(idx, result.get("usage"), embedding)
        return result
    return wrapper


if __name__ == "__main__":
    print(json.dumps(Ledger().report(), indent=2))
