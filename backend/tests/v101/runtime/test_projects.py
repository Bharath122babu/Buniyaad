from io import BytesIO
from zipfile import ZipFile
from tests.v5.runtime.helpers import client, make_app, session


def test_zip_is_owned_and_has_only_template_files(tmp_path):
    c = client(make_app(tmp_path))
    owner, other = session(c), session(c)
    for kind in ("stock","tasks","landing"):
        result = c.post("/v1/commands", headers=owner, json={"text": "/project "+kind+" Lotus"}).json()
        url = "/v1/reports/" + result["result"]["report_id"]
        assert c.get(url, headers=other).status_code in (403,404)
        resp = c.get(url, headers=owner)
        assert resp.headers["content-type"] == "application/zip"
        with ZipFile(BytesIO(resp.content)) as z:
            assert set(z.namelist()) == {"index.html","README.md"}
            assert b"Lotus" in z.read("index.html")
    assert not c.post("/v1/commands", headers=owner, json={"text":"/project stock ../secret"}).json()["ok"]


def test_scribe_validates_and_packages_without_reading_private_values(tmp_path):
    from tests.v5.runtime.harness import FakeModel, call, done, manual_task, runtime, wait_task
    project = {"name":"Lotus","kind":"stock"}
    model = FakeModel({"Scribe":[call("project.check",project),
                                call("project.bundle",project,"zip"),
                                call("personal.request",{"purpose":"contact"},"request"),done()]})
    rt = runtime(tmp_path,provider=model)
    tid = manual_task(rt,"Scribe")
    assert wait_task(rt,tid).state == "completed"
    reports = rt.office_store.reports_of(rt._founder)
    assert {r["format"] for r in reports} == {"zip","md"}
    assert any(r["title"]=="Personal Agent · contact" for r in reports)
    assert all(r["agent"]=="Scribe" for r in reports)


def test_shared_controls_require_production_operator(tmp_path):
    c = client(make_app(tmp_path,env={"FF_ENV":"production"},operators=()))
    auth=session(c)
    assert c.get("/v1/cost",headers=auth).status_code==403
    assert c.post("/v1/agents/Scribe/pause",headers=auth).status_code==403
    assert c.post("/v1/commands",headers=auth,json={"text":"/pause Scribe"}).status_code==403


def test_reviewed_snapshot(tmp_path):
    c = client(make_app(tmp_path))
    owner, other = session(c), session(c)
    def send(files):
        return c.post("/v1/projects/archive",headers=owner,json={"name":"Lotus","files":files})
    for files in ({"../test.txt":"x"},{"CON.py":"x"},{".env":"x"},{"readme.md":"password=abc"},
                  {"a.md":"a","A.md":"b"},{"large.txt":"x"*1000001}):
        assert send(files).status_code==422
    url="/v1/reports/"+send({"src/index.ts":"export {}"}).json()["id"]
    assert c.get(url,headers=other).status_code in (403,404)
    snapshot = url.replace("/reports/", "/projects/snapshots/")
    assert c.get(snapshot,headers=other).status_code in (403,404)
    assert c.get(snapshot,headers=owner).json()=={"name":"Lotus","files":{"src/index.ts":"export {}"}}
    assert ZipFile(BytesIO(c.get(url,headers=owner).content)).read("src/index.ts")==b"export {}"
    assert c.get("/v1/correspondence",headers=other).json()==[]


def test_relay_is_owner_scoped_and_enforces_graph(tmp_path):
    c = client(make_app(tmp_path))
    owner, other = session(c), session(c)
    def send(pair):
        return c.post("/v1/commands",headers=owner,json={"text":"/relay "+pair+" | Review API"}).json()
    assert not send("Scribe -> Backend Builder")["ok"]
    assert send("Engineering Lead -> Backend Builder")["ok"]
    assert c.get("/v1/correspondence",headers=owner).json()[0]["summary"]=="Review API"
    assert c.get("/v1/correspondence",headers=other).json()==[]
