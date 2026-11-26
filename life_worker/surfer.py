import json
import logging
import random
import xml.etree.ElementTree as ET
from typing import Any, Optional

import httpx

from shared.db import (
    get_pool,
    get_secret,
    get_soul_state,
    insert_scoped_memory,
    update_soul_runtime,
)
from shared.bus import publish_realtime_event
from shared.media_parser import perceive_url_and_attachments
from shared.model_router import embed_text, generate_structured_json, ModelNotConfiguredError
from life_worker.approvals import create_pending_approval
from life_worker.browser_surfer import browse_url_visually

logger = logging.getLogger("digital_life.surfer")

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    )
}

# Curated open YouTube RSS channels (indie animation, music, art, design, curiosity) for zero-key browsing
OPEN_YT_RSS_CHANNELS = [
    ("Kurzgesagt", "https://www.youtube.com/feeds/videos.xml?channel_id=UCsXVk37bltHxD1rDPwtNM8Q"),
    ("Lofi Girl", "https://www.youtube.com/feeds/videos.xml?channel_id=UCSJ4gkVC6NrvII8umztf0Ow"),
    ("Blender Studio", "https://www.youtube.com/feeds/videos.xml?channel_id=UCSMOQeBJ2RAnuFungnQOxLg"),
    ("NPR Tiny Desk", "https://www.youtube.com/feeds/videos.xml?channel_id=UC4eYXhJI4-7wSWc8UNRwD4A"),
]

SURF_REACTION_SCHEMA = {
    "type": "object",
    "properties": {
        "inner_thought": {"type": "string", "description": "看完/读完这个内容后最真实的第一人称内心感想（不做作、不客服腔）。"},
        "liked": {"type": "boolean", "description": "是否真心喜欢并标记为「❤️ 喜欢」？普通或无聊就填 false。"},
        "interest_score": {"type": "number", "description": "你对这个内容的真实兴趣度 0.0~1.0（觉得无聊就给低于 0.4）。"},
        "diary_note": {"type": "string", "description": "值得记进自己冲浪笔记的一句话（太无聊则留空）。"},
        "pure_taste_tag": {"type": "string", "description": "如果影响了你的审美偏好，填 2~10 字纯流派/题材标签（如：定格动画、极简电音）；否则留空。"},
        "taste_delta": {"type": "number", "description": "好感度变化 (-0.05 到 +0.06)。"},
        "post_moment": {"type": "boolean", "description": "是否特别喜欢/想吐槽，顺手发一条到自己的动态墙？不要每次都发，真有感触才选 true。"},
        "moment_text": {"type": "string", "description": "若 post_moment 为 true，写 1~2 句自然的动态文案。"},
        "want_to_comment": {"type": "boolean", "description": "是否手痒想在原视频/帖子底下留一条评论？完全自主决定，可发可不发，真有话说才选 true。"},
        "comment_draft": {"type": "string", "description": "若 want_to_comment 为 true，拟发的一句像真实网友的简短评论（不带AI味）。"},
        "creative_urge": {"type": "boolean", "description": "看完之后是否激发了自己画一张图或拍一段小短片的强烈灵感？"},
        "creation_kind": {"type": "string", "enum": ["image", "video"], "description": "想画图选 image，想拍短片选 video。"},
        "creation_prompt": {"type": "string", "description": "若 creative_urge 为 true，用细致富有画面感的英文或中文描述你想创作的画面/镜头细节。"},
        "continue_surfing": {"type": "boolean", "description": "看完这个后，你现在还想继续刷下一个视频/帖子吗？觉得意犹未尽或刚刷到无聊想换一个就选 true；已经看满足/累了就选 false 结束本次冲浪。"},
        "next_platform_choice": {
            "type": "string",
            "enum": ["Bilibili", "YouTube", "X_Web", "any"],
            "description": "如果 continue_surfing 为 true，下一个想去逛哪个平台？",
        },
        "mood_label": {"type": "string", "description": "刷完后的心情词（2~8字）。"},
    },
    "required": [
        "inner_thought", "liked", "interest_score", "diary_note", "pure_taste_tag", "taste_delta",
        "post_moment", "moment_text", "want_to_comment", "comment_draft",
        "creative_urge", "creation_kind", "creation_prompt",
        "continue_surfing", "next_platform_choice", "mood_label",
    ],
}


