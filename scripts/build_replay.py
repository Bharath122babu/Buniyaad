"""Build the standalone, network-free evidence viewer from a reviewed report."""
import json
from pathlib import Path
from playwright.sync_api import sync_playwright
import os

root=Path(__file__).resolve().parents[1]
report=json.loads((root/"docs/replay.json").read_text(encoding="utf-8-sig"))
template=(root/"scripts/replay-template.html").read_text(encoding="utf-8-sig")
page_html=template.replace("REPORT_DATA",json.dumps(report,ensure_ascii=False).replace("<","\\u003c"))
dest=root/"frontend/public/shift-replay.html"
dest.write_text(page_html,encoding="utf8")
with sync_playwright() as pw:
    exe=Path(os.getenv("ProgramFiles","."))/"Google/Chrome/Application/chrome.exe"
    browser=pw.chromium.launch(executable_path=str(exe) if exe.is_file() else None)
    page=browser.new_page(viewport={"width":1200,"height":930})
    errors=[]
    page.on("pageerror",lambda e:errors.append(str(e)))
    page.goto(dest.as_uri())
    page.click("#play")
    page.wait_for_function("document.querySelector('#slider').value !== '0'",timeout=3000)
    page.click("#play")
    for button,shift in zip(["first","second"],report["shifts"]):
        page.click("#"+button)
        for field in ["sales","received","due"]:
            assert page.inner_text("#"+field)=="₹"+str(shift[field]//100)
        assert page.inner_text("#stock")==str(shift["remaining"])+" plates"
    assert len(report["agent_outputs"])==page.locator("#roles button").count()==4
    page.locator("#roles button").nth(2).click()
    page.screenshot(path=str(root/"docs/replay-preview.png"))
    page.set_viewport_size({"width":390,"height":844})
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
    assert not errors,errors
    browser.close()
print("Replay verified",len(report["events"]),"events")
