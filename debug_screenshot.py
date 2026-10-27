import asyncio
from playwright.async_api import async_playwright

async def main():
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        page = await browser.new_page(viewport={"width": 1400, "height": 900})
        errors=[]
        page.on("console", lambda m: errors.append(f"CONSOLE {m.type}: {m.text}"))
        page.on("pageerror", lambda e: errors.append(f"PAGEERROR: {e}"))
        page.on("requestfailed", lambda r: errors.append(f"REQFAIL {r.url} {r.failure}"))
        await page.goto("http://127.0.0.1:9000/", wait_until="networkidle")
        await page.wait_for_timeout(1000)
        await page.click('text=+ Add gesture')
        await page.wait_for_timeout(6000)
        # dump step1 inner html
        html = await page.evaluate("()=>document.getElementById('step1List').innerHTML||'<empty>'")
        print("STEP1LIST:", html)
        print("ERRORS:", errors[:10])
        await page.screenshot(path="screenshot_add_step1_debug.png", full_page=True)
        await browser.close()

asyncio.run(main())
