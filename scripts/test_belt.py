"""Disposable local acceptance run. No provider, existing project or user account."""

import tempfile, os, sys, json, subprocess, time, socket
from pathlib import Path
import httpx
from playwright.sync_api import sync_playwright
from ff.service import make_services

root = Path(__file__).resolve().parents[1]
with tempfile.TemporaryDirectory() as td:
    folder = Path(td) / "work"
    folder.mkdir()
    (folder / "calc.py").write_text("def add(a,b):\n    return a - b\n")
    (folder / "test_calc.py").write_text(
        "from calc import add\ndef test_add(): assert add(2,3)==5\n"
    )
    db = "sqlite:///" + (Path(td) / "app.db").as_posix()
    services = make_services(db)
    fid, token = services.store.create_founder("en")
    services.sessions.kw["bind"].dispose()
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = str(sock.getsockname()[1])
    base = "http://127.0.0.1:" + port
    env = {
        **os.environ,
        "FF_ENV": "production",
        "FF_DATABASE_URL": db,
        "FF_STATIC_DIR": str(root / "frontend/dist"),
        "FF_AGENT_WORKSPACE": str(folder),
        "FF_AGENT_OPERATORS": fid,
        "FF_AGENT_PROVIDER": "scripted",
        "PATH": str(Path(sys.executable).parent) + os.pathsep + os.environ["PATH"],
    }
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "ff.api.app:create_app",
            "--factory",
            "--host",
            "127.0.0.1",
            "--port",
            port,
        ],
        cwd=root / "backend",
        env=env,
    )
    try:
        with httpx.Client(
            base_url=base, trust_env=False, headers={"Authorization": "Bearer " + token}
        ) as c:
            for _ in range(100):
                try:
                    if c.get("/healthz").is_success:
                        break
                except httpx.ConnectError:
                    time.sleep(0.1)
            biz = c.post("/v1/businesses", json={"language": "en"}).json()[
                "business_id"
            ]
            state = {
                "state": {
                    "language": "en",
                    "token": token,
                    "founderId": fid,
                    "businessId": biz,
                },
                "version": 0,
            }
            with sync_playwright() as p:
                browser = p.chromium.launch(
                    executable_path=os.getenv("FF_SCREENSHOT_BROWSER"),
                    args=["--no-zygote"],
                )
                page = browser.new_page(viewport={"width": 1360, "height": 900})
                page.add_init_script(
                    f"if(location.origin==={json.dumps(base)})localStorage.setItem('ff-session',{json.dumps(json.dumps(state))})"
                )
                page.goto(base + "/projects")
                page.get_by_label("Task", exact=True).fill(
                    "/assemble fix the bug in calc.py"
                )
                page.get_by_text("Send ↑").click()
                page.get_by_text("Approval needed", exact=True).wait_for(timeout=16000)
                output = Path(os.getenv("ASTRA_OUTPUT", "astra-checks"))
                output.mkdir(exist_ok=True, parents=True)
                page.screenshot(path=output / "Astra-Assembly.png")
                [a] = c.get("/v1/agents/approvals?status=pending").json()
                assert (
                    a["payload"]["args"]["command"]
                    == "python -m pytest -q -p no:cacheprovider test_calc.py"
                )
                c.post(
                    "/v1/agents/approvals/" + a["approval_id"] + "/decision",
                    json={"decision": "approve"},
                ).raise_for_status()
                page.locator(".lineCard strong").filter(has_text="completed").wait_for(
                    timeout=20000
                )
                assert page.locator(".lineCard li[data-state=done]").count() == 5
                page.screenshot(path=output / "Astra-Completed.png")
                print("Assembly line verified")
                browser.close()
    finally:
        if os.name == "nt" and proc.poll() is None:
            # The disposable server owns a persistent shell inside the fixture.
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], check=True)
        else:
            proc.terminate()
        proc.wait()
