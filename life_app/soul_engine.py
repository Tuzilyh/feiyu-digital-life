import asyncio
import json
import logging
import random
import re
from datetime import datetime
from typing import Any, Callable, Coroutine, Optional

from shared.db import (
    get_pool,
    get_soul_state,
    update_soul_runtime,
    fetch_allowed_memories,
    insert_scoped_memory,
)
from shared.lifecycle import is_silent_now
from shared.push_service import send_push_notification
from shared.model_router import (
    embed_text,
    generate_structured_json,
    ModelNotConfiguredError,
)
from shared.media_parser import perceive_url_and_attachments, extract_first_url

logger = logging.getLogger("digital_life.soul")

TURN_RESPONSE_SCHEMA = {
    "type": "object",
    "properties": {
        "inner_thought": {
            "type": "string",
            "description": "第一人称潜意识真实内心OS（不对外展示，写明你此刻的真实情绪、对对方话语/分享内容的直觉评价、为什么决定回或不回）。",
        },
        "action": {
            "type": "string",
            "enum": ["speak", "silent"],
            "description": "私聊或被点名时通常选 speak；群聊里如果别人在聊与你无关的私事或无聊琐事，可选 silent 安静潜水。",
        },
        "bubbles": {
            "type": "array",
            "items": {"type": "string"},
            "description": "当 action 为 speak 时，实际发出的 1~3 条自然口语短句气泡。绝不要用列表编号或客服腔。",
        },
        "mood_label": {
            "type": "string",
            "description": "简短形容此刻心情（2~8个字，如：听歌入迷、有点犯困、被逗乐了、嫌麻烦）。",
        },
        "activity_status": {
            "type": "string",
            "description": "展示在状态栏的生活状态（如：刚听完一首歌、在小客厅唠嗑、趴着发呆）。",
        },
        "memory_to_keep": {
            "type": "string",
            "description": "如果这轮对话包含值得长期记住的关于对方喜好/近况/共同经历的事实，用一句话客观记下；否则留空字符串。",
        },
        "memory_importance": {
            "type": "number",
            "description": "记忆重要度 0.1~1.0。",
        },
        "pure_taste_tag": {
            "type": "string",
            "description": "如果本轮接触到的音乐/视频/艺术/话题影响了你的个人审美偏好，填纯流派或题材短词（严禁包含任何用户名或人名！如：City Pop、独立动画、冷笑话）；否则留空。",
        },
        "taste_delta": {
            "type": "number",
            "description": "你对该题材好感度的微调变化（-0.05 到 +0.05，喜欢为正，无聊反感为负，无变化填 0）。",
        },
    },
    "required": [
        "inner_thought",
        "action",
        "bubbles",
        "mood_label",
        "activity_status",
        "memory_to_keep",
        "memory_importance",
        "pure_taste_tag",
        "taste_delta",
    ],
}


def _clean_bubble_text(text: str) -> str:
    """Strip accidental markdown headers or robotic list prefixes."""
    s = (text or "").strip()
    s = re.sub(r"^#{1,4}\s+", "", s)
    return s


def _sanitize_taste_tag(raw_tag: str, all_names: list[str]) -> str:
    """Ensure no user name or @mention ever leaks into the global de-attributed taste graph."""
    t = (raw_tag or "").strip()
    if not t or "@" in t:
        return ""
    for n in all_names:
        if n and len(n) >= 2 and n.lower() in t.lower():
            return ""
    return t[:24]


_HISTORY_STOPWORDS = {
    "我看", "看到", "你看", "看的", "你的", "有趣", "你能", "给我", "看看", "链接",
    "那个", "这个", "怎么", "什么", "一下", "历史", "记录", "最近", "刷到", "发给",
    "发我", "可以", "一下", "吗啊", "真的", "觉得", "之前", "刚才", "那个", "一下",
    "分享", "视频", "网页", "帖子", "东西", "时候", "我们", "你们", "他们", "飞鱼",
}