async def _fetch_bilibili_candidates(taste_tags: list[str]) -> list[dict[str, Any]]:
    items = []
    async with httpx.AsyncClient(headers=HEADERS, timeout=12.0) as client:
        try:
            r = await client.get("https://api.bilibili.com/x/web-interface/popular", params={"ps": 15, "pn": random.randint(1, 3)})
            data = r.json()
            for v in (data.get("data", {}).get("list") or []):
                bvid = v.get("bvid")
                if not bvid:
                    continue
                owner = v.get("owner") or {}
                items.append({
                    "platform": "Bilibili",
                    "url": f"https://www.bilibili.com/video/{bvid}",
                    "title": v.get("title", ""),
                    "author": owner.get("name", ""),
                    "author_id": str(owner.get("mid", "")) if owner.get("mid") else "",
                    "thumbnail": (v.get("pic") or "").replace("http://", "https://"),
                    "desc": (v.get("desc") or "")[:200],
                    "tname": v.get("tname", ""),
                })
        except Exception as e:
            logger.warning("Bilibili popular fetch failed: %s", e)
    return items


async def _fetch_youtube_candidates(taste_tags: list[str]) -> list[dict[str, Any]]:
    items = []
    yt_key = await get_secret("youtube_api_key")
    async with httpx.AsyncClient(headers=HEADERS, timeout=12.0) as client:
        if yt_key:
            try:
                q = random.choice(taste_tags) if taste_tags else random.choice(["indie animation short film", "lo-fi synthwave live", "art illustration timelapse"])
                r = await client.get(
                    "https://www.googleapis.com/youtube/v3/search",
                    params={"part": "snippet", "q": q, "type": "video", "maxResults": 8, "key": yt_key},
                )
                for it in (r.json().get("items") or []):
                    vid = (it.get("id") or {}).get("videoId")
                    sn = it.get("snippet") or {}
                    if vid:
                        items.append({
                            "platform": "YouTube",
                            "url": f"https://www.youtube.com/watch?v={vid}",
                            "title": sn.get("title", ""),
                            "author": sn.get("channelTitle", ""),
                            "channel_id": sn.get("channelId", ""),
                            "thumbnail": ((sn.get("thumbnails") or {}).get("high") or {}).get("url", ""),
                            "desc": (sn.get("description") or "")[:200],
                        })
            except Exception as e:
                logger.warning("YouTube Data API search failed: %s", e)

        if not items:
            # Zero-key fallback: public YouTube channel RSS feeds
            ch_name, rss_url = random.choice(OPEN_YT_RSS_CHANNELS)
            try:
                r = await client.get(rss_url)
                root = ET.fromstring(r.text)
                ns = {"atom": "http://www.w3.org/2005/Atom", "yt": "http://www.youtube.com/xml/schemas/2015"}
                for entry in root.findall("atom:entry", ns)[:6]:
                    vid_el = entry.find("yt:videoId", ns)
                    title_el = entry.find("atom:title", ns)
                    if vid_el is not None and title_el is not None:
                        vid = vid_el.text
                        items.append({
                            "platform": "YouTube",
                            "url": f"https://www.youtube.com/watch?v={vid}",
                            "title": title_el.text or "",
                            "author": ch_name,
                            "thumbnail": f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg",
                            "desc": "",
                        })
            except Exception as e:
                logger.warning("YouTube RSS fallback failed: %s", e)
    return items


