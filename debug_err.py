import asyncio
from playwright.async_api import async_playwright

async def main():
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        page = await browser.new_page(viewport={"width": 1400, "height": 900})
        async def on_pageerror(e):
            print("PAGEERROR:", e)
            try:
                print("  location:", e.location if hasattr(e,'location') else 'n/a')
            except Exception as ex:
                print("  loc err:", ex)
        page.on("pageerror", on_pageerror)
        await page.goto("http://127.0.0.1:9000/", wait_until="networkidle")
        await page.wait_for_timeout(2000)
        await browser.close()

asyncio.run(main())
