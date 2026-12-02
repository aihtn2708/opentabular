"""Retake the README screenshots from the example project.

    pip install playwright && playwright install chromium
    otab serve -p examples/sales --port 7997 &
    python docs/images/take_screenshots.py
    pngquant --quality 70-90 --strip --force --ext .png docs/images/*.png

Run it on a copy of the example if you do not want the dashboard's filters
or the data page's preview to touch your checkout (they only read).
"""
import asyncio
import sys
from pathlib import Path

from playwright.async_api import async_playwright

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:7997"
OUT = Path(__file__).resolve().parent


async def main() -> None:
    async with async_playwright() as pw:
        browser = await pw.chromium.launch()
        for scheme in ("light", "dark"):
            page = await browser.new_page(viewport={"width": 1280, "height": 860}, device_scale_factor=2,
                                          color_scheme=scheme)
            await page.goto(BASE + "/dashboards/sales-overview")
            await page.wait_for_timeout(1500)
            await page.click(".otab-bar-row >> text=Bikes")
            await page.wait_for_timeout(1500)
            await page.screenshot(path=OUT / f"dashboard-{scheme}.png", full_page=True)
            await page.close()
        page = await browser.new_page(viewport={"width": 1280, "height": 760}, device_scale_factor=2)
        await page.goto(BASE + "/")
        await page.fill("#ask", "top 5 products by revenue in 2024")
        await page.click("#ask-form button")
        await page.wait_for_timeout(1500)
        await page.screenshot(path=OUT / "explore.png")
        await page.goto(BASE + "/data")
        await page.wait_for_timeout(1000)
        await page.click("button.measure >> text=Sales YoY %")
        await page.click("#preview")
        await page.wait_for_timeout(800)
        await page.screenshot(path=OUT / "data.png")
        await browser.close()


asyncio.run(main())
