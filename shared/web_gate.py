"""Pre-flight & Post-render Web Content Gatekeeper.

Detects CAPTCHAs, Cloudflare/WAF browser checks, anti-bot challenges, login walls,
HTTP error pages, and empty/unreadable shells BEFORE showing content to the Soul.
Never attempts to solve or bypass any verification gate — simply identifies and skips cleanly.
"""
import logging
import re
from typing import Any, Optional

import httpx

logger = logging.getLogger("digital_life.web_gate")

GATE_TEXT_MARKERS = (
    # Cloudflare / Turnstile / WAF / PoW challenges
    "checking your browser",
    "checking if the site connection is secure",
    "just a moment",
    "attention required! | cloudflare",
    "verify you are human",
    "i am human",
    "are you a robot",
    "are you human",
    "making sure you're not a bot",
    "please wait while we verify",
    "please verify you are a human",
    "enable javascript and cookies to continue",
    "ddos protection by",
    "cloudflare ray id",
    "ray id:",
    "turnstile",
    "anubis",
    "proof-of-work",
    "pardon our interruption",
    "bot verification",
    "human verification",
    "security check to access",
    "complete the security check",
    "why have i been blocked",
    "sorry, you have been blocked",
    "access denied",
    "access to this page has been denied",
    "request unsuccessful. incapsula",
    "perimeterx",
    "datadome",
    "geetest",
    "recaptcha",
    "hcaptcha",
    "arkose",
    # Chinese anti-bot / verification / hard login walls
    "人机验证",
    "安全验证",
    "安全校验",
    "访问受限",
    "请完成验证",
    "请拖动滑块",
    "点击验证",
    "行为验证",
    "检测到异常流量",
    "您的访问过于频繁",
    "正在检查您的浏览器",
    "浏览器安全检查",
    "请开启 javascript",
)

GATE_TITLE_MARKERS = (
    "just a moment",
    "checking your browser",
    "attention required",
    "access denied",
    "403 forbidden",
    "404 not found",
    "502 bad gateway",
    "503 service",
    "security check",
    "robot check",
    "verify your identity",
    "captcha",
    "are you a robot",
    "human verification",
    "pardon our interruption",
    "one more step",
    "please wait",
    "ddos-guard",
    "安全验证",
    "人机验证",
    "访问受限",
)

GATE_DOM_SELECTORS = (
    'iframe[src*="challenges.cloudflare.com"]',
    'iframe[src*="recaptcha"]',
    'iframe[src*="hcaptcha"]',
    'iframe[src*="captcha"]',
    "#challenge-running",
    "#cf-challenge-running",
    "#challenge-stage",
    ".cf-turnstile",
    "#anubis_version",
    "#px-captcha",
)

VISUAL_GATE_MARKERS = (
    "cloudflare",
    "i am human",
    "verify you are human",
    "checking your browser",
    "just a moment",
    "captcha",
    "recaptcha",
    "hcaptcha",
    "turnstile",
    "人机验证",
    "安全验证",
    "浏览器验证",
    "滑块验证",
    "反爬",
    "access denied",
    "403 forbidden",
)

PREFLIGHT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
}


def detect_gate_in_text(title: str = "", body_text: str = "") -> Optional[str]:
    """Return a short reason if title or body indicates an anti-bot/verification/error gate."""
    t_low = (title or "").strip().lower()
    b_low = (body_text or "")[:2500].lower()

    for m in GATE_TITLE_MARKERS:
        if m in t_low:
            return f"title_gate:{m}"

    combined = f"{t_low}\n{b_low}"
    # Strong challenge phrases anywhere in first 2500 chars (especially when body is short/challenge-like)
    for m in GATE_TEXT_MARKERS:
        if m in combined:
            # Avoid false positives on long real tech articles that merely discuss "cloudflare" or "anubis"
            if m in ("anubis", "turnstile", "recaptcha", "hcaptcha", "geetest", "datadome", "perimeterx", "arkose", "proof-of-work"):
                if len(body_text or "") > 1800:
                    continue
            return f"text_gate:{m}"

    return None


def detect_gate_in_visual_summary(visual_notes: str = "") -> Optional[str]:
    """Secondary safety check on Gemini's visual description of a webpage screenshot."""
    low = (visual_notes or "").lower()
    if not low:
        return None
    hits = [m for m in VISUAL_GATE_MARKERS if m in low]
    # Trigger if explicit verification phrasing appears in screenshot description
    strong = (
        "人机验证", "安全验证", "浏览器验证", "滑块验证",
        "checking your browser", "verify you are human", "i am human",
        "just a moment", "access denied", "403 forbidden",
    )
    if any(s in low for s in strong) or len(hits) >= 2:
        return f"visual_gate:{','.join(hits[:3])}"
    return None


async def preflight_check_url(url: str, timeout: float = 8.0) -> dict[str, Any]:
    """
    Lightweight HTTP pre-check BEFORE launching headless Chromium or showing a URL to the Soul.
    Returns:
      {"ok": True, "status": 200, "final_url": ..., "title": ..., "is_html": True}
      or
      {"ok": False, "reason": "...", "status": ...}
    """
    if not url or not url.startswith(("http://", "https://")):
        return {"ok": False, "reason": "invalid_url", "status": 0}

    try:
        async with httpx.AsyncClient(
            headers=PREFLIGHT_HEADERS,
            follow_redirects=True,
            timeout=timeout,
        ) as client:
            async with client.stream("GET", url) as resp:
                status = resp.status_code
                hdrs = {k.lower(): v.lower() for k, v in resp.headers.items()}
                ct = hdrs.get("content-type", "")

                # 1. Explicit challenge headers (Cloudflare / DataDome / etc.)
                if hdrs.get("cf-mitigated") == "challenge":
                    return {"ok": False, "reason": "header_cf_challenge", "status": status}
                if "x-datadome" in hdrs and status >= 400:
                    return {"ok": False, "reason": "header_datadome_block", "status": status}

                # 2. HTTP error / challenge status codes (401/403/404/429/451/5xx)
                if status >= 400:
                    return {"ok": False, "reason": f"http_{status}", "status": status}

                # 3. Non-HTML binary downloads (PDF/ZIP/etc.) aren't readable web articles
                if ct and not any(t in ct for t in ("text/html", "application/xhtml", "text/plain")):
                    return {"ok": False, "reason": f"non_html:{ct.split(';')[0]}", "status": status}

                # Read only first ~48KB to check <title> and early challenge markers quickly
                chunks = []
                total = 0
                async for chunk in resp.aiter_bytes():
                    chunks.append(chunk)
                    total += len(chunk)
                    if total >= 49152:
                        break
                raw_html = b"".join(chunks).decode("utf-8", errors="ignore")

                m_title = re.search(r"<title[^>]*>(.*?)</title>", raw_html, re.I | re.S)
                title = re.sub(r"\s+", " ", m_title.group(1)).strip() if m_title else ""

                # Strip tags quickly for marker check
                plain_head = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", raw_html, flags=re.I | re.S)
                plain_head = re.sub(r"<[^>]+>", " ", plain_head)
                plain_head = " ".join(plain_head.split())[:2000]

                gate_reason = detect_gate_in_text(title=title, body_text=plain_head)
                if gate_reason:
                    return {"ok": False, "reason": gate_reason, "status": status, "title": title}

                return {
                    "ok": True,
                    "status": status,
                    "final_url": str(resp.url),
                    "title": title,
                    "is_html": True,
                }
    except Exception as e:
        logger.info("Preflight HTTP check failed for %s: %s", url, e)
        return {"ok": False, "reason": f"network_err:{type(e).__name__}", "status": 0}