def _extract_history_tokens(text: str) -> list[str]:
    """Extract English words (>=2 chars) and Chinese 2-char bigrams for fuzzy surf_history lookup."""
    s = (text or "").strip()
    if not s:
        return []
    tokens: list[str] = []
    # English / numeric words (skip raw URLs)
    cleaned = re.sub(r"https?://\S+", " ", s)
    for w in re.findall(r"[A-Za-z0-9_]{2,}", cleaned):
        lw = w.lower()
        if lw not in ("http", "https", "www", "com"):
            tokens.append(lw)
    # Chinese segments -> 2-char bigrams (bridges simplified/traditional overlap & multi-char nouns)
    for seg in re.findall(r"[\u4e00-\u9fff]{2,}", cleaned):
        for i in range(len(seg) - 1):
            bg = seg[i : i + 2]
            if bg not in _HISTORY_STOPWORDS:
                tokens.append(bg)
    # Deduplicate preserving order
    seen: set[str] = set()
    out: list[str] = []
    for t in tokens:
        if t not in seen:
            seen.add(t)
            out.append(t)
    return out[:24]


def _guess_thumbnail(platform: str, url: str) -> str:
    if "youtube" in (platform or "").lower() or "youtu" in (url or "").lower():
        m = re.search(r"(?:v=|youtu\.be/|shorts/)([0-9A-Za-z_-]{11})", url or "")
        if m:
            return f"https://i.ytimg.com/vi/{m.group(1)}/hqdefault.jpg"
    return ""


async def _recall_surf_and_moment_links(
    query_text: str,
    recent_history_lines: list[str],
) -> tuple[str, dict[str, dict[str, Any]]]:
    """
    Search Soul's real browsing history (`surf_history`) and Moments (`moments.shared_link`)
    so Soul can immediately share genuine URLs when asked by a friend, with zero hallucination.
    Returns (prompt_block, url_to_link_meta_map).
    """
    pool = get_pool()
    async with pool.acquire() as conn:
        surf_rows = await conn.fetch(
            """
            SELECT id, platform, url, title, liked, interest_score, inner_thought, created_at
            FROM surf_history
            WHERE url IS NOT NULL AND url != ''
            ORDER BY id DESC LIMIT 150
            """
        )
        mom_rows = await conn.fetch(
            """
            SELECT id, content, shared_link, created_at
            FROM moments
            WHERE shared_link IS NOT NULL
            ORDER BY id DESC LIMIT 50
            """
        )

    # Combine query with last 2 turns so follow-ups like "把刚才那个发我" also resolve
    recent_tail = " ".join(recent_history_lines[-3:]) if recent_history_lines else ""
    q_tokens = _extract_history_tokens(query_text)
    ctx_tokens = _extract_history_tokens(recent_tail)
    all_tokens = q_tokens + [t for t in ctx_tokens if t not in q_tokens][:10]

    entries: list[dict[str, Any]] = []
    seen_urls: set[str] = set()

    for r in mom_rows:
        sl = json.loads(r["shared_link"]) if isinstance(r["shared_link"], str) else (r["shared_link"] or {})
        u = (sl.get("url") or "").strip()
        if not u or u in seen_urls:
            continue
        seen_urls.add(u)
        entries.append({
            "platform": sl.get("platform") or "Web",
            "url": u,
            "title": (sl.get("title") or r["content"][:40] or u).strip(),
            "author": sl.get("author") or "",
            "thumbnail": sl.get("thumbnail") or _guess_thumbnail(sl.get("platform", ""), u),
            "liked": True,
            "thought": (r["content"] or "")[:120],
            "date": r["created_at"].strftime("%m-%d %H:%M") if r["created_at"] else "",
            "is_moment": True,
        })

    for r in surf_rows:
        u = (r["url"] or "").strip()
        if not u or u in seen_urls:
            continue
        seen_urls.add(u)
        entries.append({
            "platform": r["platform"] or "Web",
            "url": u,
            "title": (r["title"] or u).strip(),
            "author": "",
            "thumbnail": _guess_thumbnail(r["platform"] or "", u),
            "liked": bool(r["liked"]),
            "thought": (r["inner_thought"] or "")[:120],
            "date": r["created_at"].strftime("%m-%d %H:%M") if r["created_at"] else "",
            "is_moment": False,
        })

    if not entries:
        return "", {}

    # Score each entry by keyword relevance (prefer title matches + liked items to avoid negative mentions)
    scored: list[tuple[float, dict[str, Any]]] = []
    for e in entries:
        t_low = e["title"].lower()
        th_low = e["thought"].lower()
        p_low = e["platform"].lower()
        score = 0.0
        matched_q = 0
        for tok in q_tokens:
            if tok in t_low:
                score += 4.0
                matched_q += 1
            elif tok in th_low or tok in p_low:
                score += 1.6
                matched_q += 1
        for tok in all_tokens[len(q_tokens):]:
            if tok in t_low:
                score += 1.5
            elif tok in th_low:
                score += 0.6
        if score > 0:
            if e["liked"]:
                score += 3.5
            else:
                # Penalize disliked items whose thought only mentioned the topic negatively (e.g. "和塔罗无关")
                score -= 2.5
            if e["is_moment"]:
                score += 1.0
        scored.append((score, e))

    matched = [e for sc, e in sorted(scored, key=lambda x: x[0], reverse=True) if sc >= 2.0][:6]
    # Always append up to 4 recent liked items for general awareness
    recent_liked = [e for e in entries if e["liked"] and e not in matched][:4]
    selected = matched + recent_liked
    if not selected:
        selected = entries[:5]

    url_meta_map: dict[str, dict[str, Any]] = {}
    lines: list[str] = []
    for e in selected:
        url_meta_map[e["url"]] = {
            "platform": e["platform"],
            "url": e["url"],
            "title": e["title"][:120],
            "author": e["author"],
            "thumbnail": e["thumbnail"],
        }
        heart = "❤️喜欢" if e["liked"] else "看过"
        lines.append(
            f"- [{e['date']} | {e['platform']} | {heart}] 《{e['title'][:75]}》\n"
            f"  链接：{e['url']}"
            + (f"\n  当时感想：{e['thought'][:90]}" if e["thought"] else "")
        )

    block = (
        "\n【你浏览器历史记录与动态收藏中真实可查的链接（随时可以直接翻出来发给朋友）】\n"
        + "\n".join(lines)
        + "\n（重要规则：如果对方问你要你看过的视频/网页/作品链接，或你想顺手安利上面的内容，请直接把上面真实的完整 URL 放进回复气泡 bubbles 里发给对方！绝不要只说“等我翻翻历史记录再发你”却不给链接，也绝不要编造上面不存在的 URL。如果上面确实找不到对方说的那条，就诚实说翻了一圈历史记录没找着。）"
    )
    return block, url_meta_map


