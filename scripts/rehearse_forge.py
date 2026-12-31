"""Open a fresh fictional Sunita session in a separate browser. No video capture."""
import argparse
import getpass
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import time

import httpx
from playwright.sync_api import sync_playwright

from ff import demo
from ff.jobs import build_inline
from ff.service import make_services
from ff.runtime.free_smoke import MODEL

ROOT = Path(__file__).resolve().parents[1]


def seed(url):
    services = make_services(url)
    try:
        founder, token = services.store.create_founder("en")
        bid, _ = services.store.create_business(founder, "en")
        change = services.store.propose(bid, 0, demo.persona_ops("sunita"), "form", rationale="Fictional rehearsal")
        services.store.decide(change.id, "approve", confirm_warnings=True)
        result = build_inline(services, bid)
        if result["derived"]["runway"]["cash_after_start"] != 2200000:
            raise RuntimeError("Unexpected rehearsal figures")
        return {"version": 0, "state": {"language": "en", "token": token,
                "founderId": founder, "businessId": bid}}
    finally:
        services.sessions.kw["bind"].dispose()


def check_orders(page, browser):
    """Exercise the real customer endpoint with a separate, signed-out context."""
    page.get_by_role("link", name="Orders & cash").click()
    page.get_by_role("button", name="Add stock").click()
    page.get_by_label("Units", exact=True).fill("12")
    page.get_by_role("button", name="Add units").click()
    page.get_by_text("12 × Meal plate").wait_for()
    page.get_by_role("button", name="Create pickup link").click()
    customer = browser.new_page()
    customer.goto(page.get_by_role("link", name="Open customer menu").get_attribute("href"))
    customer.get_by_label("Name for pickup").fill("Anu")
    customer.get_by_label("Quantity").fill("5")
    customer.get_by_role("button", name="Place order").click()
    customer.get_by_text("Order received.", exact=False).wait_for()
    customer.close()
    page.get_by_text("7 × Meal plate").wait_for(timeout=15000)
    page.get_by_role("button", name="Record payment").click()
    page.get_by_label("Already received").fill("100")
    page.get_by_role("button", name="Record UPI").click()
    page.get_by_text("₹200 left").wait_for()
    page.get_by_role("button", name="Hand over").click()
    page.get_by_role("button", name="Confirm delivery").click()
    page.get_by_text("Estimated sales less planned unit costs ₹185", exact=False).wait_for()
    page.reload()
    page.get_by_text("₹200 left").wait_for()
    if os.getenv("FORGE_SHOP_EVIDENCE"):
        page.screenshot(path=os.environ["FORGE_SHOP_EVIDENCE"], full_page=True)
    page.get_by_role("button", name="Record payment").click()
    page.get_by_role("button", name="Record cash").click()
    page.get_by_text("No open orders.", exact=False).wait_for()
    print("Customer order, stock, advance, delivery, margin, reload and final collection verified.")


