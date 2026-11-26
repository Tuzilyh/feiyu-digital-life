import json
import re
import logging
from typing import Any, Optional
from urllib.parse import urlparse

import httpx
from bs4 import BeautifulSoup

from shared.model_router import analyze_multimodal_with_gemini
from shared.web_gate import detect_gate_in_text

logger = logging.getLogger("digital_life.media")

URL_REGEX = re.compile(r"https?://[^\s<>\"']+")
BVID_REGEX = re.compile(r"(BV[0-9A-Za-z]{10})")

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
}


def extract_first_url(text: str) -> Optional[str]:
    if not text:
        return None
    m = URL_REGEX.search(text)
    if not m:
        return None
    return m.group(0).rstrip(".,;:!?)】》」")


def _is_youtube_url(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return any(h in host for h in ("youtube.com", "youtu.be", "music.youtube.com"))


def _normalize_youtube_url(url: str) -> str:
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if "youtu.be" in host:
        vid = parsed.path.strip("/").split("/")[0]
        if vid:
            return f"https://www.youtube.com/watch?v={vid}"
    if "youtube.com" in host and parsed.path.startswith("/shorts/"):
        vid = parsed.path.split("/shorts/")[1].split("/")[0]
        if vid:
            return f"https://www.youtube.com/watch?v={vid}"
    return url


def _is_bilibili_url(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return "bilibili.com" in host or "b23.tv" in host


def _is_x_url(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return host in ("x.com", "www.x.com", "twitter.com", "www.twitter.com", "mobile.twitter.com")


async def _fetch_image_bytes(
    client: httpx.AsyncClient,
    img_url: str,
    referer: Optional[str] = None,
) -> Optional[tuple[bytes, str]]:
    if not img_url:
        return None
    try:
        if img_url.startswith("//"):
            img_url = "https:" + img_url
        elif img_url.startswith("http://"):
            img_url = "https://" + img_url[len("http://"):]
        extra_hdrs = {"Referer": referer} if referer else None
        r = await client.get(img_url, headers=extra_hdrs, timeout=8.0)
        if r.status_code == 200 and len(r.content) < 8 * 1024 * 1024:
            ct = r.headers.get("content-type", "image/jpeg").split(";")[0].strip()
            if ct.startswith("image/"):
                return r.content, ct
    except Exception:
        pass
    return None


async def _parse_bilibili_video(
    client: httpx.AsyncClient,
    url: str,
) -> tuple[Optional[dict[str, Any]], str, Optional[tuple[bytes, str]]]:
    """
    Parse Bilibili video reliably even from overseas cloud IPs where x/web-interface/view returns HTTP 412:
    1. Resolve b23.tv short URLs to full URL.
    2. Fetch https://www.bilibili.com/video/{bvid}/ HTML (returns HTTP 200) and parse window.__INITIAL_STATE__.
    3. Fallback to x/web-interface/view (only if HTTP 200 JSON) or HTML <meta> tags.
    4. Download HD cover thumbnail with Bilibili Referer for Gemini 3.8 Flash visual perception.
    """
    resolved_url = url
    if "b23.tv" in url:
        try:
            resp_r = await client.get(url)
            resolved_url = str(resp_r.url)
        except Exception as e:
            logger.warning("Failed to expand b23.tv short link %s: %s", url, e)

    m_bv = BVID_REGEX.search(resolved_url)
    if not m_bv:
        return None, "", None

    bvid = m_bv.group(1)
    canonical_url = f"https://www.bilibili.com/video/{bvid}/"
    bili_hdrs = {"Referer": "https://www.bilibili.com/"}

    title = ""
    desc = ""
    owner = ""
    pic = ""
    tname = ""
    stat: dict[str, Any] = {}
    tags: list[str] = []
    aid: Optional[int] = None

    # Strategy 1: PC video page HTML -> window.__INITIAL_STATE__ (works reliably on GCE without 412!)
    try:
        page_r = await client.get(canonical_url, headers=bili_hdrs)
        if page_r.status_code == 200 and page_r.text:
            html_text = page_r.text
            m_state = re.search(
                r"window\.__INITIAL_STATE__\s*=\s*(\{.*?\});\s*\(function",
                html_text,
                re.S,
            )
            if m_state:
                try:
                    st = json.loads(m_state.group(1))
                    vd = st.get("videoData") or {}
                    title = (vd.get("title") or "").strip()
                    desc = (vd.get("desc") or "").strip()[:360]
                    owner = ((vd.get("owner") or {}).get("name") or "").strip()
                    pic = (vd.get("pic") or "").strip()
                    tname = (vd.get("tname") or "").strip()
                    stat = vd.get("stat") or {}
                    aid = vd.get("aid")
                    tags = [
                        str(t.get("tag_name")).strip()
                        for t in (st.get("tags") or [])
                        if isinstance(t, dict) and t.get("tag_name")
                    ][:10]
                except Exception as e:
                    logger.warning("Failed parsing Bilibili __INITIAL_STATE__ for %s: %s", bvid, e)

            # Secondary HTML meta fallback if __INITIAL_STATE__ didn't populate title
            if not title:
                soup = BeautifulSoup(html_text[:120000], "html.parser")
                m_t = soup.find("meta", attrs={"itemprop": "name"}) or soup.find("meta", property="og:title")
                if m_t and m_t.get("content"):
                    title = m_t["content"].strip()
                elif soup.title and soup.title.string:
                    title = re.sub(r"_哔哩哔哩_bilibili$", "", soup.title.string.strip())
                if not desc:
                    m_d = soup.find("meta", attrs={"name": "description"}) or soup.find("meta", attrs={"itemprop": "description"})
                    if m_d and m_d.get("content"):
                        desc = m_d["content"].strip()[:360]
                if not pic:
                    m_i = soup.find("meta", attrs={"itemprop": "image"}) or soup.find("meta", property="og:image")
                    if m_i and m_i.get("content"):
                        pic = m_i["content"].strip()
    except Exception as e:
        logger.warning("Bilibili HTML fetch failed for %s: %s", bvid, e)

    # Strategy 2: Official API fallback (only if HTML yielded nothing and API returns HTTP 200 JSON)
    if not title:
        try:
            v_resp = await client.get(
                "https://api.bilibili.com/x/web-interface/view",
                params={"bvid": bvid},
                headers=bili_hdrs,
            )
            if v_resp.status_code == 200:
                vd_json = v_resp.json()
                if vd_json.get("code") == 0 and vd_json.get("data"):
                    info = vd_json["data"]
                    title = (info.get("title") or "").strip()
                    desc = (info.get("desc") or "").strip()[:360]
                    owner = ((info.get("owner") or {}).get("name") or "").strip()
                    pic = (info.get("pic") or "").strip()
                    tname = (info.get("tname") or "").strip()
                    stat = info.get("stat") or {}
                    aid = info.get("aid")
        except Exception as e:
            logger.warning("Bilibili view API fallback failed for %s: %s", bvid, e)

    if not title:
        return None, "", None

    if pic.startswith("//"):
        pic = "https:" + pic
    elif pic.startswith("http://"):
        pic = "https://" + pic[len("http://"):]

    # Best-effort top comments (silently skip on 412/non-JSON)
    hot_comments: list[str] = []
    if aid:
        try:
            c_resp = await client.get(
                "https://api.bilibili.com/x/v2/reply/main",
                params={"type": 1, "oid": aid, "mode": 3, "ps": 5},
                headers=bili_hdrs,
                timeout=6.0,
            )
            if c_resp.status_code == 200:
                cd = c_resp.json()
                for rp in (cd.get("data", {}).get("replies") or [])[:4]:
                    msg = (rp.get("content") or {}).get("message", "")
                    if msg:
                        hot_comments.append(msg[:80])
        except Exception:
            pass

    remote_img = await _fetch_image_bytes(client, pic, referer="https://www.bilibili.com/")
    link_meta = {
        "platform": "Bilibili",
        "url": canonical_url,
        "title": title,
        "author": f"UP主: {owner}" if owner else "Bilibili",
        "thumbnail": pic,
    }

    lines = [
        f"[分享的 B站视频 ({bvid})] 标题：《{title}》"
        + (f" | UP主：{owner}" if owner else "")
        + (f" | 分区：{tname}" if tname else "")
    ]
    if tags:
        lines.append(f"视频标签：{' / '.join(tags)}")
    if desc:
        lines.append(f"简介：{desc}")
    if stat:
        lines.append(
            f"播放数据：播放 {stat.get('view', 0)} · 弹幕 {stat.get('danmaku', 0)} · 点赞 {stat.get('like', 0)} · 投币 {stat.get('coin', 0)}"
        )
    if hot_comments:
        lines.append(f"评论区前排氛围：{' / '.join(hot_comments)}")

    return link_meta, "\n".join(lines), remote_img


async def perceive_url_and_attachments(
    text: str,
    local_attachments: Optional[list[dict[str, str]]] = None,
) -> tuple[Optional[dict[str, Any]], str]:
    """
    Inspect any shared URL (YouTube, Bilibili, X/Twitter, Music, Web Article) and/or uploaded files
    (images, MP3/FLAC/WAV music, MP4 videos).
    Friend-shared links are ALWAYS opened (never restricted by autonomous surfing cooldowns).
    Falls back to real Playwright headless Chromium visual browsing for JS-rendered or blocked pages.
    Returns:
      (link_meta_for_ui_card, detailed_sensory_summary_for_soul_prompt)
    """
    url = extract_first_url(text)
    link_meta: Optional[dict[str, Any]] = None
    sensory_blocks: list[str] = []
    remote_img: Optional[tuple[bytes, str]] = None
    yt_watch_url: Optional[str] = None
    needs_browser_fallback = False

    async with httpx.AsyncClient(headers=HEADERS, follow_redirects=True, timeout=12.0) as client:
        if url:
            try:
                if _is_youtube_url(url):
                    yt_watch_url = _normalize_youtube_url(url)
                    oembed = await client.get(
                        "https://www.youtube.com/oembed",
                        params={"url": yt_watch_url, "format": "json"},
                    )
                    if oembed.status_code == 200:
                        od = oembed.json()
                        link_meta = {
                            "platform": "YouTube",
                            "url": url,
                            "title": od.get("title", "YouTube 视频"),
                            "author": od.get("author_name", ""),
                            "thumbnail": od.get("thumbnail_url", ""),
                        }
                        sensory_blocks.append(
                            f"[分享的 YouTube 视频] 标题：《{link_meta['title']}》 | 频道：{link_meta['author']}"
                        )
                    else:
                        link_meta = {"platform": "YouTube", "url": url, "title": "YouTube 视频链接", "author": "", "thumbnail": ""}

                elif _is_bilibili_url(url):
                    b_meta, b_notes, b_img = await _parse_bilibili_video(client, url)
                    if b_meta:
                        link_meta = b_meta
                        if b_notes:
                            sensory_blocks.append(b_notes)
                        if b_img:
                            remote_img = b_img
                    else:
                        needs_browser_fallback = True

                elif _is_x_url(url):
                    # Use FxTwitter public JSON API for reliable text + media perception without auth
                    parsed = urlparse(url)
                    fx_url = f"https://api.fxtwitter.com{parsed.path}"
                    fx_r = await client.get(fx_url)
                    if fx_r.status_code == 200:
                        tw = (fx_r.json() or {}).get("tweet") or {}
                        author_name = (tw.get("author") or {}).get("name", "")
                        screen_name = (tw.get("author") or {}).get("screen_name", "")
                        tw_text = tw.get("text", "")
                        photos = ((tw.get("media") or {}).get("photos") or [])
                        thumb = photos[0].get("url", "") if photos else ""
                        if thumb:
                            remote_img = await _fetch_image_bytes(client, thumb)
                        link_meta = {
                            "platform": "X",
                            "url": url,
                            "title": (tw_text[:68] + "…") if len(tw_text) > 68 else (tw_text or "X 帖子"),
                            "author": f"{author_name} (@{screen_name})" if screen_name else author_name,
                            "thumbnail": thumb,
                        }
                        sensory_blocks.append(
                            f"[分享的 X/Twitter 推文] 作者：{author_name} (@{screen_name})\n正文：{tw_text}"
                        )
                    else:
                        needs_browser_fallback = True

                # Generic Webpage / Music Link Fallback if link_meta still empty
                if link_meta is None:
                    page_r = await client.get(url)
                    ct = page_r.headers.get("content-type", "")
                    if page_r.status_code == 200 and "text/html" in ct:
                        soup = BeautifulSoup(page_r.text[:150000], "html.parser")
                        og_title = soup.find("meta", property="og:title")
                        og_desc = soup.find("meta", property="og:description") or soup.find("meta", attrs={"name": "description"})
                        og_img = soup.find("meta", property="og:image")
                        og_site = soup.find("meta", property="og:site_name")

                        title = (
                            og_title["content"].strip()
                            if og_title and og_title.get("content")
                            else (soup.title.string.strip() if soup.title and soup.title.string else "")
                        )[:120]
                        desc = (og_desc["content"].strip() if og_desc and og_desc.get("content") else "")[:260]
                        thumb = og_img["content"].strip() if og_img and og_img.get("content") else ""
                        site_name = (
                            og_site["content"].strip()
                            if og_site and og_site.get("content")
                            else (urlparse(url).hostname or "网页")
                        )

                        for tag in soup(["script", "style", "nav", "footer", "header", "noscript"]):
                            tag.decompose()
                        body_excerpt = " ".join(soup.get_text(" ", strip=True).split())[:1200]

                        # Detect Cloudflare / CAPTCHA / anti-bot challenge pages before trusting static HTML
                        gate_hit = detect_gate_in_text(title=title, body_text=f"{desc}\n{body_excerpt}")
                        if gate_hit:
                            logger.info("Static HTML hit verification gate (%s) for %s", gate_hit, url)
                            needs_browser_fallback = False
                        elif title or len(body_excerpt) >= 80:
                            if thumb:
                                remote_img = await _fetch_image_bytes(client, thumb, referer=url)
                            link_meta = {
                                "platform": site_name,
                                "url": url,
                                "title": title or url,
                                "author": urlparse(url).hostname or "",
                                "thumbnail": thumb,
                            }
                            sensory_blocks.append(
                                f"[分享的网页/音乐链接 ({site_name})] 标题：《{title or url}》\n"
                                + (f"摘要：{desc}\n" if desc else "")
                                + (f"正文节选：{body_excerpt}" if body_excerpt else "")
                            )
                            # If it looks like a sparse JS SPA shell, also visually inspect via Playwright!
                            if len(body_excerpt) < 100 and not desc:
                                needs_browser_fallback = True
                        else:
                            needs_browser_fallback = True
                    else:
                        if page_r.status_code in (401, 403, 429, 503):
                            logger.info("Static HTTP returned %s for %s — skipping browser fallback.", page_r.status_code, url)
                            needs_browser_fallback = False
                        else:
                            needs_browser_fallback = True
            except Exception as e:
                logger.warning("URL metadata extraction failed for %s: %s", url, e)
                needs_browser_fallback = True

    # Real Headless Chromium Fallback for JS-rendered / dynamically loaded friend-shared links
    if url and needs_browser_fallback and not yt_watch_url:
        try:
            from life_worker.browser_surfer import browse_url_visually

            vis = await browse_url_visually(url, extra_hint=f"朋友分享的链接，附言：{text[:120]}")
            if vis and vis.get("ok") and not vis.get("blocked") and (vis.get("visual_notes") or vis.get("excerpt")):
                if link_meta is None or link_meta.get("title") == url:
                    link_meta = {
                        "platform": urlparse(url).hostname or "网页",
                        "url": url,
                        "title": (vis.get("title") or url)[:120],
                        "author": urlparse(url).hostname or "",
                        "thumbnail": (link_meta or {}).get("thumbnail", ""),
                    }
                vis_lines = [f"[用浏览器点开链接后实际看到的内容] 标题：《{vis.get('title') or url}》"]
                if vis.get("visual_notes"):
                    vis_lines.append(f"画面与内容观感：{vis['visual_notes']}")
                if vis.get("excerpt"):
                    vis_lines.append(f"页面文字摘录：{vis['excerpt'][:700]}")
                sensory_blocks.append("\n".join(vis_lines))
        except Exception as e:
            logger.warning("Playwright visual fallback failed for %s: %s", url, e)

    if url and link_meta is None:
        link_meta = {"platform": urlparse(url).hostname or "链接", "url": url, "title": url, "author": "", "thumbnail": ""}

    # Invoke Gemini Multimodal Sensory Cortex if there is a YouTube video, local media file, or cover/tweet image!
    has_mm_target = bool(yt_watch_url or local_attachments or remote_img)
    if has_mm_target:
        mm_prompt = (
            "请仔细观看/聆听这份媒体内容（包含画面分镜、色彩氛围、背景音乐曲风、乐器、人声情绪、歌词或亮点细节），"
            "用 150~300 字写出具体真实的感官细节笔记，不要空泛套话。"
        )
        if text:
            mm_prompt += f"\n（分享者附言：{text[:200]}）"

        mm_observation = await analyze_multimodal_with_gemini(
            prompt=mm_prompt,
            youtube_url=yt_watch_url,
            local_files=local_attachments,
            remote_image_bytes=remote_img,
        )
        if mm_observation:
            sensory_blocks.append(f"[你亲眼看到/亲耳听到的多模态感官细节]：\n{mm_observation.strip()}")
    elif local_attachments:
        names = [a.get("original_name", "文件") for a in local_attachments]
        sensory_blocks.append(f"[对方发送了附件：{', '.join(names)}]")

    return link_meta, "\n\n".join(sensory_blocks)
