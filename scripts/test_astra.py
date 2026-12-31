"""Standalone studio and Office export acceptance tests. Run against a disposable development database."""
import json
import os
from pathlib import Path
import tempfile
from zipfile import ZipFile
import httpx
from playwright.sync_api import sync_playwright

root = Path(__file__).resolve().parents[1]
output = Path(os.environ.get("ASTRA_OUTPUT", "astra-checks"))
output.mkdir(exist_ok=True, parents=True)
base = os.environ.get("FF_SCREENSHOT_URL", "http://127.0.0.1:8000")
with sync_playwright() as p:
    browser = p.chromium.launch(executable_path=os.getenv("FF_SCREENSHOT_BROWSER"), args=[
        "--use-gl=angle","--use-angle=swiftshader","--enable-unsafe-swiftshader",
        "--ignore-gpu-blocklist","--in-process-gpu","--no-zygote","--disable-dev-shm-usage"])
    page=browser.new_page(viewport={"width":1280,"height":850})
    page.set_default_timeout(10000)
    errors=[]
    page.on("pageerror",lambda e:errors.append(str(e)))
    page.goto((root/"frontend/public/astra/index.html").as_uri())
    frame=page.frame_locator("iframe")
    assert "3 products" in frame.locator("#total").inner_text()
    frame.locator("#item").fill("Coat")
    frame.locator("#form button").click()
    assert "4 products" in frame.locator("#total").inner_text()
    page.click("#personal")
    page.fill("#email","owner@example.test")
    page.click("#fill")
    assert not page.input_value("#filled")
    page.check("#approve")
    page.click("#fill")
    assert page.input_value("#filled")=="owner@example.test" and not page.is_checked("#approve")
    page.click("#clear")
    assert not page.input_value("#filled")
    page.click("#close")
    page.click("#test")
    page.screenshot(path=output/"Astra-Studio.png",full_page=True)
    with page.expect_download() as download:
        page.click("#download")
    download.value.save_as(output/"UrbanThread.zip")
    with tempfile.TemporaryDirectory() as temp:
        with ZipFile(output/"UrbanThread.zip") as z:
            assert set(z.namelist())=={"index.html","README.md"} and z.testzip() is None
            assert all(b'owner@example' not in z.read(f) for f in z.namelist())
            z.extractall(temp)
        page.fill("#brief","Make a task board")
        page.click("#build")
        frame.get_by_text("0 of 3 tasks completed").wait_for()
        page.select_option("#kind","landing")
        page.click("#build")
        frame.locator("#about").wait_for()
        page.goto((Path(temp)/"index.html").as_uri())
        page.fill("#item","Socks")
        page.click("#form button")
        page.reload()
        assert "Socks" in page.inner_text("body")
    assert not errors,errors
    print("Offline projects, one-time fill, ZIP download and reload passed.",flush=True)
    if not os.getenv("ASTRA_OFFLINE_ONLY"):
        with httpx.Client(trust_env=False,timeout=30) as client:
            session=client.post(base+"/v1/sessions",json={"language":"en"}).json()
            auth={"Authorization":"Bearer "+session["token"]}
            seed=client.post(base+"/v1/dev/seed",headers=auth,json={"persona":"sunita"})
            seed.raise_for_status()
        state={"state":{"language":"en","token":session["token"],"founderId":session["founder_id"],
                        "businessId":seed.json()["business_id"],"voiceSpeed":1,"textSize":"normal"},"version":0}
        office={"state":{"quality":"low","introSeen":True,"muted":True},"version":0}
        page.add_init_script(f"if(location.origin==={json.dumps(base)}){{localStorage.setItem('ff-session',{json.dumps(json.dumps(state))});localStorage.setItem('ff-office',{json.dumps(json.dumps(office))});}}")
        page.set_default_timeout(120000)
        page.goto(base+"/astra/index.html")
        page.locator("#build").wait_for()
        page.goto(base+"/office",wait_until="domcontentloaded")
        page.locator("canvas").wait_for()
        page.wait_for_timeout(4500)
        page.screenshot(path=output/"Astra-Office.png")
        page.keyboard.press("k")
        page.locator("#office-help").wait_for()
        page.keyboard.press("k")
        command=page.get_by_role("textbox",name="Commands and tasks")
        command.fill("/talk Scribe")
        command.press("Enter")
        page.locator('[role="dialog"] textarea').wait_for(timeout=30000)
        page.locator('[role="dialog"] textarea').focus()
        page.keyboard.press("Escape")
        page.keyboard.press("Escape")
        page.locator('[role="dialog"]').wait_for(state="hidden",timeout=15000)
        print("Talk arrived and opened chat.",flush=True)
        command.fill("/relay Engineering Lead -> Backend Builder | Review API")
        command.press("Enter")
        page.wait_for_function("document.querySelector('input[aria-label=\"Commands and tasks\"]').value === ''")
        command.fill("/project stock UrbanThread")
        command.press("Enter")
        button=page.get_by_role("button",name="Download (ZIP)").first
        button.wait_for()
        with page.expect_download() as download:
            button.click()
        with ZipFile(download.value.path()) as z:
            assert z.testzip() is None and b"UrbanThread" in z.read("index.html")
        print("Office K, project command and real inbox ZIP passed.",flush=True)
        assert not errors,errors
        page.set_default_timeout(15000)
        page.goto(base+"/projects")
        page.on("dialog",lambda d:d.accept())
        page.get_by_text("New project",exact=False).first.click()
        page.get_by_placeholder("Project name").fill("UrbanThread")
        page.get_by_text("Create draft").click()
        page.get_by_label("Working copy").fill("# UrbanThread\nTrack stock, quantities and low-stock items.")
        page.locator("input[type=file]").nth(1).set_input_files({"name":"acceptance.md","mimeType":"text/markdown","buffer":b"Orders must never reduce stock below zero.\nReload the app and verify stock persists."})
        page.get_by_label("Purpose").select_option(label="Acceptance tests")
        task=page.get_by_label("Task",exact=True)
        task.fill("/tool Engineering /codex")
        page.get_by_text("Send ↑").click()
        page.get_by_text("Default saved",exact=False).wait_for()
        task.fill("Build an inventory dashboard for my clothing store. Flag low stock and let me export a CSV. Run the acceptance tests before delivery.")
        page.screenshot(path=output/"Astra-Projects.png")
        page.get_by_text("Send ZIP to Inbox",exact=False).click()
        page.get_by_text("Download ZIP",exact=True).wait_for()
        page.screenshot(path=output/"Astra-Inbox.png")
        with page.expect_download() as dl:
            page.get_by_text("Download ZIP",exact=True).click()
        with ZipFile(dl.value.path()) as z:
            assert set(z.namelist())=={"README.md","acceptance.md"}
        page.get_by_placeholder("Ask this agent a question…").fill("What can you deliver?")
        page.get_by_text("Send message ↑").click()
        page.locator(".mail pre").filter(has_text="Scribe ·").wait_for()
        page.get_by_text("Projects",exact=False).first.click()
        with tempfile.TemporaryDirectory() as temp:
            project=Path(temp)/"demo"
            project.mkdir()
            (project/"sample.md").write_text("Test folder")
            (project/".env").write_text("hidden")
            page.locator("input[type=file]").first.set_input_files(project)
            page.get_by_text("sample.md",exact=True).first.wait_for()
            assert ".env" not in page.inner_text("body")
        print("Project, purpose, CLI default, archive, inbox and chat passed.",flush=True)
        assert not errors,errors
    browser.close()
