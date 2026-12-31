from ff.api import create_app
from fastapi.testclient import TestClient
from .test_api import session


def profile():
    return dict(
        description="Home cooked lunch for students",
        name="Sunita Tiffins",
        language="en",
        mode="running",
        district="Gwalior",
        state="Madhya Pradesh",
        area="urban",
        channel="home",
        category="FOOD_TIFFIN",
        item="Meal plate",
        price=6000,
        cost=2300,
        stock=12,
        days=26,
        target=30,
        hours=4,
        minutes=6,
        fixed=180000,
        setup=1800000,
        savings=4000000,
        loan="none",
    )


def test_launch():
    with TestClient(create_app("sqlite://", inline_jobs=True)) as c:
        h = session(c)
        for mode in ["new", "running"]:
            b = c.post("/v1/businesses", headers=h, json={"language": "en"}).json()[
                "business_id"
            ]
            path = "/v1/businesses/" + b
            data = profile() | dict(mode=mode)

            def submit(**kwargs):
                return c.post(path + "/launch", headers=h, json=data | kwargs)

            assert submit().json() == dict(
                warnings=[], remaining=2200000, monthly=2706000
            )
            assert c.get(path, headers=h).json()["version"] == 0
            assert submit(brief="123456789012").status_code == 400
            assert submit(target=500).json()["warnings"]
            assert (
                c.post(path + "/launch", headers=session(c), json=data).status_code
                == 403
            )
            assert submit(confirm=True).json()["status"] == "done"
            assert submit(confirm=True).is_success
            assert submit(confirm=True, name="Other").status_code == 409
            assert c.get(path + "/events", headers=h).json()["chain_ok"]
            assert (
                c.get(path + "/operations", headers=h).json()["products"][0][
                    "available"
                ]
                == 12
            )
        assert len(c.get("/v1/launch", headers=h).json()) == 2
        assert not c.get("/v1/launch", headers=session(c)).json()