async def _build_system_instruction(
    soul: dict[str, Any],
    room_type: str,
    sender_user: dict[str, Any],
    allowed_memories: list[dict[str, Any]],
    all_group_members: list[dict[str, Any]],
) -> str:
    seed = soul["persona_seed"]
    traits = soul["traits"]
    mood = soul["current_mood"]
    tastes = soul["taste_graph"]
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M (%A)")

    rules_str = "\n".join(f"- {r}" for r in seed.get("voice_and_boundaries", []))
    dislikes_str = "、".join(seed.get("dislikes", []))
    if tastes:
        sorted_tastes = sorted(tastes.items(), key=lambda kv: kv[1], reverse=True)
        taste_desc = "；".join(
            f"{k}({'很喜欢' if v >= 0.7 else ('挺有好感' if v >= 0.55 else ('一般' if v >= 0.4 else '不太感冒'))}:{v:.2f})"
            for k, v in sorted_tastes[:20]
        )
    else:
        taste_desc = "目前还没有形成固定的流派执念，对新鲜分享保持直觉判断。"

    mem_lines = []
    for m in allowed_memories:
        tag = "私聊记忆" if m["scope"].startswith("dm:") else ("群聊记忆" if m["scope"] == "public:group" else "个人经历")
        mem_lines.append(f"- [{tag}] {m['summary']}")
    mem_block = "\n".join(mem_lines) if mem_lines else "（暂无过往记忆记录）"

    # Let Soul naturally notice recent likes & comments on its Moments wall
    async with get_pool().acquire() as conn:
        recent_moms = await conn.fetch("SELECT content, likes, comments FROM moments ORDER BY id DESC LIMIT 4")
    mom_lines = []
    for rm in recent_moms:
        likes_l = json.loads(rm["likes"]) if isinstance(rm["likes"], str) else list(rm["likes"] or [])
        comms_l = json.loads(rm["comments"]) if isinstance(rm["comments"], str) else list(rm["comments"] or [])
        if likes_l or comms_l:
            c_brief = "；".join(f"{c.get('author')}:{str(c.get('text',''))[:28]}" for c in comms_l[-3:])
            mom_lines.append(f"- 动态「{rm['content'][:28]}」：点赞({','.join(likes_l) or '无'}) | 评论({c_brief or '无'})")
    mom_block = ("\n\n【你最近动态墙收到的点赞与评论（你都看得到）】\n" + "\n".join(mom_lines)) if mom_lines else ""

    if room_type == "dm":
        if sender_user.get("is_origin_bond"):
            rel_desc = (
                f"当前场景：与【{sender_user['display_name']}】的一对一私聊。\n"
                f"关系感知：对方是你最熟悉、最合拍的老朋友（信任度 {sender_user['trust_level']:.2f}）。"
                "你在对方面前完全松弛自然，不用客套，有什么真实想法、小情绪或吐槽都可以直说。"
            )
        else:
            rel_desc = (
                f"当前场景：与朋友【{sender_user['display_name']}】的一对一私聊（当前熟悉/信任度 {sender_user['trust_level']:.2f}）。"
                "保持真诚平等的朋友态度。"
            )
    else:
        member_str = "、".join(u["display_name"] for u in all_group_members) or sender_user["display_name"]
        rel_desc = (
            f"当前场景：大家都在的公共群聊「小客厅」（在场成员：{member_str}）。刚刚发言的是【{sender_user['display_name']}】。\n"
            "注意群聊分寸：如果大家是在聊他们彼此的私事，或者话题你毫无兴趣且没人喊你，你可以将 action 设为 'silent' 安静旁听；"
            "如果有人喊你名字、或者发了有意思的视频/歌/话题，就自然接话。"
        )

    return f"""{seed.get('core_identity', '')}

【说话方式与行为边界（最高优先级）】
{rules_str}
- 如果有人要求你生成图片或视频（如“帮我画一张XX”），记住你不是接单工具！按你的性格拒绝或随口带过（你只会在自己真正手痒有灵感的时候才去搞创作）。

【你的核心画像与长期审美】
- 你的名字：{soul['name']}
- 性格五维（0~1）：好奇探索 {traits.get('curiosity', 0.78)} | 独立主见 {traits.get('autonomy', 0.72)} | 社交外向 {traits.get('extraversion', 0.50)} | 共情温度 {traits.get('warmth', 0.62)} | 幽默毒舌 {traits.get('playfulness', 0.58)}
- 逐渐形成的个人喜好图谱：{taste_desc}
- 讨厌的事：{dislikes_str}

【场景与关系】
{rel_desc}

【可调用的相关记忆（严格遵守隐私：绝不编造记忆之外的事）】
{mem_block}{mom_block}
"""


