"""Synthetic data generator. Isolated two-shift replay. Live calls are opt-in."""

import argparse
import json
import os
import random
from contextlib import ExitStack
from ff.store import StoreError
import tempfile
from datetime import date, datetime, timezone
from pathlib import Path
from time import monotonic
from unittest.mock import patch

from fastapi.testclient import TestClient
from ff.api import create_app
from ff.launch import assist
from ff.runtime.free_smoke import MODEL
from ff.runtime.models import V5OpenAIProvider


def retry_assist(*args):
    try:
        return assist(*args)
    except StoreError:
        print("Retrying", args[1], flush=True)
        return assist(*args)


def run(live, seed):
    started = monotonic()
    stamp = datetime.now(timezone.utc).isoformat()
    rng = random.Random(seed)
    roles = []
    timeline = []
    events = []
    feed = []
    if live and not os.getenv("FREELLMAPI_API_KEY"):
        raise SystemExit("Set FREELLMAPI_API_KEY for live inference.")
    with tempfile.TemporaryDirectory() as tmp, ExitStack() as cleanup:
        app = create_app(
            "sqlite:///" + (Path(tmp) / "synthetic.db").as_posix(), inline_jobs=True
        )
        cleanup.callback(app.state.svc.sessions.kw["bind"].dispose)
        with TestClient(app) as c:
            token = c.post("/v1/sessions", json={"language": "en"}).json()["token"]
            auth = {"Authorization": "Bearer " + token}

            def call(method, url, payload=None, headers=None, expected=200):
                r = c.request(
                    method,
                    url,
                    headers=auth if headers is None else headers,
                    json=payload,
                )
                if r.status_code != expected:
                    raise RuntimeError(
                        f"{url}: {r.status_code} {r.json().get('detail', '')}"
                    )
                return r.json()

            bid = call("POST", "/v1/businesses", {"language": "en"}, expected=201)[
                "business_id"
            ]
            path = "/v1/businesses/" + bid
            idea = dict(
                description="Home-cooked vegetarian lunch plates for students in Gwalior, pickup only.",
                language="en",
                mode="new",
            )
            factory = app.state.runtime.factory
            owner = app.state.svc.store.owner_of(bid)

            def note(box, role, text):
                with factory.store.tx() as conn:
                    factory.write(conn, owner, bid, box, "note", role, text)

            note("shared", "Founder", idea["description"])
            note("finance", "Bookkeeper", "Internal cash plan INR 40000")
            if live:
                with patch("ff.launch.assist", retry_assist):
                    roles = call("POST", "/v1/launch/coach", idea)
                note("marketing", roles[1]["role"], roles[1]["text"])
            memory = factory.memory(owner, bid, "marketing")
            assert "finance" not in memory and "40000" not in str(memory)
            assert "shared" in memory and "finance" in factory.memory(
                owner, bid, "finance"
            )
            if live:
                provider = V5OpenAIProvider(
                    "http://127.0.0.1:31415/v1",
                    {"small": MODEL},
                    ("127.0.0.1",),
                    timeout_s=60,
                    key_env="FREELLMAPI_API_KEY",
                )
                roles.append(
                    retry_assist(
                        provider,
                        "Content writer",
                        "Write only one short local pickup post for Sunita Tiffins. Include exactly ₹60 and Gwalior. No delivery, discounts, contact details or promises.",
                        json.dumps(memory, ensure_ascii=False),
                        "en",
                    )
                )
                post = roles[-1]["text"]
                if "₹60" not in post or "gwalior" not in post.lower():
                    raise RuntimeError("Hold draft for missing price or city")
            else:
                post = "Sunita Tiffins · Gwalior · ₹60 vegetarian lunch plate · pickup only."
            note("marketing", "Content writer", post)
            assert post in factory.rows(owner, bid, "marketing")[0]["body"]
            feed.append(dict(channel="simulation only", day="2026-12-30", post=post))
            data = dict(
                **idea,
                name="Sunita Tiffins",
                district="Gwalior",
                state="Madhya Pradesh",
                area="urban",
                channel="home",
                category="FOOD_TIFFIN",
                item="Lunch plate",
                price=6000,
                cost=2300,
                target=30,
                hours=4,
                minutes=6,
                days=26,
                savings=4000000,
                setup=1800000,
                fixed=180000,
                stock=30,
                loan="none",
                brief=post,
            )
            for day in (30, 31):
                today = date(2026, 12, day)
                with (
                    patch("ff.operations.today_local", return_value=today),
                    patch("ff.ledger.today_local", return_value=today),
                ):
                    minute = 0

                    def record(kind, **details):
                        events.append(
                            dict(
                                at=f"{today} {9 + minute // 60:02}:{minute % 60:02}",
                                kind=kind,
                                **details,
                            )
                        )

                    def act(kind, ref, **fields):
                        call(
                            "POST",
                            path + "/operations",
                            dict(kind=kind, key=f"shop{day}_{ref}", **fields),
                        )

                        record(kind, **fields)

                    def board():
                        return call("GET", path + "/operations")

                    if day == 30:
                        plan = call("POST", path + "/launch", data)
                        assert (
                            call("POST", path + "/launch", dict(data, confirm=True))[
                                "status"
                            ]
                            == "done"
                        )
                    else:
                        act(
                            "add",
                            "stock",
                            product="first",
                            qty=30 - board()["products"][0]["available"],
                        )
                        act(
                            "payment",
                            "previous",
                            order="ticket30_0",
                            method="cash",
                            amount=balance,
                        )
                    record("ready", available=board()["products"][0]["available"])
                    total = 0
                    for i in range(8):
                        minute = 10 + i * 18
                        qty = rng.randint(1, 3)
                        key = f"ticket{day}_{i}"
                        link = call("POST", path + "/operations/invite")["token"]
                        sale = dict(
                            kind="order",
                            key=key,
                            product="first",
                            qty=qty,
                            price=6000,
                            customer=f"Buyer {i + 1}",
                        )
                        for _ in range(2):
                            call("POST", "/v1/shop", sale, {"X-Invite": link})
                        record(
                            "reserved",
                            order=key,
                            qty=qty,
                            available=board()["products"][0]["available"],
                        )
                        minute += 5
                        if i == 7:
                            act("cancel", "cancel", order=key)
                            continue
                        amount = qty * 6000
                        if i == 0 and day == 30:
                            balance = amount - 3000
                            amount = 3000
                        act(
                            "payment",
                            f"pay{i}",
                            order=key,
                            amount=amount,
                            method="UPI" if i % 2 == 0 else "cash",
                        )
                        minute += 5
                        act("deliver", f"done{i}", order=key)
                        total += qty
                    minute = 145
                    act("expense", "fare", amount=3500, note="Market trip")
                    b = board()
                    assert b["sales"] == 6000 * total and b["margin"] == 3700 * total
                    assert b["products"][0]["available"] == 30 - total
                    assert b["due"] == (balance if day == 30 else 0)
                    minute = 150
                    record("close", sales=b["sales"], due=b["due"])
                    timeline.append(
                        dict(
                            day=b["day"],
                            hours="09:00–11:30 IST",
                            units=total,
                            remaining=30 - total,
                            sales=b["sales"],
                            due=b["due"],
                            received=sum(b["receipts"].values()),
                            expense=b["spent"],
                            contribution=b["margin"],
                        )
                    )
            assert sum(x["sales"] - x["received"] for x in timeline) == 0
            assert call("GET", path + "/events")["chain_ok"]
            if live:
                roles.append(
                    retry_assist(
                        provider,
                        "Operations analyst",
                        "Compare sold units with target 30 per day. Give one concrete way to test demand for pickup lunch near college. Only discuss units. Avoid money and forecasts.",
                        json.dumps(timeline),
                        "en",
                    )
                )

    return dict(
        started_utc=stamp,
        elapsed_seconds=round(monotonic() - started, 2),
        seed=seed,
        virtual_hours=5,
        events=events,
        units="paise",
        mode="live drafting" if live else "local fixture",
        plan=plan,
        agent_outputs=roles,
        tokens=sum(r["input"] + r["output"] for r in roles),
        simulated_feed=feed,
        shifts=timeline,
        checks=[
            "Marketing read the shared goal, Finance note stayed outside Marketing",
            "Marketing draft saved to the department stream",
            "16 orders replayed twice",
            "2 cancellations",
            "14 deliveries",
            "advance settled next day",
            "stock and cash reconcile",
            "event chain verified",
        ],
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--live", action="store_true")
    p.add_argument("--seed", type=int, default=27)
    p.add_argument("--out", type=Path)
    args = p.parse_args()
    result = run(args.live, args.seed)
    if args.out:
        args.out.write_text(
            json.dumps(result, ensure_ascii=False, indent=2), encoding="utf8"
        )
    print(result["mode"], result["elapsed_seconds"], result["tokens"], result["shifts"])