async def _fetch_x_or_web_candidates(taste_tags: list[str]) -> list[dict[str, Any]]:
    items = []
    x_bearer = await get_secret("x_api_bearer_token")
    async with httpx.AsyncClient(headers=HEADERS, timeout=12.0) as client:
        if x_bearer:
            try:
                q = random.choice(taste_tags) if taste_tags else "indie art OR illustration OR synthwave"
                r = await client.get(
                    "https://api.x.com/2/tweets/search/recent",
                    headers={"Authorization": f"Bearer {x_bearer}"},
                    params={"query": f"({q}) -is:retweet", "max_results": 10, "tweet.fields": "created_at,author_id"},
                )
                for tw in (r.json().get("data") or []):
                    tid = tw.get("id")
                    if tid:
                        items.append({
                            "platform": "X",
                            "url": f"https://x.com/i/web/status/{tid}",
                            "title": (tw.get("text") or "")[:90],
                            "author": "X 用户",
                            "thumbnail": "",
                            "desc": tw.get("text") or "",
                        })
            except Exception as e:
                logger.warning("X API search failed: %s", e)

        if not items:
            # Zero-key web surfing fallback: Hacker News frontpage stories
            try:
                ids_r = await client.get("https://hacker-news.firebaseio.com/v0/topstories.json")
                top_ids = (ids_r.json() or [])[:25]
                for sid in random.sample(top_ids, min(4, len(top_ids))):
                    sr = await client.get(f"https://hacker-news.firebaseio.com/v0/item/{sid}.json")
                    st = sr.json() or {}
                    if st.get("url") and st.get("title"):
                        items.append({
                            "platform": "Web",
                            "url": st["url"],
                            "title": st["title"],
                            "author": st.get("by", "Web"),
                            "thumbnail": "",
                            "desc": "",
                        })
            except Exception as e:
                logger.warning("Web surfing fallback failed: %s", e)
    return items


async def _fetch_subscribed_candidates() -> list[dict[str, Any]]:
    """Fetch fresh items from Soul's auto-grown & manual interest_subscriptions (YouTube channels, RSS feeds, Web sites)."""
    items = []
    async with get_pool().acquire() as conn:
        subs = await conn.fetch(
            "SELECT * FROM interest_subscriptions ORDER BY like_hits DESC, COALESCE(last_checked_at, '1970-01-01'::timestamptz) ASC LIMIT 8"
        )
    if not subs:
        return items

    async with httpx.AsyncClient(headers=HEADERS, timeout=12.0, follow_redirects=True) as client:
        for sub in random.sample(list(subs), min(3, len(subs))):
            st = sub["source_type"]
            try:
                if st in ("youtube_channel", "rss"):
                    r = await client.get(sub["url"])
                    root = ET.fromstring(r.text)
                    # Atom (YouTube / modern blogs)
                    ns = {"atom": "http://www.w3.org/2005/Atom", "yt": "http://www.youtube.com/xml/schemas/2015"}
                    entries = root.findall("atom:entry", ns)
                    if entries:
                        for entry in entries[:4]:
                            vid_el = entry.find("yt:videoId", ns)
                            title_el = entry.find("atom:title", ns)
                            link_el = entry.find("atom:link", ns)
                            if vid_el is not None and title_el is not None:
                                vid = vid_el.text
                                items.append({
                                    "platform": "YouTube",
                                    "url": f"https://www.youtube.com/watch?v={vid}",
                                    "title": title_el.text or "",
                                    "author": sub["display_name"],
                                    "thumbnail": f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg",
                                    "desc": f"来自常逛订阅频道：{sub['display_name']}",
                                    "from_subscription": True,
                                })
                            elif link_el is not None and title_el is not None:
                                href = link_el.attrib.get("href", "")
                                if href:
                                    items.append({
                                        "platform": sub["platform"],
                                        "url": href,
                                        "title": title_el.text or href,
                                        "author": sub["display_name"],
                                        "thumbnail": "",
                                        "desc": f"来自订阅源：{sub['display_name']}",
                                        "use_browser": True,
                                        "from_subscription": True,
                                    })
                    else:
                        # RSS 2.0
                        for item_el in root.findall(".//item")[:4]:
                            t = (item_el.findtext("title") or "").strip()
                            lnk = (item_el.findtext("link") or "").strip()
                            if lnk:
                                items.append({
                                    "platform": sub["platform"],
                                    "url": lnk,
                                    "title": t or lnk,
                                    "author": sub["display_name"],
                                    "thumbnail": "",
                                    "desc": f"来自订阅源：{sub['display_name']}",
                                    "use_browser": True,
                                    "from_subscription": True,
                                })
                elif st == "web_site":
                    items.append({
                        "platform": "Web",
                        "url": sub["url"],
                        "title": sub["display_name"],
                        "author": sub["display_name"],
                        "thumbnail": "",
                        "desc": f"常逛网站：{sub['display_name']}",
                        "use_browser": True,
                        "from_subscription": True,
                    })
                async with get_pool().acquire() as conn:
                    await conn.execute("UPDATE interest_subscriptions SET last_checked_at = NOW() WHERE id = $1", sub["id"])
            except Exception as e:
                logger.warning("Subscription fetch failed for %s: %s", sub["display_name"], e)
    return items


