"""Headless browser acceptance. Install Playwright and point CHROME_BIN at a browser."""

import asyncio
import os
import sys
from pathlib import Path
from playwright.async_api import async_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from evals.run import server


async def exercise(url):
    chrome = os.getenv(
        "CHROME_BIN", r"C:\Program Files\Google\Chrome\Application\chrome.exe"
    )
    pw = await async_playwright().start()
    browser = await pw.chromium.launch(executable_path=chrome or None, headless=True)
    try:
        page = await browser.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        await page.goto(url, wait_until="domcontentloaded")
        await page.click("#account")
        await page.click("[data-mode=demo]")
        await page.click("#submitProfile")
        await page.wait_for_function("!document.querySelector('dialog').open")
        await page.evaluate(
            """() => {window.SpeechRecognition = class {start(){this.onresult({results:[[{transcript:'Order something spicy under 300'}]]})}};window.speechSynthesis.speak=()=>window.__spoken=true}"""
        )
        await page.click("#voice")
        assert (
            await page.eval_on_selector("#message", "n=>n.value")
            == "Order something spicy under 300"
        )
        await page.click("#speak")
        await page.click(".send")
        await page.wait_for_function(
            "document.querySelector('#thread').innerText.includes('Place this order?') && window.__spoken",
            timeout=45000,
        )
        assert await page.eval_on_selector("#cart", "n=>n.innerText.includes('₹')")
        await page.click("#thread .bubble:last-child button")
        await page.wait_for_function(
            "document.querySelector('#orders').innerText.includes('PLACED') || document.querySelector('#orders').innerText.includes('ACCEPTED')"
        )
        await page.set_viewport_size({"width": 390, "height": 844})
        assert await page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        await page.click("#invite")
        await page.wait_for_function(
            "document.querySelector('#inviteOut').textContent.includes('invite=')"
        )
        assert not errors, errors
        print(
            "Browser passed: demo onboarding, speech API controls, streamed trace, cart, confirmation, status, invitation and mobile width."
        )
    finally:
        await browser.close()
        await pw.stop()


if __name__ == "__main__":
    with server() as (client, _):
        asyncio.run(exercise(str(client.base_url)))
