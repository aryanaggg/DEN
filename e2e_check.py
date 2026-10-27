"""End-to-end check against the real Gesture Home server.

Picks one real discovered Tuya device, creates a point gesture for it via the
web UI, triggers the Test button, and prints the plain-language result.

Run with the server already started (path may differ on your machine):
    python e2e_check.py
"""
import asyncio
from playwright.async_api import async_playwright


async def main():
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        page = await browser.new_page(viewport={"width": 1400, "height": 900})

        await page.goto("http://127.0.0.1:9000/", wait_until="networkidle")
        await page.wait_for_timeout(1500)

        # 1. Discover and add a real Tuya device via the API.
        device_name = await page.evaluate("""async () => {
          const r = await fetch('/api/discover');
          const {devices} = await r.json();
          const tuya = devices.find(d => d.backend === 'tuya');
          if (!tuya) return null;
          const cfg = {camera:{source:'0',width:1280,height:720,mirror:false,headers:{}},
                       tuning:{dwell:1,push_ratio:1.22,push_window:0.4,cooldown:2.5},
                       ha:{url:'http://homeassistant.local:8123',token_env:'HA_TOKEN'},
                       devices:{}};
          cfg.devices[tuya.name||tuya.dev_id||tuya.host] = {
            gesture:'point', op:'toggle', backend:'tuya',
            id: tuya.dev_id||tuya.name, ip: tuya.ip||tuya.host,
            key: tuya.key||'', version: tuya.version||3.4, dp: 1};
          await fetch('/api/config',{method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify(cfg)});
          return tuya.name||tuya.dev_id||tuya.host;
        }""")
        if not device_name:
            print("FAIL: no Tuya device discovered on the LAN.")
            await browser.close()
            return
        print(f"1. Device added: {device_name}")

        # 2. Refresh config so the page sees the new device.
        await page.evaluate("loadCfg().then(()=>render())")
        await page.wait_for_timeout(800)

        # 3. Create a point gesture: device -> action -> gesture + zone.
        await page.click('text=+ Add gesture')
        await page.wait_for_selector('input[name="addDev"]', state="visible", timeout=15000)
        await page.click('input[name="addDev"]')
        await page.click('button:has-text("Next")')
        await page.wait_for_timeout(500)
        await page.click('button:has-text("Next")')
        await page.wait_for_timeout(500)
        # set zone directly (headless-friendly)
        await page.evaluate("""() => {
          addState.zone = [0.2, 0.25, 0.5, 0.55];
          const btn = document.getElementById('saveBtn');
          if (btn) btn.className = 'primary';
        }""")
        await page.click('button:has-text("Save gesture")')
        await page.wait_for_timeout(1000)
        print(f"2. Point gesture created for {device_name}")

        # 4. Trigger the Test button and print the result.
        await page.click('button:has-text("Test")')
        await page.wait_for_timeout(6000)
        result = await page.locator(".result").all_text_contents()
        print(f"3. Test result: {result}")
        await browser.close()


asyncio.run(main())