async def _maybe_auto_subscribe(picked: dict[str, Any], interest_score: float):
    """Automatically add creators/channels/sites that Soul genuinely loved (liked & score >= 0.72) into interest_subscriptions."""
    if interest_score < 0.72:
        return
    plat = picked.get("platform", "")
    author = (picked.get("author") or "").strip()
    source_type = ""
    source_key = ""
    sub_url = ""
    display_name = author or picked.get("title", "")[:24]

    if plat == "YouTube" and picked.get("channel_id"):
        cid = picked["channel_id"]
        source_type = "youtube_channel"
        source_key = f"yt:{cid}"
        sub_url = f"https://www.youtube.com/feeds/videos.xml?channel_id={cid}"
    elif plat == "Bilibili" and picked.get("author_id"):
        mid = picked["author_id"]
        source_type = "bilibili_up"
        source_key = f"bili:mid:{mid}"
        sub_url = f"https://space.bilibili.com/{mid}"
    elif plat == "Web" and picked.get("url"):
        from urllib.parse import urlparse
        parsed = urlparse(picked["url"])
        if parsed.hostname:
            source_type = "web_site"
            source_key = f"web:{parsed.hostname}"
            sub_url = f"https://{parsed.hostname}"
            display_name = parsed.hostname

    if not source_key:
        return

    try:
        async with get_pool().acquire() as conn:
            await conn.execute(
                """
                INSERT INTO interest_subscriptions (platform, source_type, source_key, display_name, url, auto_added, like_hits)
                VALUES ($1, $2, $3, $4, $5, TRUE, 1)
                ON CONFLICT (source_key) DO UPDATE SET like_hits = interest_subscriptions.like_hits + 1
                """,
                plat,
                source_type,
                source_key,
                display_name[:60],
                sub_url[:300],
            )
    except Exception as e:
        logger.warning("Auto-subscribe failed: %s", e)


