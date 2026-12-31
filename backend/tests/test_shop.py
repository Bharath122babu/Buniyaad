from concurrent.futures import ThreadPoolExecutor

from fastapi.testclient import TestClient

from ff.api import create_app
from .test_api import session, setup_sunita


def test_shop(tmp_path):
    with TestClient(
        create_app("sqlite:///" + (tmp_path / "shop.db").as_posix(), inline_jobs=True)
    ) as c:
        auth = session(c)
        bid, _ = setup_sunita(c, auth)
        url = f"/v1/businesses/{bid}/operations"
        assert c.get(url, headers=session(c)).status_code == 403

        def act(kind, key, **kwargs):
            return c.post(url, headers=auth, json=dict(kind=kind, key=key, **kwargs))

        def board():
            return c.get(url, headers=auth).json()

        def link():
            return {"X-Invite": c.post(url + "/invite", headers=auth).json()["token"]}

        assert act("add", "stock001", product="thali", qty=5).is_success
        assert act("add", "stock001", product="thali", qty=5).is_success
        assert act("add", "stock001", product="thali", qty=6).status_code == 409
        links = [link(), link()]
        assert set(c.post("/v1/shop", headers=links[0]).json()[0]) == {
            "product",
            "label",
            "price",
        }
        sale = dict(kind="order", customer="Anu", price=6000, product="thali", qty=5)
        assert (
            c.post(
                "/v1/shop", headers=links[0], json=dict(sale, key="customer0", price=10)
            ).status_code
            == 409
        )

        def buy(i):
            return c.post(
                "/v1/shop", headers=links[i], json=dict(sale, key=f"customer{i}")
            ).status_code

        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(buy, [0, 1]))
        assert sorted(results) == [200, 409]
        i = results.index(200)
        assert buy(i) == 200
        assert c.post("/v1/shop", headers=links[i]).status_code == 409
        key = f"customer{i}"
        assert board()["products"][0]["available"] == board()["sales"] == 0
        assert act(
            "payment", "payment1", order=key, amount=10000, method="UPI"
        ).is_success
        assert act("cancel", "cancel01", order=key).status_code == 409
        assert act("deliver", "delivery", order=key).is_success
        assert act("deliver", "delivery", order=key).is_success
        assert act("deliver", "delivery2", order=key).status_code == 409
        assert board()["due"] == 20000
        assert board()["margin"] == 18500
        assert (
            act(
                "payment", "payment2", order=key, amount=20001, method="cash"
            ).status_code
            == 409
        )
        assert act(
            "payment", "payment2", order=key, amount=20000, method="cash"
        ).is_success
        assert act("expense", "expense1", amount=3000, note="Transport").is_success
        b = board()
        assert b["orders"] == [] and b["receipts"] == {"cash": 20000, "UPI": 10000}
        assert b["sales"] == 30000 and b["spent"] == 3000
        entries = c.get(url.replace("operations", "ledger"), headers=auth).json()[
            "entries"
        ]
        assert (
            len(entries) == 2 and sum(e["sales_paise"] or 0 for e in entries) == 30000
        )
        assert sum(e["expenses_paise"] or 0 for e in entries) == 3000
        assert b["products"][0]["sold"] == 5 and b["products"][0]["short"] == 25
        assert b["week"] == [
            dict(day=b["day"], sales=30000, received=30000, spent=3000)
        ]
        assert (
            c.patch(
                "/v1/ledger/" + entries[0]["entry_id"],
                headers=auth,
                json={"sales_paise": 1},
            ).status_code
            == 409
        )
        assert act("add", "newstock", product="thali", qty=5).is_success
        assert act(key="nextsale", **sale).is_success
        assert act(
            "payment", "payment3", order="nextsale", amount=200, method="cash"
        ).is_success
        assert act(
            "refund", "refund01", order="nextsale", amount=200, method="cash"
        ).is_success
        assert act("cancel", "cancel02", order="nextsale").is_success
        assert board()["products"][0]["available"] == 5
