import asyncio
from playwright.async_api import async_playwright

async def main():
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        page = await browser.new_page(viewport={"width": 1400, "height": 900})
        errors = []
        page.on("console", lambda m: errors.append(f"CONSOLE {m.type}: {m.text}"))
        page.on("pageerror", lambda e: errors.append(f"PAGEERROR: {e}"))

        await page.goto("http://127.0.0.1:9000/", wait_until="networkidle")
        await page.wait_for_timeout(1500)

        # 1) Main screen — device shows "Needs Tuya login" (no key)
        await page.screenshot(path="screenshot_main.png", full_page=True)
        print("Saved screenshot_main.png")

        badge = await page.locator(".dev .badge").text_content()
        print("Device badge:", repr(badge))

        # Click Test on the no-key device → should say "Needs Tuya login", not send anything
        await page.click('button:has-text("Test")')
        await page.wait_for_timeout(1500)
        results = await page.locator(".result").all_text_contents()
        print("No-key test result:", results)
        await page.screenshot(path="screenshot_no_key_test.png", full_page=True)
        print("Saved screenshot_no_key_test.png")

        # 2) Add gesture flow — step 1 lists the device; step 3 shows camera frame behind canvas
        await page.click('text=+ Add gesture')
        await page.wait_for_selector('input[name="addDev"]', state="visible", timeout=15000)
        await page.wait_for_timeout(500)
        await page.screenshot(path="screenshot_add_step1.png", full_page=True)
        print("Saved screenshot_add_step1.png")

        await page.click('input[name="addDev"]')
        await page.click('button:has-text("Next")')
        await page.wait_for_timeout(500)
        await page.screenshot(path="screenshot_add_step2.png", full_page=True)
        print("Saved screenshot_add_step2.png")

        await page.click('button:has-text("Next")')
        await page.wait_for_timeout(800)
        await page.screenshot(path="screenshot_add_step3.png", full_page=True)
        print("Saved screenshot_add_step3.png")

        # set zone directly, save
        await page.evaluate("""() => {
          addState.zone = [0.2, 0.25, 0.5, 0.55];
          const btn = document.getElementById('saveBtn');
          if (btn) btn.className = 'primary';
        }""")
        await page.wait_for_timeout(300)
        await page.click('button:has-text("Save gesture")')
        await page.wait_for_timeout(1000)
        try:
            await page.wait_for_function("() => !document.getElementById('addDlg').open", timeout=5000)
        except Exception:
            pass
        await page.screenshot(path="screenshot_gesture_saved.png", full_page=True)
        print("Saved screenshot_gesture_saved.png")

        # 3) Test the saved gesture — device still has no key → "Needs Tuya login"
        await page.click('button:has-text("Test")')
        await page.wait_for_timeout(2500)
        results = await page.locator(".result").all_text_contents()
        print("Saved-gesture test result:", results)
        await page.screenshot(path="screenshot_test_result.png", full_page=True)
        print("Saved screenshot_test_result.png")

        print("JS errors:", errors[:5])
        await browser.close()

asyncio.run(main())
