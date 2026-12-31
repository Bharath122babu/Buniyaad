"""Per-agent mailboxes: a table, plus in-process wake-ups so a waiting receiver reacts at once.

Invariants:
- Delivery is at least once: a received message stays queued until it is acked with its receipt; if no
  ack comes within the visibility law it is delivered again (its delivery count goes up, and the old
  receipt is no longer valid). After `mailbox_max_deliveries` unacked deliveries it is dead-lettered
  (status dead, an event records it) instead of being delivered forever.
- Order per sender: a mailbox never hands out a sender's later message while an earlier one from the same
  sender is unacked and in flight, so one sender's messages are processed in send order.
- Messages carry small bodies and references (`body_ref`, for example a blackboard ref), not long text:
  the encoded body is limited by the `message_max_bytes` law.
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, insert, select, update
from sqlalchemy.engine import Connection

from . import schema as t
from ._db import Database, check_json
from .errors import InvalidArgument, StaleReceipt, UnknownRun
from .events import EventLog
from .laws import Laws

SCAN = 500   # queued messages looked at per claim, oldest first


@dataclass(frozen=True)
class Message:
    id: int
    run_id: str
    sender: str
    recipient: str
    kind: str
    body: Any
    body_ref: str | None
    deliveries: int
    sent_at: datetime
    #: Proof of this delivery; `ack` needs it, and it stops working once the message is redelivered.
    receipt: str


def _message(r: Any, deliveries: int) -> Message:
    return Message(r.id, r.run_id, r.sender, r.recipient, r.kind, r.body, r.body_ref, deliveries, r.sent_at,
                   f"{r.id}:{deliveries}")


class MailBus:
    def __init__(self, db: Database, laws: Laws, events: EventLog):
        self.db, self.laws, self.events = db, laws, events

    @staticmethod
    def topic(run_id: str, agent: str) -> str:
        return f"bus:{run_id}:{agent}"

    def send(self, run_id: str, sender: str, to: str, kind: str, *, body: Any = None, body_ref: str | None = None,
             conn: Connection | None = None) -> int:
        """Queue a message in `to`'s mailbox of the run and return its id. Invariant: the body is JSON within
        the message law (else PayloadTooLarge); with `conn` it is queued only if the caller commits."""
        for name, value, limit in (("sender", sender, 80), ("recipient", to, 80), ("kind", kind, 40)):
            if not value or len(value) > limit:
                raise InvalidArgument(f"message {name} must be 1-{limit} characters")
        if body_ref is not None and not (0 < len(body_ref) <= 300):
            raise InvalidArgument("body_ref must be 1-300 characters")
        check_json(body, self.laws.message_max_bytes, "message body")
        now = self.db.now()
        with self.db.tx(conn) as c:
            if c.execute(select(t.runs.c.id).where(t.runs.c.id == run_id)).first() is None:
                raise UnknownRun(f"run {run_id} was never opened")
            res = c.execute(insert(t.messages).values(
                run_id=run_id, sender=sender, recipient=to, kind=kind, body=body, body_ref=body_ref, status="queued",
                deliveries=0, visible_after=now, sent_at=now))
            message_id = int(res.inserted_primary_key[0])
        if conn is None:
            self.db.notifier.notify(self.topic(run_id, to))
        return message_id

    def receive(self, agent: str, run_id: str, timeout: float = 0.0) -> Message | None:
        """The next deliverable message of `agent`'s mailbox, waiting up to `timeout` seconds; None if none.
        Invariant: the message is the oldest deliverable one whose sender has no earlier message in flight."""
        deadline = time.monotonic() + max(0.0, timeout)
        topic = self.topic(run_id, agent)
        while True:
            gen = self.db.notifier.generation(topic)
            message = self._claim(run_id, agent)
            left = deadline - time.monotonic()
            if message is not None or left <= 0:
                return message
            self.db.notifier.wait(topic, gen, min(left, self.laws.poll_max_seconds))

    def _claim(self, run_id: str, agent: str) -> Message | None:
        dead: list[Any] = []
        claimed: Message | None = None
        with self.db.tx() as c:
            now = self.db.now()
            rows = list(c.execute(select(t.messages).where(t.messages.c.run_id == run_id,
                                                           t.messages.c.recipient == agent,
                                                           t.messages.c.status == "queued")
                                  .order_by(t.messages.c.id).limit(SCAN).with_for_update()))
            blocked: set[str] = set()
            for r in rows:
                if r.sender in blocked:
                    continue
                if r.visible_after > now:          # in flight: the sender's later messages wait behind it
                    blocked.add(r.sender)
                    continue
                if r.deliveries >= self.laws.mailbox_max_deliveries:
                    c.execute(update(t.messages).where(t.messages.c.id == r.id).values(status="dead"))
                    dead.append(r)
                    continue
                n = r.deliveries + 1
                c.execute(update(t.messages).where(t.messages.c.id == r.id).values(
                    deliveries=n, delivered_at=now,
                    visible_after=now + timedelta(seconds=self.laws.mailbox_visibility_seconds)))
                claimed = _message(r, n)
                break
            for r in dead:
                self.events.append(run_id, "message_dead", agent=agent, conn=c,
                                   data={"message_id": r.id, "sender": r.sender, "kind": r.kind,
                                         "deliveries": r.deliveries})
        return claimed

    def ack(self, receipt: str) -> None:
        """Mark the delivered message done. Idempotent for the same receipt; a receipt whose delivery was
        superseded (redelivered) or a message that was dead-lettered raises StaleReceipt."""
        try:
            raw_id, raw_n = receipt.split(":")
            message_id, n = int(raw_id), int(raw_n)
        except ValueError:
            raise StaleReceipt(f"malformed receipt {receipt!r}") from None
        with self.db.tx() as c:
            res = c.execute(update(t.messages).where(t.messages.c.id == message_id, t.messages.c.status == "queued",
                                                     t.messages.c.deliveries == n)
                            .values(status="acked", acked_at=self.db.now()))
            row = c.execute(select(t.messages.c.run_id, t.messages.c.recipient, t.messages.c.status,
                                   t.messages.c.deliveries).where(t.messages.c.id == message_id)).first()
        if res.rowcount != 1 and not (row is not None and row.status == "acked" and row.deliveries == n):
            raise StaleReceipt(f"receipt {receipt} is no longer valid")
        self.db.notifier.notify(self.topic(row.run_id, row.recipient))   # the sender's next message is free

    def pending(self, agent: str, run_id: str) -> int:
        """How many messages of the mailbox are not yet acked or dead (in flight ones included)."""
        with self.db.read() as c:
            return int(c.execute(select(func.count()).select_from(t.messages).where(
                t.messages.c.run_id == run_id, t.messages.c.recipient == agent,
                t.messages.c.status == "queued")).scalar_one())

    def dead_letters(self, run_id: str, agent: str | None = None) -> list[Message]:
        """Dead-lettered messages of the run (or of one mailbox), oldest first."""
        with self.db.read() as c:
            q = select(t.messages).where(t.messages.c.run_id == run_id, t.messages.c.status == "dead")
            if agent is not None:
                q = q.where(t.messages.c.recipient == agent)
            return [_message(r, r.deliveries) for r in c.execute(q.order_by(t.messages.c.id))]