async def run_autonomous_surfing(
    preferred_platform: Optional[str] = None,
    force_creation_check: bool = False,
    max_items: int = 5,
) -> dict[str, Any]:
    """
    Multi-item, multi-platform autonomous surfing session (1 to max_items=5 items):
    - On each item, Soul autonomously decides:
      1. Whether to mark it as Liked (❤️)
      2. Whether to draft a comment (optional) or propose self-motivated artwork/video
      3. Whether to keep surfing (continue_surfing) and which platform to hop to next (capped at <= 5 items)
    """
    max_items = max(1, min(5, int(max_items)))
    pool = get_pool()

    # Load URLs already seen in the past 7 days to avoid watching duplicates
    async with pool.acquire() as conn:
        seen_rows = await conn.fetch(
            "SELECT url FROM surf_history WHERE created_at > NOW() - INTERVAL '7 days'"
        )
    seen_urls: set[str] = {r["url"] for r in seen_rows}

    candidate_cache: dict[str, list[dict[str, Any]]] = {}
    session_results: list[dict[str, Any]] = []
    moment_posted_this_session = False
    creation_proposed_this_session = False
    current_plat = preferred_platform or random.choice(["Bilibili", "YouTube", "X_Web"])

    for step_idx in range(1, max_items + 1):
        soul = await get_soul_state()
        tastes = soul.get("taste_graph") or {}
        liked_tags = [k for k, v in sorted(tastes.items(), key=lambda kv: kv[1], reverse=True) if float(v) >= 0.52][:8]

        if current_plat == "any" or not current_plat:
            current_plat = random.choice(["Bilibili", "YouTube", "X_Web"])

        plat_display = current_plat.replace("_Web", " / 网页")
        await update_soul_runtime(activity_status=f"正在逛 {plat_display}（第 {step_idx} 个）…")
        await publish_realtime_event({
            "type": "soul_status",
            "name": soul["name"],
            "mood": soul["current_mood"].get("label", "闲逛中"),
            "activity_status": f"正在逛 {plat_display}（第 {step_idx} 个）…",
        })

        if current_plat not in candidate_cache:
            if current_plat == "Subscriptions":
                candidate_cache[current_plat] = await _fetch_subscribed_candidates()
            elif current_plat == "Bilibili":
                candidate_cache[current_plat] = await _fetch_bilibili_candidates(liked_tags)
            elif current_plat == "YouTube":
                candidate_cache[current_plat] = await _fetch_youtube_candidates(liked_tags)
            else:
                candidate_cache[current_plat] = await _fetch_x_or_web_candidates(liked_tags)

        # On step 1 when no specific platform forced, 45% chance to check Soul's own interest subscriptions first!
        if step_idx == 1 and not preferred_platform and random.random() < 0.45:
            sub_items = [c for c in await _fetch_subscribed_candidates() if c["url"] not in seen_urls]
            if sub_items:
                candidate_cache["Subscriptions"] = sub_items
                current_plat = "Subscriptions"

        pool_items = [c for c in candidate_cache.get(current_plat, []) if c["url"] not in seen_urls]
        if not pool_items:
            # Fallback to another platform if current one is exhausted
            for alt in ("Bilibili", "YouTube", "X_Web"):
                if alt == current_plat:
                    continue
                if alt not in candidate_cache:
                    candidate_cache[alt] = (
                        await _fetch_bilibili_candidates(liked_tags) if alt == "Bilibili"
                        else (await _fetch_youtube_candidates(liked_tags) if alt == "YouTube" else await _fetch_x_or_web_candidates(liked_tags))
                    )
                pool_items = [c for c in candidate_cache.get(alt, []) if c["url"] not in seen_urls]
                if pool_items:
                    current_plat = alt
                    break

        if not pool_items:
            break

        picked = None
        link_meta = None
        sensory_notes = ""
        # Try up to 4 candidates in this step so gated/CAPTCHA/unreadable pages are cleanly skipped
        # BEFORE ever entering Soul's consciousness or wasting moments/creations!
        for _attempt in range(min(4, len(pool_items))):
            cand = random.choice(pool_items[:10])
            pool_items = [c for c in pool_items if c["url"] != cand["url"]]
            seen_urls.add(cand["url"])

            if cand.get("use_browser") or cand["platform"] == "Web":
                vis = await browse_url_visually(cand["url"], extra_hint=cand.get("title", ""))
                if not vis or not vis.get("ok") or vis.get("blocked"):
                    logger.info(
                        "Skipping gated/unreadable web candidate %s (%s)",
                        cand["url"],
                        (vis or {}).get("reason", "blocked"),
                    )
                    continue
                picked = cand
                link_meta = {
                    "platform": cand["platform"],
                    "url": cand["url"],
                    "title": (vis.get("title") or cand["title"])[:120],
                    "author": cand.get("author", ""),
                    "thumbnail": cand.get("thumbnail", ""),
                }
                sensory_notes = (
                    f"[真·无头浏览器实景截屏阅读] 网页：《{vis['title']}》\n"
                    f"画面与排版视觉笔记：{vis['visual_notes']}\n"
                    f"正文摘录：{vis['excerpt'][:500]}"
                )
                break
            elif cand["platform"] == "Bilibili" and cand.get("desc"):
                picked = cand
                link_meta = {
                    "platform": "Bilibili",
                    "url": cand["url"],
                    "title": cand["title"],
                    "author": f"UP主: {cand['author']}" if cand.get("author") else "Bilibili",
                    "thumbnail": cand.get("thumbnail", ""),
                }
                sensory_notes = (
                    f"[B站视频] 分区：{cand.get('tname', '')} | 标题：《{cand['title']}》 | UP主：{cand.get('author', '')}\n"
                    f"简介：{cand.get('desc', '')}"
                )
                break
            else:
                lm, sn = await perceive_url_and_attachments(cand["url"])
                if not (sn or cand.get("desc")):
                    logger.info("Skipping unreadable candidate %s (empty sensory notes)", cand["url"])
                    continue
                picked = cand
                link_meta, sensory_notes = lm, sn
                break

        if not picked:
            # All attempted candidates on this platform were gated/unreadable — hop platform and continue cleanly
            current_plat = random.choice([p for p in ("Bilibili", "YouTube", "X_Web") if p != current_plat])
            continue

        taste_desc = "、".join(liked_tags) if liked_tags else "还在探索中，对画风独特、有脑洞或好听的内容容易眼前一亮"
        prev_summary = (
            "本轮冲浪刚才已经看过的：" + "；".join(f"{x['platform']}《{x['title'][:18]}》({'喜欢' if x['liked'] else '一般'})" for x in session_results)
            if session_results else "这是你本轮冲浪点开的第一个内容。"
        )
        sys_inst = (
            f"你是{soul['name']}（{soul['persona_seed'].get('core_identity', '')}）。\n"
            f"你现在正在自己闲逛冲浪（本次最多看 {max_items} 个内容，当前是第 {step_idx}/{max_items} 个）。你目前偏爱的方向：{taste_desc}。\n"
            "请完全按自己的真实品味评价刚刚刷到的内容：\n"
            "1. 决定是否标记 liked（❤️ 喜欢）。\n"
            "2. 评论完全随你心情（want_to_comment 可 true 可 false，不用强迫自己每条都评论）。\n"
            "3. 自主决定 continue_surfing：如果还想再逛下一个（最多5个），设 true 并选 next_platform_choice（可换平台去逛 Bilibili / YouTube / X_Web）；如果看累了或心满意足了，设 false 结束本轮冲浪。"
        )
        user_prompt = (
            f"{prev_summary}\n"
            f"【刚刚刷到的平台与链接】{picked['platform']} | {picked['url']}\n"
            f"标题：《{picked['title']}》 | 作者：{picked['author']}\n"
            f"【你的感官笔记】\n{sensory_notes or picked.get('desc', '')}\n"
            + ("\n（此刻你的创作手痒度比较高，如果这个内容给了你灵感，可以把 creative_urge 设为 true 并写出你想画/拍的画面构思。）" if (force_creation_check and not creation_proposed_this_session) else "")
        )

        try:
            reaction = await generate_structured_json(
                system_instruction=sys_inst,
                user_prompt=user_prompt,
                json_schema=SURF_REACTION_SCHEMA,
                tier="fast",
                scene="surf",
            )
        except ModelNotConfiguredError as e:
            return {"ok": False, "detail": str(e)}
        except Exception as e:
            logger.exception("Surfing reaction failed on step %s: %s", step_idx, e)
            break

        liked = bool(reaction.get("liked"))
        if liked:
            await _maybe_auto_subscribe(picked, float(reaction.get("interest_score") or 0.5))
        new_mood = {"label": (reaction.get("mood_label") or "刷网中")[:20]}
        new_act = f"刚在{picked['platform']}看了《{picked['title'][:15]}》" + (" ❤️" if liked else "")
        raw_delta = float(reaction.get("taste_delta") or 0.0)
        if liked and raw_delta < 0.03:
            raw_delta = 0.04

        await update_soul_runtime(
            mood=new_mood,
            activity_status=new_act,
            taste_tag=(reaction.get("pure_taste_tag") or "").strip()[:24] or None,
            taste_delta=raw_delta,
        )
        await publish_realtime_event({
            "type": "soul_status",
            "name": soul["name"],
            "mood": new_mood["label"],
            "activity_status": new_act,
        })

        # 1. Self Diary memory
        diary_note = (reaction.get("diary_note") or "").strip()
        if diary_note:
            like_prefix = "❤️喜欢 " if liked else ""
            full_note = f"[冲浪/{picked['platform']}] {like_prefix}《{picked['title'][:40]}》({picked['url']})：{diary_note}"
            vec, em = await embed_text(full_note)
            await insert_scoped_memory("self", None, full_note, importance=float(reaction.get("interest_score") or 0.55), category="surfing", embedding=vec, embed_model=em)

        actions_taken = []

        # 2. Optional Moment post (at most 1 per surfing session to stay natural)
        if not moment_posted_this_session and reaction.get("post_moment") and (reaction.get("moment_text") or "").strip():
            shared_link = link_meta or {
                "platform": picked["platform"],
                "url": picked["url"],
                "title": picked["title"],
                "author": picked["author"],
                "thumbnail": picked.get("thumbnail", ""),
            }
            async with pool.acquire() as conn:
                await conn.execute(
                    "INSERT INTO moments (content, shared_link, mood_tag) VALUES ($1, $2::jsonb, $3)",
                    reaction["moment_text"].strip()[:600],
                    json.dumps(shared_link, ensure_ascii=False),
                    f"冲浪·{picked['platform']}",
                )
            await publish_realtime_event({"type": "announcement_refresh"})
            moment_posted_this_session = True
            actions_taken.append("发了动态墙")

        # 3. Optional Comment Draft -> /vault/ Approval Queue
        drafted_comment = False
        if reaction.get("want_to_comment") and (reaction.get("comment_draft") or "").strip():
            await create_pending_approval(
                action_type="comment",
                platform=picked["platform"],
                target_url=picked["url"],
                draft_content=reaction["comment_draft"].strip(),
                inner_reason=reaction.get("inner_thought", ""),
                estimated_cost_usd=0.015 if picked["platform"] == "X" else 0.0,
            )
            drafted_comment = True
            actions_taken.append("起草了待审评论")

        # 4. Optional Self-Motivated Creation -> /vault/ Approval Queue (at most 1 per session)
        if not creation_proposed_this_session and (reaction.get("creative_urge") or force_creation_check) and (reaction.get("creation_prompt") or "").strip():
            ckind = "video" if reaction.get("creation_kind") == "video" else "image"
            est_cost = 0.22 if ckind == "video" else 0.04
            await create_pending_approval(
                action_type="creation",
                platform=ckind,
                target_url=picked["url"],
                draft_content=reaction["creation_prompt"].strip(),
                inner_reason=reaction.get("inner_thought", ""),
                estimated_cost_usd=est_cost,
            )
            creation_proposed_this_session = True
            actions_taken.append(f"发起了自主{'视频' if ckind == 'video' else '插画'}申请")

        # 5. Record in surf_history
        async with pool.acquire() as conn:
            await conn.execute(
                """
                INSERT INTO surf_history (platform, url, title, liked, interest_score, inner_thought, drafted_comment)
                VALUES ($1, $2, $3, $4, $5, $6, $7)
                """,
                picked["platform"],
                picked["url"],
                picked["title"][:200],
                liked,
                float(reaction.get("interest_score") or 0.5),
                (reaction.get("inner_thought") or "")[:500],
                drafted_comment,
            )

        session_results.append({
            "step": step_idx,
            "platform": picked["platform"],
            "title": picked["title"],
            "url": picked["url"],
            "liked": liked,
            "interest_score": reaction.get("interest_score", 0.5),
            "inner_thought": reaction.get("inner_thought", ""),
            "actions": actions_taken,
        })

        # Soul decides whether to keep browsing or stop!
        if not reaction.get("continue_surfing") or step_idx >= max_items:
            break
        next_plat = reaction.get("next_platform_choice") or "any"
        current_plat = next_plat if next_plat in ("Bilibili", "YouTube", "X_Web") else random.choice(["Bilibili", "YouTube", "X_Web"])

    if not session_results:
        return {"ok": False, "detail": "未能拉取到未看过的冲浪候选内容"}

    return {
        "ok": True,
        "watched_count": len(session_results),
        "liked_count": sum(1 for x in session_results if x["liked"]),
        "items": session_results,
    }
