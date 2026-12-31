"""Race two authorized pickup requests against one remaining unit on local SQLite."""

import json
import tempfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

from fastapi.testclient import TestClient
from ff.api import create_app
from tests.test_api import session, setup_sunita


def run(rounds=25):
    statuses = Counter()
    with tempfile.TemporaryDirectory() as folder:
        app = create_app(
            "sqlite:///" + (Path(folder) / "orders.db").as_posix(), inline_jobs=True
        )
        try:
            with TestClient(app) as client, ThreadPoolExecutor(2) as pool:
                auth = session(client)
                bid, _ = setup_sunita(client, auth)
                base = f"/v1/businesses/{bid}"
                ops = base + "/operations"

                def record(**data):
                    client.post(ops, headers=auth, json=data).raise_for_status()

                for i in range(rounds):
                    record(key=f"stock-{i:03}", kind="add", product="thali", qty=1)
                    requests = []
                    for j in range(2):
                        token = client.post(ops + "/invite", headers=auth).json()[
                            "token"
                        ]
                        requests.append(
                            dict(
                                headers={"X-Invite": token},
                                json=dict(
                                    kind="order",
                                    key=f"buyer-{i:03}-{j}",
                                    customer=f"Buyer {j}",
                                    product="thali",
                                    qty=1,
                                    price=6000,
                                ),
                            )
                        )
                    start = Barrier(2, timeout=10)

                    def buy(params):
                        start.wait()
                        return client.post("/v1/shop", **params).status_code

                    codes = list(pool.map(buy, requests))
                    statuses.update(codes)
                    if sorted(codes) != [200, 409]:
                        raise RuntimeError(
                            f"Unexpected responses in round {i}: {codes}"
                        )
                    winner = requests[codes.index(200)]
                    client.post("/v1/shop", **winner).raise_for_status()
                    delivery = dict(
                        key=f"delivery-{i:03}",
                        kind="deliver",
                        order=winner["json"]["key"],
                    )
                    record(**delivery)
                    record(**delivery)
                    board = client.get(ops, headers=auth).json()
                    if (
                        board["products"][0]["available"] != 0
                        or board["sales"] != (i + 1) * 6000
                    ):
                        raise RuntimeError("Stock or sales mismatch")
                entries = client.get(base + "/ledger", headers=auth).json()["entries"]
                if len(entries) != rounds:
                    raise RuntimeError("Duplicate or missing sale")
                return dict(
                    rounds=rounds,
                    initial_responses=dict(statuses),
                    order_retries=rounds,
                    delivery_retries=rounds,
                    confirmed_sales=len(entries),
                    sales_paise=board["sales"],
                    final_available=board["products"][0]["available"],
                )
        finally:
            app.state.svc.sessions.kw["bind"].dispose()


if __name__ == "__main__":
    print(json.dumps(run(), indent=2))
