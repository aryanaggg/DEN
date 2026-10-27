import asyncio
from playwright.async_api import async_playwright

async def main():
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        page = await browser.new_page(viewport={"width":1400,"height":900})
        errors=[]
        page.on("pageerror", lambda e: errors.append(f"PAGEERROR: {e}"))
        page.on("console", lambda m: errors.append(f"CONSOLE {m.type}: {m.text}"))
        await page.goto("http://127.0.0.1:9000/", wait_until="networkidle")
        await page.wait_for_timeout(2000)
        # Check devices rendered
        dev_count = await page.locator(".dev").count()
        print("Device cards:", dev_count)
        test_btns = await page.locator('button:has-text("Test")').count()
        print("Test buttons:", test_btns)
        # click first Test button
        await page.click('button:has-text("Test")')
        print("Clicked Test")
        await page.wait_for_timeout(6000)
        results = await page.locator(".result").all_text_contents()
        print("Result texts:", results)
        print("Errors:", errors[:5])
        await page.screenshot(path="screenshot_test_result_diag.png", full_page=True)
        await browser.close()

asyncio.run(main())