def check_launch(page,base):
    """A second business under the same founder, with real forms and a fresh kit."""
    page.goto(base+"/launch")
    page.get_by_role("link",name="Watch a sample business").click()
    page.get_by_role("button",name="Dec 31 close").click()
    assert page.locator("#received").inner_text()=="₹990"
    page.get_by_role("button",name="My businesses").click()
    page.get_by_role("button",name="I already sell").click()
    page.locator("textarea").first.fill("I stitch cotton bags for students in Bhopal.")
    page.get_by_role("button",name="Set up my business").click()
    for field,value in dict(name="Nila Bags",district="Bhopal",state="Madhya Pradesh",item="Cotton bag",
                            price=120,cost=50,stock=8,target=6,minutes=40,hours=5,days=24,
                            savings=8000,setup=1000,fixed=500).items():
        page.locator('[name="'+field+'"]').fill(str(value))
    page.locator('[name="category"]').select_option("TAILORING")
    page.get_by_role("button",name="Review numbers").click()
    page.get_by_text("₹9,580",exact=True).wait_for(timeout=8000)
    page.get_by_role("button",name="Confirm and open business").click()
    page.get_by_role("link",name="Orders & cash").click()
    page.get_by_text("8 × Cotton bag").wait_for(timeout=8000)
    page.get_by_role("link",name="My businesses").click()
    page.get_by_role("button",name="Sunita",exact=False).click()
    page.get_by_role("link",name="Orders & cash").click()
    page.get_by_text("7 × Meal plate").wait_for(timeout=8000)
    print("New workspace, forecast, opening inventory and switch back to Sunita verified.")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--offline", action="store_true")
    args = parser.parse_args()
    key = "" if args.offline else os.getenv("FREELLMAPI_API_KEY", "")
    if not key and not args.check and not args.offline:
        key = getpass.getpass("FreeLLMAPI key (hidden), or Enter for offline rehearsal: ").strip()
    with tempfile.TemporaryDirectory(prefix="forge-rehearsal-") as folder:
        url = "sqlite:///" + (Path(folder) / "rehearsal.db").as_posix()
        state = seed(url)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        base = f"http://127.0.0.1:{port}"
        env = {k: v for k, v in os.environ.items() if not k.startswith("FF_") and not k.endswith("API_KEY")}
        env.update(FF_DATABASE_URL=url, FF_STATIC_DIR=str(ROOT/"frontend/dist"), FF_ENV="production",
                   FF_AGENT_PROVIDER="scripted", FF_AGENT_OPERATORS="", FF_WHISPER_MODEL="tiny")
        if key:
            with httpx.Client(trust_env=False,timeout=6) as gateway:
                result = gateway.get("http://127.0.0.1:31415/v1/models",headers={"Authorization":"Bearer "+key})
                if result.status_code != 200:
                    raise RuntimeError("FreeLLMAPI rejected the key. Check the local gateway.")
            env.update(FF_AGENT_PROVIDER="openai_compat", FF_AGENT_LLM_URL="http://127.0.0.1:31415/v1",
                       FF_AGENT_LLM_API_KEY=key, FF_AGENT_MODEL_SMALL=MODEL, FF_AGENT_MODEL_CHEAP=MODEL,
                       FF_AGENT_MODEL_STRONG=MODEL, FF_RUNTIME_MAX_TOKENS="1536")
        print("Live Kilo free model selected." if key else "Offline rehearsal. No live inference.",flush=True)
        print("Fictional data only. Closing this browser discards the rehearsal.",flush=True)
        proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "ff.api.app:create_app", "--factory",
                                "--host", "127.0.0.1", "--port", str(port), "--no-access-log"],
                                cwd=ROOT/"backend", env=env)
        try:
            with httpx.Client(base_url=base, trust_env=False,timeout=3) as client:
                for _ in range(150):
                    if proc.poll() is not None:
                        raise RuntimeError("Server stopped during startup")
                    try:
                        if client.get("/healthz").is_success:
                            break
                    except httpx.ConnectError:
                        time.sleep(.2)
                else:
                    raise RuntimeError("Server did not become ready")
            with sync_playwright() as pw:
                paths = [Path(os.getenv(k,"."))/rel for k in ("ProgramFiles","ProgramFiles(x86)","LOCALAPPDATA")
                         for rel in ("Google/Chrome/Application/chrome.exe","Microsoft/Edge/Application/msedge.exe")]
                exe = next((str(p) for p in paths if p.is_file()),shutil.which("chromium"))
                browser_env = {k:v for k,v in os.environ.items() if not k.endswith("API_KEY")}
                browser = pw.chromium.launch(executable_path=exe, headless=args.check, env=browser_env,
                         args=["--enable-unsafe-swiftshader","--use-angle=swiftshader"] if args.check else ["--start-maximized"])
                page = browser.new_page(no_viewport=not args.check)
                # Set the session only on this loopback origin. Never include it in a URL.
                page.goto(base+"/healthz")
                page.evaluate("v=>localStorage.setItem('ff-session', JSON.stringify(v))", state)
                page.goto(base+"/office")
                if args.check:
                    page.locator(".astra-menu summary").wait_for()
                    page.keyboard.press("Space")
                    page.locator(".astra-menu summary").click()
                    page.get_by_role("link",name="Business plan").click()
                    page.get_by_text("₹22,000",exact=True).first.wait_for()
                    print("Office and starting figures verified.")
                    check_orders(page, browser)
                    check_launch(page,base)
                    browser.close()
                else:
                    while browser.is_connected() and not page.is_closed():
                        try:
                            page.wait_for_timeout(500)
                        except Exception:
                            if not page.is_closed():
                                raise
        finally:
            if proc.poll() is None:
                if os.name == "nt":
                    subprocess.run(["taskkill","/PID",str(proc.pid),"/T","/F"],stdout=subprocess.DEVNULL)
                else:
                    proc.terminate()
                proc.wait(timeout=15)


if __name__ == "__main__":
    main()
