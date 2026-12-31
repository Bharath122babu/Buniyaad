"""Refresh bundled offline project templates using the studio's export engine."""
import os
from pathlib import Path
from playwright.sync_api import sync_playwright
from zipfile import ZipFile
root=Path(__file__).resolve().parents[1]
out=root/'backend/ff/runtime/starters'
out.mkdir(exist_ok=True)
with sync_playwright() as p:
    b=p.chromium.launch(executable_path=os.getenv('FF_SCREENSHOT_BROWSER'),args=['--no-zygote'])
    page=b.new_page()
    page.goto((root/'frontend/public/astra/index.html').as_uri())
    for kind in ('stock','tasks','landing'):
        page.fill('#name','ASTRA_PROJECT_NAME')
        page.select_option('#kind',kind)
        page.click('#build')
        with page.expect_download() as d:
            page.click('#download')
        with ZipFile(d.value.path()) as z:
            assert z.testzip() is None
            (out/(kind+'.html')).write_bytes(z.read('index.html'))
    b.close()