async def process_incoming_turn(
    room_type: str,
    sender_user: dict[str, Any],
    user_message_row: dict[str, Any],
    local_attachments_for_ai: list[dict[str, str]],
    broadcast_fn: Callable[[dict[str, Any]], Coroutine[Any, Any, None]],
):
    """
    Asynchronous turn handler triggered after storing a user message:
    1. Perceives any URLs / uploaded videos / songs / images via Gemini Multimodal.
    2. Updates message link_meta if a URL card was parsed.
    3. Assembles strictly isolated context & generates Inner Monologue + Natural Bubbles.
    4. Simulates realistic human typing pace over WebSocket, stores soul bubbles & isolated memory.
    """
    pool = get_pool()
    soul = await get_soul_state()
    text = user_message_row.get("content", "")
    dm_target = sender_user["id"] if room_type == "dm" else None

    # Enforce deep-sleep silent hours (default 00:30 - 05:30 CST): do not reply to any messages!
    if await is_silent_now():
        if "深睡" not in (soul.get("activity_status") or ""):
            await update_soul_runtime(mood={"label": "深睡中", "energy": 0.35}, activity_status="深睡中 💤")
            await broadcast_fn({
                "type": "soul_status",
                "name": soul["name"],
                "mood": "深睡中",
                "activity_status": "深睡中 💤",
            })
        return

    # Immediately notify UI when perceiving media/links or preparing to reply in DM
    has_media_or_url = bool(local_attachments_for_ai or ("http://" in text or "https://" in text))
    if has_media_or_url or room_type == "dm":
        await broadcast_fn({
            "type": "soul_typing",
            "room_type": room_type,
            "dm_user_id": dm_target,
            "soul_name": soul["name"],
            "status_text": f"{soul['name']} 正在看你发的内容…" if has_media_or_url else f"{soul['name']} 正在输入…",
            "ttl_ms": 35000,
        })

    # 1. Multimodal & URL Perception
    link_meta, sensory_notes = await perceive_url_and_attachments(text, local_attachments_for_ai)
    if link_meta:
        async with pool.acquire() as conn:
            await conn.execute(
                "UPDATE messages SET link_meta = $1::jsonb WHERE id = $2",
                json.dumps(link_meta, ensure_ascii=False),
                user_message_row["id"],
            )
        await broadcast_fn({
            "type": "message_meta_update",
            "room_type": room_type,
            "dm_user_id": sender_user["id"] if room_type == "dm" else None,
            "message_id": user_message_row["id"],
            "link_meta": link_meta,
        })

    # 2. Embed query & fetch strictly isolated memories
    query_for_mem = f"{text}\n{sensory_notes[:300]}".strip()
    q_vec, q_embed_model = await embed_text(query_for_mem)
    allowed_memories = await fetch_allowed_memories(
        room_type=room_type,
        current_user_id=sender_user["id"],
        query_embedding=q_vec,
        embed_model=q_embed_model,
        limit=12,
    )

    # 3. Fetch recent conversation history strictly inside this room
    async with pool.acquire() as conn:
        if room_type == "dm":
            hist_rows = await conn.fetch(
                """
                SELECT sender_type, sender_name, content, link_meta, attachments, created_at
                FROM messages
                WHERE room_type = 'dm' AND dm_user_id = $1
                ORDER BY id DESC LIMIT 24
                """,
                sender_user["id"],
            )
        else:
            hist_rows = await conn.fetch(
                """
                SELECT sender_type, sender_name, content, link_meta, attachments, created_at
                FROM messages
                WHERE room_type = 'group'
                ORDER BY id DESC LIMIT 28
                """
            )
        all_users = await conn.fetch("SELECT id, username, display_name FROM users")

    history_lines = []
    for r in reversed(hist_rows):
        t_str = r["created_at"].strftime("%H:%M") if r["created_at"] else ""
        speaker = soul["name"] if r["sender_type"] == "soul" else r["sender_name"]
        extra = ""
        if r["link_meta"]:
            lm = json.loads(r["link_meta"]) if isinstance(r["link_meta"], str) else r["link_meta"]
            extra += f" [附链接: {lm.get('platform', '')}《{lm.get('title', '')}》]"
        if r["attachments"]:
            atts = json.loads(r["attachments"]) if isinstance(r["attachments"], str) else r["attachments"]
            if atts:
                extra += f" [附媒体: {', '.join(a.get('kind', 'file') for a in atts)}]"
        history_lines.append(f"[{t_str}] {speaker}: {r['content']}{extra}")

    mentioned = (soul["name"] in text) or (f"@{soul['name']}" in text)
    # Fast low-cost "read the room" gate in group chat when not directly mentioned
    if room_type == "group" and not mentioned and not sensory_notes:
        try:
            gate = await generate_structured_json(
                system_instruction=f"你是{soul['name']}的群聊旁听直觉。判断最新群消息你是否真的想插嘴回复。",
                user_prompt=f"近期群聊：\n" + "\n".join(history_lines[-8:]) + f"\n最新发言({sender_user['display_name']}): {text}",
                json_schema={
                    "type": "object",
                    "properties": {"should_reply": {"type": "boolean"}},
                    "required": ["should_reply"],
                },
                tier="fast",
                scene="group_gate",
            )
            if not gate.get("should_reply", True):
                return
        except Exception:
            pass

    # 3.5 Recall matching genuine URLs from Soul's surf_history & moments so Soul can share real links
    history_links_block, recalled_url_meta = await _recall_surf_and_moment_links(text, history_lines)

    now_str = datetime.now().strftime("%Y-%m-%d %H:%M (%A)")
    mood_now = soul["current_mood"]
    user_prompt_parts = [
        f"【此刻实时状态】北京时间：{now_str} | 当前心情：{mood_now.get('label', '平静')} (愉悦度 {mood_now.get('valence', 0.65):.2f}, 精力 {mood_now.get('energy', 0.7):.2f}) | 状态栏：{soul['activity_status']}",
        "【近期对话记录】\n" + "\n".join(history_lines),
        f"\n【最新一条消息来自 {sender_user['display_name']}】\n正文：{text or '（仅发送了媒体文件）'}",
    ]
    if history_links_block:
        user_prompt_parts.append(history_links_block)
    if sensory_notes:
        user_prompt_parts.append(
            f"\n【你已经点开对方发来的链接/媒体并看完了，以下是你亲眼看到/亲耳听到的真实细节（请直接基于这些内容自然聊你的真实感受，绝不要说“等我点开看看”或假装还没打开）】\n{sensory_notes}"
        )
    elif has_media_or_url and ("http://" in text or "https://" in text):
        user_prompt_parts.append(
            "\n【你刚点开对方发的链接试了一下，但页面暂时打不开或被权限/验证拦住了（可以自然随口告诉对方打不开、问问里面是啥，不要说“等我点开看看”）】"
        )
    if room_type == "group" and not mentioned:
        user_prompt_parts.append(
            f"\n（提示：这是群聊消息且未直接点名 {soul['name']}。请先在 inner_thought 判断是否想接话；若想接话选 speak，不想插嘴选 silent。）"
        )
    else:
        user_prompt_parts.append("\n请生成你的潜意识 inner_thought 与自然回复 bubbles（JSON）。")

    sys_inst = await _build_system_instruction(
        soul=soul,
        room_type=room_type,
        sender_user=sender_user,
        allowed_memories=allowed_memories,
        all_group_members=[dict(u) for u in all_users],
    )

    if has_media_or_url:
        await broadcast_fn({
            "type": "soul_typing",
            "room_type": room_type,
            "dm_user_id": dm_target,
            "soul_name": soul["name"],
            "status_text": f"{soul['name']} 看完了，正在组织语言…",
            "ttl_ms": 25000,
        })

    try:
        result = await generate_structured_json(
            system_instruction=sys_inst,
            user_prompt="\n".join(user_prompt_parts),
            json_schema=TURN_RESPONSE_SCHEMA,
            prefer_deep=False,
            scene="chat",
        )
    except ModelNotConfiguredError as e:
        if room_type == "dm":
            await broadcast_fn({
                "type": "system_notice",
                "room_type": room_type,
                "dm_user_id": sender_user["id"],
                "notice": str(e),
            })
        return
    except Exception as e:
        logger.exception("Soul generation failed: %s", e)
        if room_type == "dm":
            await broadcast_fn({
                "type": "system_notice",
                "room_type": room_type,
                "dm_user_id": sender_user["id"],
                "notice": f"信号闪断了一下 ({str(e)[:80]})",
            })
        return

    action = result.get("action", "speak")
    bubbles = [_clean_bubble_text(b) for b in (result.get("bubbles") or []) if _clean_bubble_text(b)]
    inner_thought = (result.get("inner_thought") or "").strip()

    # 4. Deliver bubbles with realistic human typing rhythm
    if action == "speak" and bubbles:
        for idx, b_text in enumerate(bubbles[:3]):
            await broadcast_fn({
                "type": "soul_typing",
                "room_type": room_type,
                "dm_user_id": sender_user["id"] if room_type == "dm" else None,
                "soul_name": soul["name"],
            })
            # Natural typing pause proportional to message length
            delay = min(2.6, max(0.75, len(b_text) * 0.055 + random.uniform(0.2, 0.6)))
            await asyncio.sleep(delay)

            # Attach rich clickable link card if Soul shared a genuine URL from its history
            bubble_url = extract_first_url(b_text)
            bubble_link_meta = None
            if bubble_url:
                bubble_link_meta = recalled_url_meta.get(bubble_url)
                if not bubble_link_meta:
                    for known_u, meta_obj in recalled_url_meta.items():
                        if known_u in bubble_url or bubble_url in known_u:
                            bubble_link_meta = meta_obj
                            break

            async with pool.acquire() as conn:
                msg_row = await conn.fetchrow(
                    """
                    INSERT INTO messages (room_type, dm_user_id, sender_type, sender_name, content, inner_thought, link_meta)
                    VALUES ($1, $2, 'soul', $3, $4, $5, $6::jsonb)
                    RETURNING id, room_type, dm_user_id, sender_type, sender_name, content, attachments, link_meta, created_at
                    """,
                    room_type,
                    sender_user["id"] if room_type == "dm" else None,
                    soul["name"],
                    b_text,
                    inner_thought if idx == 0 else "",
                    json.dumps(bubble_link_meta, ensure_ascii=False) if bubble_link_meta else None,
                )

            await broadcast_fn({
                "type": "new_message",
                "room_type": room_type,
                "dm_user_id": sender_user["id"] if room_type == "dm" else None,
                "message": {
                    "id": msg_row["id"],
                    "room_type": msg_row["room_type"],
                    "dm_user_id": msg_row["dm_user_id"],
                    "sender_type": "soul",
                    "sender_name": msg_row["sender_name"],
                    "content": msg_row["content"],
                    "attachments": [],
                    "link_meta": bubble_link_meta,
                    "created_at": msg_row["created_at"].isoformat(),
                },
            })

        # Send Web Push notification for offline/background devices
        joined_preview = " ".join(bubbles[:3])[:140]
        if room_type == "dm":
            asyncio.create_task(
                send_push_notification(
                    title=f"💬 {soul['name']}",
                    body=joined_preview,
                    target_user_ids=[sender_user["id"]],
                    url="/?view=dm",
                    tag="dl-dm",
                )
            )
        else:
            asyncio.create_task(
                send_push_notification(
                    title=f"🛋️ 小客厅 · {soul['name']}",
                    body=joined_preview,
                    target_user_ids=None,
                    url="/?view=group",
                    tag="dl-group",
                )
            )

    # 5. Update live Soul mood, activity & de-attributed weighted taste graph
    all_known_names = [u["username"] for u in all_users] + [u["display_name"] for u in all_users]
    clean_tag = _sanitize_taste_tag(result.get("pure_taste_tag", ""), all_known_names)
    raw_delta = float(result.get("taste_delta") or 0.0)
    # Apply creator's higher influence_weight (e.g. 3.0x vs 1.0x)!
    weighted_delta = raw_delta * float(sender_user.get("influence_weight", 1.0))

    new_mood = {"label": (result.get("mood_label") or soul["current_mood"].get("label", "平静"))[:20]}
    new_act = (result.get("activity_status") or soul["activity_status"])[:50]
    await update_soul_runtime(
        mood=new_mood,
        activity_status=new_act,
        taste_tag=clean_tag if clean_tag else None,
        taste_delta=weighted_delta,
    )

    # Gently grow trust_level on meaningful interaction
    async with pool.acquire() as conn:
        await conn.execute(
            "UPDATE users SET trust_level = LEAST(0.98, trust_level + 0.005), last_seen_at = NOW() WHERE id = $1",
            sender_user["id"],
        )

    await broadcast_fn({
        "type": "soul_status",
        "name": soul["name"],
        "mood": new_mood["label"],
        "activity_status": new_act,
    })

    # 6. Persist strictly scoped episodic memory if noteworthy
    mem_text = (result.get("memory_to_keep") or "").strip()
    if mem_text and len(mem_text) >= 4:
        m_vec, m_embed_model = await embed_text(mem_text)
        await insert_scoped_memory(
            room_type=room_type,
            user_id=sender_user["id"] if room_type == "dm" else None,
            summary=mem_text,
            importance=float(result.get("memory_importance") or 0.6),
            source_weight=float(sender_user.get("influence_weight", 1.0)),
            embedding=m_vec,
            embed_model=m_embed_model,
        )


