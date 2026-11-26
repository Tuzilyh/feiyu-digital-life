"""On-demand Headless Chromium Browser Surfing Engine (Playwright).
Launches Chromium only for the duration of a single page visit and closes immediately to keep idle RAM ~0MB.
Pre-checks and post-checks for CAPTCHAs, Cloudflare/WAF challenges, HTTP errors, and unreadable shells —
never attempts to bypass verification gates; cleanly marks blocked and skips.
"""
import asyncio
import logging
from typing import Any, Optional

from shared.model_router import analyze_multimodal_with_gemini
from shared.web_gate import (
    GATE_DOM_SELECTORS,
    detect_gate_in_text,
    detect_gate_in_visual_summary,
    preflight_check_url,
)

logger = logging.getLogger("digital_life.browser_surfer")

MIN_READABLE_CHARS = 100


async def browse_url_visually(
    url: str,
    extra_hint: str = "",
    skip_preflight: bool = False,
) -> dict[str, Any]:
    """
    1. Runs lightweight HTTP preflight check BEFORE launching Chromium (skips 403/503/Cloudflare immediately).
    2. Opens URL in headless Chromium, checks HTTP response status, rendered title/text, and challenge DOM selectors.
    3. Ensures substantive readable content exists before taking screenshot and invoking Gemini 3.8 Flash vision.
    4. Secondary check on Gemini's visual summary to catch visual-only CAPTCHA walls.

    Returns:
      {"ok": True, "blocked": False, "title": ..., "url": ..., "visual_notes": ..., "excerpt": ...}
      or
      {"ok": False, "blocked": True, "reason": ..., "url": ...}
    """
    if not skip_preflight:
        pre = await preflight_check_url(url)
        if not pre.get("ok"):
            reason = pre.get("reason") or "preflight_blocked"
            logger.info("Preflight gate skipped %s (%s)", url, reason)
            return {"ok": False, "blocked": True, "reason": reason, "url": url}

    try:
        from playwright.async_api import async_playwright
    except ImportError:
        logger.warning("Playwright not installed in this container.")
        return {"ok": False, "blocked": False, "reason": "playwright_missing", "url": url}

    screenshot_bytes: Optional[bytes] = None
    page_title = ""
    body_excerpt = ""
    has_media_visuals = False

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

                nav_resp = await page.goto(url, wait_until="domcontentloaded", timeout=15000)
                if nav_resp is not None and nav_resp.status >= 400:
                    logger.info("Playwright got HTTP %s on %s — skipping.", nav_resp.status, url)
                    return {"ok": False, "blocked": True, "reason": f"browser_http_{nav_resp.status}", "url": url}

                await asyncio.sleep(2.2)

                page_title = (await page.title() or "").strip()
                raw_text = await page.evaluate(
                    "() => (document.body && document.body.innerText) ? document.body.innerText.slice(0, 4000) : ''"
                )

                # Check DOM challenge selectors (Cloudflare / Turnstile / reCAPTCHA / hCaptcha / Anubis)
                dom_gate = await page.evaluate(
                    """(selectors) => {
                        for (const sel of selectors) {
                            if (document.querySelector(sel)) return sel;
                        }
                        return null;
                    }""",
                    list(GATE_DOM_SELECTORS),
                )
                if dom_gate:
                    logger.info("Detected challenge DOM selector (%s) on %s — skipping.", dom_gate, url)
                    return {"ok": False, "blocked": True, "reason": f"dom_gate:{dom_gate}", "url": url}

                # Check rendered title & body text for anti-bot/verification gates
                text_gate = detect_gate_in_text(title=page_title, body_text=raw_text)
                if text_gate:
                    logger.info("Detected challenge text (%s) on %s — skipping.", text_gate, url)
                    return {"ok": False, "blocked": True, "reason": text_gate, "url": url}

                body_excerpt = " ".join((raw_text or "").split())[:1000]

                # Check whether page has real images/canvas (e.g. art gallery / interactive demo)
                has_media_visuals = await page.evaluate(
                    """() => {
                        const imgs = Array.from(document.querySelectorAll('img')).filter(
                            img => img.complete && img.naturalWidth >= 200 && img.naturalHeight >= 150
                        );
                        const canvases = Array.from(document.querySelectorAll('canvas, video')).filter(
                            el => el.clientWidth >= 240 && el.clientHeight >= 160
                        );
                        return (imgs.length > 0 || canvases.length > 0);
                    }"""
                )

                if len(body_excerpt) < MIN_READABLE_CHARS and not has_media_visuals:
                    logger.info("Page %s has insufficient readable content (%d chars, no visuals) — skipping.", url, len(body_excerpt))
                    return {"ok": False, "blocked": True, "reason": "empty_or_unreadable", "url": url}

                # Scroll smoothly down slightly like a real reader to trigger lazy-loaded visuals
                await page.mouse.wheel(0, 420)
                await asyncio.sleep(1.0)

                # Re-check title/text after brief scroll in case delayed JS redirect hit a challenge wall
                post_title = (await page.title() or "").strip()
                post_text = await page.evaluate(
                    "() => (document.body && document.body.innerText) ? document.body.innerText.slice(0, 1500) : ''"
                )
                post_gate = detect_gate_in_text(title=post_title, body_text=post_text)
                if post_gate:
                    logger.info("Detected delayed challenge (%s) on %s — skipping.", post_gate, url)
                    return {"ok": False, "blocked": True, "reason": f"delayed_{post_gate}", "url": url}

                screenshot_bytes = await page.screenshot(type="jpeg", quality=70, full_page=False)
            finally:
                await browser.close()
    except Exception as e:
        logger.warning("Headless browser visit failed for %s: %s", url, e)
        return {"ok": False, "blocked": True, "reason": f"browser_err:{type(e).__name__}", "url": url}

    visual_notes = ""
    if screenshot_bytes:
        prompt = (
            f"你正在用真实浏览器浏览网页《{page_title or url}》。请结合这张网页实时截图与文字摘录，"
            "先判断页面是否为正常实质内容；若是人机验证/Cloudflare等待页/403拦截页，请在开头明确写出“人机验证拦截页”。"
            "若为正常内容，用 120~240 字客观细腻地描述你看到的页面视觉风格、配图/封面内容、核心主题与有趣细节。"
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

        # Secondary guard: if visual model saw a CAPTCHA / Cloudflare challenge screen, abort cleanly!
        v_gate = detect_gate_in_visual_summary(visual_notes)
        if v_gate:
            logger.info("Visual model detected challenge page (%s) on %s — discarding.", v_gate, url)
            return {"ok": False, "blocked": True, "reason": v_gate, "url": url}

    return {
        "ok": True,
        "blocked": False,
        "title": page_title or url,
        "url": url,
        "visual_notes": visual_notes,
        "excerpt": body_excerpt,
    }
