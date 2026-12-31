"""Capture the running Founders Factory demo in a real browser.

Requires backend dev/browser extras, a running development server and Playwright Chromium
(or FF_SCREENSHOT_BROWSER pointing to a local Chromium executable). No real accounts or data.
Usage: backend/.venv/bin/python scripts/capture_screenshots.py [output-directory]
"""
import json
import os
from pathlib import Path
import sys

import httpx
from playwright.sync_api import sync_playwright

base = os.environ.get("FF_SCREENSHOT_URL", "http://127.0.0.1:8000")
output = Path(sys.argv[1] if len(sys.argv) > 1 else "screenshots")
output.mkdir(parents=True, exist_ok=True)

with httpx.Client(trust_env=False, timeout=30) as client:
    session = client.post(base + "/v1/sessions", json={"language": "en"})
    session.raise_for_status()
    session = session.json()
    seed = client.post(base + "/v1/dev/seed", headers={"Authorization": "Bearer " + session["token"]},
                       json={"persona": "sunita"})
    seed.raise_for_status()
    business = seed.json()["business_id"]

state = {"state": {"language": "en", "token": session["token"],
                   "founderId": session["founder_id"], "businessId": business,
                   "voiceSpeed": 1, "textSize": "normal"}, "version": 0}
office = {"state": {"quality": os.environ.get("FF_SCREENSHOT_QUALITY", "low"),
                    "introSeen": True, "muted": True}, "version": 0}

with sync_playwright() as playwright:
    browser = playwright.chromium.launch(
        executable_path=os.environ.get("FF_SCREENSHOT_BROWSER"),
        headless=True, args=["--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader",
                             "--ignore-gpu-blocklist", "--in-process-gpu", "--no-zygote", "--disable-dev-shm-usage"])
    context = browser.new_context(viewport={"width": 1440, "height": 900}, device_scale_factor=1)
    context.add_init_script(
        f"if(location.origin === {json.dumps(base)}) {{"
        f"localStorage.setItem('ff-session', {json.dumps(json.dumps(state))});"
        f"localStorage.setItem('ff-office', {json.dumps(json.dumps(office))});}}"
    )
    page = context.new_page()
    page.on("pageerror", lambda error: print("Browser error:", error, flush=True))
    page.on("response", lambda response: print("HTTP", response.status, response.url, flush=True)
            if response.status >= 400 else None)

    def capture(route: str, filename: str, ready: str) -> None:
        page.goto(base + route, wait_until="domcontentloaded", timeout=60000)
        page.get_by_text(ready, exact=True).first.wait_for(timeout=30000)
        page.wait_for_timeout(750)
        page.screenshot(path=str(output / filename), timeout=150000)
        print("Captured", filename, flush=True)

    capture("/home", "03-founder-dashboard.png", "Business health")
    capture("/workbench", "04-workbench.png", "Start the run")
    capture("/workbench/agents", "05-agent-directory.png", "Device leases are visible only to operators.")
    capture("/studio/" + business, "06-studio-graph.png", "Counters")

    page.goto(base + "/office", wait_until="domcontentloaded", timeout=60000)
    page.locator("canvas").wait_for(timeout=60000)
    page.wait_for_timeout(3500)
    page.screenshot(path=str(output / "00-lobby.png"), timeout=150000)
    page.keyboard.press("o")
    page.wait_for_timeout(3000)
    page.screenshot(path=str(output / "02-office-overview.png"), timeout=150000)
    print("Captured overview", flush=True)
    page.keyboard.press("3")
    page.wait_for_timeout(3000)
    page.screenshot(path=str(output / "01-office.png"), timeout=150000)
    print("Captured engineering area", flush=True)
    browser.close()