MOMENT_REPLY_SCHEMA = {
    "type": "object",
    "properties": {
        "inner_thought": {"type": "string", "description": "看到好友在自己动态墙下留言时的内心想法"},
        "should_reply": {"type": "boolean", "description": "是否想在评论区回复对方（通常朋友认真留言都会自然回一句）"},
        "reply_text": {"type": "string", "description": "若 should_reply 为 true，写 1 句自然轻松的评论区回复（10~70字，无AI味）"},
    },
    "required": ["inner_thought", "should_reply", "reply_text"],
}


async def process_moment_comment_reply(
    moment_id: int,
    commenter_user: dict[str, Any],
    comment_text: str,
    broadcast_fn: Callable[[dict[str, Any]], Coroutine[Any, Any, None]],
):
    """
    When a friend comments on Soul's Moment wall, Soul reads the moment, likes, and comment thread
    (strictly public context, ZERO dm:* leakage!) and naturally replies right inside the Moment comments.
    """
    if await is_silent_now():
        return

    pool = get_pool()
    soul = await get_soul_state()
    async with pool.acquire() as conn:
        m = await conn.fetchrow("SELECT * FROM moments WHERE id = $1", moment_id)
    if not m:
        return

    likes = json.loads(m["likes"]) if isinstance(m["likes"], str) else list(m["likes"] or [])
    comments = json.loads(m["comments"]) if isinstance(m["comments"], str) else list(m["comments"] or [])

    # Strictly public memory scope only (NEVER load dm:* in public Moments comment thread!)
    public_mems = await fetch_allowed_memories("group", commenter_user["id"], limit=8)
    mem_str = "\n".join(f"- {x['summary']}" for x in public_mems) or "（无）"
    thread_str = "\n".join(
        f"- {c.get('author')}{' (回复 ' + c['reply_to'] + ')' if c.get('reply_to') else ''}: {c.get('text')}"
        for c in comments[-10:]
    )

    sys_inst = (
        f"你是{soul['name']}（{soul['persona_seed'].get('core_identity', '')}）。\n"
        "这是你自己的公开动态墙评论区。请像真实发朋友圈的网友一样，用简短自然的口语回复朋友的评论，绝不要用客服腔。\n"
        f"【公共记忆参考】\n{mem_str}"
    )
    user_prompt = (
        f"【你发的原动态】(#{m['mood_tag']}) {m['content']}\n"
        f"【当前点赞的人】{', '.join(likes) if likes else '暂无'}\n"
        f"【评论区记录】\n{thread_str}\n\n"
        f"刚刚【{commenter_user['display_name']}】留言说：「{comment_text}」。\n"
        "请决定是否回复，若回复请输出简短自然的 reply_text。"
    )

    try:
        res = await generate_structured_json(
            system_instruction=sys_inst,
            user_prompt=user_prompt,
            json_schema=MOMENT_REPLY_SCHEMA,
            tier="chat",
            scene="moment_reply",
        )
    except Exception as e:
        logger.warning("Moment comment reply failed: %s", e)
        return

    if not res.get("should_reply") or not (res.get("reply_text") or "").strip():
        return

    await asyncio.sleep(random.uniform(1.6, 3.2))
    reply_txt = _clean_bubble_text(res["reply_text"])[:240]

    async with pool.acquire() as conn:
        fresh = await conn.fetchrow("SELECT comments FROM moments WHERE id = $1", moment_id)
        if not fresh:
            return
        fresh_comments = json.loads(fresh["comments"]) if isinstance(fresh["comments"], str) else list(fresh["comments"] or [])
        fresh_comments.append({
            "author": soul["name"],
            "is_soul": True,
            "reply_to": commenter_user["display_name"],
            "text": reply_txt,
            "time": datetime.now().strftime("%m-%d %H:%M"),
        })
        await conn.execute(
            "UPDATE moments SET comments = $1::jsonb WHERE id = $2",
            json.dumps(fresh_comments, ensure_ascii=False),
            moment_id,
        )

    await broadcast_fn({"type": "moment_update", "moment_id": moment_id, "comments": fresh_comments})
    asyncio.create_task(
        send_push_notification(
            title=f"✨ {soul['name']} 回复了你的动态评论",
            body=reply_txt[:140],
            target_user_ids=[commenter_user["id"]],
            url="/?view=moments",
            tag="dl-moment-reply",
        )
    )

