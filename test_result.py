import asyncio
from playwright.async_api import async_playwright

async def main():
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        page = await browser.new_page(viewport={"width":1400,"height":900})
        await page.goto("http://127.0.0.1:9000/", wait_until="networkidle")
        await page.wait_for_timeout(1500)
        await page.click("button:has-text(\"Test\")")
        await page.wait_for_timeout(5000)
        result = await page.locator(".result").text_content()
        print("RESULT:", repr(result))
        await page.screenshot(path="screenshot_test_result.png", full_page=True)
        print("Saved screenshot_test_result.png")
        await browser.close()

asyncio.run(main())
