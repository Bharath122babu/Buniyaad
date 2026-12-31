"""Check the sample inventory in Chromium from a file URL without a server."""
from io import BytesIO
from pathlib import Path
import os
import tempfile
from zipfile import ZipFile
from playwright.sync_api import sync_playwright

evidence = Path(os.getenv("ASTRA_OUTPUT", "floor-checks"))
with tempfile.TemporaryDirectory() as work:
    page_file = Path(work) / "index.html"
    with ZipFile(evidence / "UrbanThread-launch.zip") as delivery:
        assert delivery.testzip() is None
        with ZipFile(BytesIO(delivery.read("inventory.zip"))) as stock:
            page_file.write_bytes(stock.read("index.html"))
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=os.getenv("FF_SCREENSHOT_BROWSER"))
        page = browser.new_page(viewport={"width": 1280, "height": 800})
        page.goto(page_file.as_uri())
        page.fill("#item", "Cotton shirt")
        page.fill("#qty", "12")
        page.click("#form button")
        page.reload()
        page.locator("#list").get_by_text("Cotton shirt", exact=False).first.wait_for()
        with page.expect_download() as export:
            page.click("#csv")
        assert b'Cotton shirt",12' in export.value.path().read_bytes()
        page.screenshot(path=evidence / "Company-Inventory.png")
        browser.close()
print("PASS: downloaded app works from disk, retains stock on reload and exports CSV")
