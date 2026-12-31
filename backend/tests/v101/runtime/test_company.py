from tests.v5.runtime.helpers import client, make_app, session, wait
from zipfile import ZipFile
from io import BytesIO


def test_launch(tmp_path):
    c = client(make_app(tmp_path))
    auth = session(c)
    biz = c.post("/v1/businesses", headers=auth, json={"language": "en"}).json()[
        "business_id"
    ]

    def command(s):
        return c.post(
            "/v1/commands", headers=auth, json={"text": s, "business_id": biz}
        ).json()

    assert command("/goal marketing Promote cotton")["ok"]
    assert command("/share Ready in June")["ok"]
    rid = command("/launch Lotus | Cotton shirts are here | 1400.50 | 200")["result"][
        "run_id"
    ]
    v = wait(c, auth, rid)
    assert v["status"] == "completed", v
    reports = c.get("/v1/reports", headers=auth).json()
    assert len(reports) == 6
    archive = ZipFile(
        BytesIO(c.get("/v1/reports/" + reports[0]["id"], headers=auth).content)
    )
    assert b"1200.50" in archive.read("finance.csv")
    assert b"Cotton" in archive.read("caption.md")
    assert b"X-Unsent: 1" in archive.read("announcement.eml")
    assert ZipFile(BytesIO(archive.read("inventory.zip"))).testzip() is None


def test_scope_and_pair(tmp_path):
    c = client(make_app(tmp_path))
    auth, other = session(c), session(c)
    biz = c.post("/v1/businesses", headers=auth, json={"language": "en"}).json()[
        "business_id"
    ]

    def send(command):
        return c.post(
            "/v1/commands", headers=auth, json={"text": command, "business_id": biz}
        ).json()

    assert send("/goal finance Internal estimate")["ok"]
    assert send("/share Company brief")["ok"]
    url = "/v1/factory/board?business_id=" + biz
    assert c.get(url, headers=other).status_code in (403, 404)
    board = c.get(url, headers=auth).json()
    assert len(board["boxes"]) == 6
    assert (
        next(b for b in board["boxes"] if b["id"] == "finance")["goal"]
        == "Internal estimate"
    )
    ticket = c.post("/v1/factory/ticket?business_id=" + biz, headers=auth).json()
    header = {"X-Astra-Monitor": c.post("/v1/factory/pair", json=ticket).json()["key"]}
    assert c.post("/v1/factory/pair", json=ticket).status_code == 403
    assert c.get("/v1/factory/follow").status_code == 403
    rid = send("/build Lotus")["result"]["run_id"]
    assert wait(c, auth, rid)["status"] == "completed"
    log = c.get("/v1/factory/follow", headers=header).text
    assert "zipfile -t" in log and "[exit 0]" in log and "company.execute" in log
    assert "SHA-256" not in log
    assert "Internal estimate" not in log and "Company brief" not in log
    assert c.get("/v1/runs/" + rid, headers=other).status_code in (403, 404)


def test_post_photo(tmp_path):
    from PIL import Image
    import base64

    c = client(make_app(tmp_path))
    auth = session(c)
    biz = c.post("/v1/businesses", headers=auth, json={"language": "en"}).json()[
        "business_id"
    ]
    data = {
        "business_id": biz,
        "text": "/post Lotus | New arrivals",
        "photo": "aW52YWxpZA==",
    }
    assert c.post("/v1/factory/order", json=data, headers=auth).status_code == 422
    buf = BytesIO()
    Image.new("RGB", (16, 16), "green").save(buf, "PNG")
    data["photo"] = base64.b64encode(buf.getvalue()).decode()
    rid = c.post("/v1/factory/order", json=data, headers=auth).json()["run_id"]
    assert wait(c, auth, rid)["status"] == "completed"
    rep = c.get("/v1/reports", headers=auth).json()[0]
    z = ZipFile(BytesIO(c.get("/v1/reports/" + rep["id"], headers=auth).content))
    assert "photo.jpg" in z.namelist() and b"New arrivals" in z.read("caption.txt")


def test_model_drafts_use_only_public_fields(tmp_path):
    from tests.v5.runtime.harness import FakeModel, done

    provider = FakeModel(
        {
            "Content Writer": [done(text="Model caption")],
            "Operations Manager": [done(text="Model email")],
        }
    )
    app = make_app(tmp_path, provider=provider, operators=(), ws=False)
    c = client(app)
    auth = session(c)
    biz = c.post("/v1/businesses", headers=auth, json={"language": "en"}).json()[
        "business_id"
    ]
    c.post(
        "/v1/commands",
        headers=auth,
        json={"text": "/note marketing Company private", "business_id": biz},
    )
    rid = c.post(
        "/v1/factory/order",
        headers=auth,
        json={
            "business_id": biz,
            "text": "/launch Lotus | A new store | 12345 | 4455",
            "assisted": True,
            "public_goal": "New audience",
        },
    ).json()["run_id"]
    v = wait(c, auth, rid)
    assert v["status"] == "completed", v
    assert len(provider.requests) == 2
    for req in provider.requests:
        assert (
            "12345" not in str(req)
            and "Company private" not in str(req)
            and "New audience" in str(req)
        )
        assert req["tools"] == []
    rep = c.get("/v1/reports", headers=auth).json()[0]
    z = ZipFile(BytesIO(c.get("/v1/reports/" + rep["id"], headers=auth).content))
    assert z.read("caption.md") == b"Model caption" and b"Model email" in z.read(
        "announcement.eml"
    )
