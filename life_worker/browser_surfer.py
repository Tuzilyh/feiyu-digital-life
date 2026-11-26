"""On-demand Headless Chromium Browser Surfing Engine (Playwright).
Launches Chromium only for the duration of a single page visit and closes immediately to keep idle RAM ~0MB.
Never attempts to bypass CAPTCHAs or anti-bot walls — cleanly skips if detected.
"""
import asyncio
import logging
from typing import Any, Optional

from shared.model_router import analyze_multimodal_with_gemini

logger = logging.getLogger("digital_life.browser_surfer")

BOT_WALL_MARKERS = (
    "verify you are human",
    "attention required! | cloudflare",
    "just a moment...",
    "geetest",
    "recaptcha",
    "hcaptcha",
    "turnstile",
    "访问受限",
    "人机验证",
)


async def browse_url_visually(url: str, extra_hint: str = "") -> Optional[dict[str, Any]]:
    """
    Open a URL in a real headless Chromium browser, render JS/images, scroll naturally,
    capture a JPEG viewport screenshot, and let Gemini 3.8 Flash visually perceive the page.
    Returns {"title", "url", "visual_notes", "excerpt"} or None if skipped/blocked.
    """
    try:
        from playwright.async_api import async_playwright
    except ImportError:
        logger.warning("Playwright not installed in this container.")
        return None

    screenshot_bytes: Optional[bytes] = None
    page_title = ""
    body_excerpt = ""

    try:
        async with async_playwright() as p:
            browser = await p.chromium.launch(
                headless=True,
                args=[
                    "--no-sandbox",
                    "--disable-dev-shm-usage",
                    "--disable-gpu",
                    "--disable-blink-features=AutomationControlled",
                ],
            )
            try:
                context = await browser.new_context(
                    viewport={"width": 1280, "height": 800},
                    locale="zh-CN",
                    user_agent=(
                        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
                    ),
                )
                page = await context.new_page()
                page.set_default_timeout(15000)

                await page.goto(url, wait_until="domcontentloaded", timeout=15000)
                await asyncio.sleep(2.2)

                page_title = (await page.title() or "").strip()
                raw_text = await page.evaluate(
                    "() => (document.body && document.body.innerText) ? document.body.innerText.slice(0, 3000) : ''"
                )
                lower_check = (page_title + " " + raw_text[:600]).lower()
                if any(marker in lower_check for marker in BOT_WALL_MARKERS):
                    logger.info("Detected anti-bot/CAPTCHA gate on %s — skipping cleanly.", url)
                    return None

                # Scroll smoothly down slightly like a real reader to trigger lazy-loaded visuals
                await page.mouse.wheel(0, 420)
                await asyncio.sleep(1.0)

                screenshot_bytes = await page.screenshot(type="jpeg", quality=70, full_page=False)
                body_excerpt = " ".join(raw_text.split())[:1000]
            finally:
                await browser.close()
    except Exception as e:
        logger.warning("Headless browser visit failed for %s: %s", url, e)
        return None

    visual_notes = ""
    if screenshot_bytes:
        prompt = (
            f"你正在用真实浏览器浏览网页《{page_title or url}》。请结合这张网页实时截图与文字摘录，"
            "用 120~240 字客观细腻地描述你看到的页面视觉风格、配图/封面内容、核心主题与有趣细节。"
        )
        if extra_hint:
            prompt += f"\n补充信息：{extra_hint[:200]}"
        if body_excerpt:
            prompt += f"\n页面文字摘录：{body_excerpt[:600]}"

        obs = await analyze_multimodal_with_gemini(
            prompt=prompt,
            remote_image_bytes=(screenshot_bytes, "image/jpeg"),
        )
        visual_notes = (obs or "").strip()

    return {
        "title": page_title or url,
        "url": url,
        "visual_notes": visual_notes,
        "excerpt": body_excerpt,
    }
