"""End-to-end company run against a temporary server on loopback. No external provider."""


import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time

import httpx
from playwright.sync_api import sync_playwright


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
        env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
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
                    args=["--enable-unsafe-swiftshader", "--use-angle=swiftshader",
                          "--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream",
                          "--use-file-for-fake-audio-capture="+str(Path(os.environ["FORGE_TEST_WAV"]).resolve())],
                )
                page = browser.new_page(viewport={"width": 1280, "height": 800})
                page.set_default_timeout(70000)
                errors = []
                page.on("pageerror", lambda e: errors.append(str(e)))
                page.add_init_script(
                    f"if(location.origin==={json.dumps(base)})localStorage.setItem('ff-session',{json.dumps(json.dumps(state))})"
                )
                page.set_default_timeout(24000)
                chats=[]
                page.on("request",lambda req: chats.append((req.url.split("/agents/")[-1],req.post_data_json)) if req.url.endswith("/chat") and req.method=="POST" else None)
                page.goto(base+"/office")
                page.wait_for_timeout(4200)
                page.keyboard.press("Space")
                page.wait_for_timeout(1800)
                def visit(agent):
                    page.keyboard.press("Slash")
                    box=page.get_by_placeholder("Give a task",exact=False)
                    box.fill("/go "+agent)
                    box.press("Enter")
                    page.get_by_text("Press E to see "+agent+"'s computer", exact=True).wait_for()
                    page.wait_for_timeout(1100)
                visit("Content Writer")
                page.screenshot(path=out/"Writer-desk.png")
                print("Desk targeted",flush=True)
                page.keyboard.down("t")
                page.wait_for_timeout(3000)
                print(page.locator('body').inner_text()[:310],flush=True)
                with page.expect_response(lambda r:r.url.endswith("/voice/transcribe")) as heard:
                    page.keyboard.up("t")
                print("Transcription",heard.value.status,heard.value.json().get("text"),flush=True)
                page.get_by_text("You said:", exact=False).wait_for(timeout=40000)
                print(chats,flush=True)
                assert len(chats)==1 and chats[0][0]=="Content%20Writer/chat"
                assert chats[0][1]["text"].lower().strip("?. ") == "what are you working on today"
                page.screenshot(path=out/"Voice-reply.png")
                visit("Financial Analyst")
                page.screenshot(path=out/"Finance-desk.png")
                page.keyboard.press("e")
                page.get_by_role("dialog").wait_for()
                page.keyboard.press("Escape")
                page.get_by_role("dialog").wait_for(state="hidden")
                page.keyboard.down("s")
                page.wait_for_timeout(1400)
                page.keyboard.up("s")
                page.keyboard.press("o")
                page.wait_for_timeout(900)
                page.keyboard.press("t")
                page.wait_for_timeout(1200)
                assert len(chats)==1
                assert not errors,errors
                print("Desk navigation, targeting, voice and overview checks passed.")
                browser.close()
    finally:
        if os.name=="nt" and proc.poll() is None:
            subprocess.run(["taskkill","/PID",str(proc.pid),"/T","/F"],stdout=subprocess.DEVNULL)
        else:
            proc.terminate()
        proc.wait()
