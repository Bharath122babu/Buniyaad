"""End-to-end company run against a temporary server on loopback. No external provider."""

import contextlib
import io
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import zipfile
import httpx
from playwright.sync_api import sync_playwright
from astra_terminal import monitor

root = Path(__file__).resolve().parents[1]
out = Path(os.getenv("ASTRA_OUTPUT", "floor-checks"))
out.mkdir(parents=True, exist_ok=True)
with tempfile.TemporaryDirectory() as tmp:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    base = f"http://127.0.0.1:{port}"
    env = {
        **os.environ,
        "FF_ENV": "production",
        "FF_DATABASE_URL": "sqlite:///" + (Path(tmp) / "demo.db").as_posix(),
        "FF_STATIC_DIR": str(root / "frontend/dist"),
        "FF_AGENT_OPERATORS": "",
        "FF_AGENT_PROVIDER": "scripted",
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
            str(port),
        ],
        cwd=root / "backend",
        env=env,
    )
    try:
        with httpx.Client(base_url=base, trust_env=False, timeout=40) as c:
            for _ in range(400):
                try:
                    if c.get("/healthz").is_success:
                        break
                except httpx.ConnectError:
                    time.sleep(0.2)
            user = c.post("/v1/sessions", json={"language": "en"}).json()
            c.headers["Authorization"] = "Bearer " + user["token"]
            biz = c.post("/v1/businesses", json={"language": "en"}).json()[
                "business_id"
            ]
            state = {
                "state": {
                    "language": "en",
                    "token": user["token"],
                    "founderId": user["founder_id"],
                    "businessId": biz,
                },
                "version": 0,
            }
            with sync_playwright() as p:
                browser = p.chromium.launch(
                    executable_path=os.getenv("FF_SCREENSHOT_BROWSER"),
                    args=["--no-zygote", "--disable-webgl"],
                )
                page = browser.new_page(viewport={"width": 1400, "height": 960})
                page.set_default_timeout(70000)
                errors = []
                page.on("pageerror", lambda e: errors.append(str(e)))
                page.add_init_script(
                    f"if(location.origin==={json.dumps(base)})localStorage.setItem('ff-session',{json.dumps(json.dumps(state))})"
                )
                page.goto(base + "/office")
                page.get_by_text("Company floor · tasks and terminal").click()
                button = lambda name: page.get_by_role("button", name=name, exact=True)
                button("Memory").click()
                for team, goal in (
                    ("Company", "Open UrbanThread on Friday"),
                    ("Marketing", "Prepare a launch caption"),
                    ("Finance", "Calculate the opening balance"),
                ):
                    page.locator(".boxes button").filter(has_text=team).first.click()
                    page.get_by_label("Memory entry").fill(goal)
                    button("Set goal").click()
                    page.locator(".boxes").get_by_text(goal).wait_for()
                button("Orders").click()
                button("Launch company").click()
                page.screenshot(path=out / "Company-Orders.png")
                page.get_by_text("Presentation mode", exact=False).click()
                button("Start work →").click()
                page.locator(".console").filter(has_text="zipfile -t").wait_for()
                page.locator("h1").filter(has_text="completed").wait_for()
                page.wait_for_timeout(2300)
                page.screenshot(path=out / "Company-Terminal.png")
                button("Delivery").click()
                page.get_by_text("UrbanThread-launch.zip", exact=True).wait_for()
                page.screenshot(path=out / "Company-Delivery.png")
                with page.expect_download() as dl:
                    page.locator(".file").filter(
                        has_text="UrbanThread-launch.zip"
                    ).get_by_role("button").click()
                with zipfile.ZipFile(dl.value.path()) as z:
                    assert z.testzip() is None and b"17200.00" in z.read("finance.csv")
                dl.value.save_as(out / "UrbanThread-launch.zip")
                button("Memory").click()
                page.get_by_text("Company", exact=True).first.click()
                page.screenshot(path=out / "Company-Memory.png")
                page.reload()
                page.locator("aside button").first.click()
                page.locator(".console").filter(has_text="zipfile -t").wait_for()
                ticket = c.post("/v1/factory/ticket?business_id=" + biz).json()
                console = io.StringIO()
                with contextlib.redirect_stdout(console):
                    monitor(port, ticket["code"], once=True)
                assert (
                    "zipfile -t" in console.getvalue()
                    and "exit 0" in console.getvalue()
                )
                assert not errors, errors
                print(
                    "PASS: department goals, ordered execution, command stream, export, reload and terminal monitor",
                    flush=True,
                )
                browser.close()
    finally:
        proc.terminate()
        proc.wait(timeout=30)
