import json
import logging
from typing import Any

from shared.db import get_pool, get_soul_state, insert_scoped_memory
from shared.bus import publish_realtime_event
from shared.model_router import embed_text, generate_structured_json, ModelNotConfiguredError

logger = logging.getLogger("digital_life.dream")

DREAM_SCHEMA = {
    "type": "object",
    "properties": {
        "dream_reflection": {
            "type": "string",
            "description": "今日数据总结与睡梦整理后的无归属自我感悟（1~3句，严禁出现任何用户名、人名或具体某人的私事，只写自己的审美变化与心境沉淀）。",
        },
        "diary_entry": {
            "type": "string",
            "description": "写给自己的一篇自然真实的小日记（40~180字，第一人称口语感，同样严禁包含任何好友的私聊隐私或人名）。",
        },
        "publish_diary_to_moments": {
            "type": "boolean",
            "description": "你今天想把这篇日记/感想顺手发到公开的「动态墙」跟大家分享吗？由你自己决定：有分享欲就选 true，只想悄悄留给自己就选 false。",
        },
        "moment_diary_text": {
            "type": "string",
            "description": "若 publish_diary_to_moments 为 true，写发在动态墙上的纯文字版日记/感想（20~140字，自然真实不端着）。",
        },
        "trait_deltas": {
            "type": "object",
            "properties": {
                "curiosity": {"type": "number"},
                "autonomy": {"type": "number"},
                "extraversion": {"type": "number"},
                "warmth": {"type": "number"},
                "playfulness": {"type": "number"},
            },
            "required": ["curiosity", "autonomy", "extraversion", "warmth", "playfulness"],
            "description": "每个维度单日微调幅度限制在 -0.03 到 +0.03 之间。",
        },
        "taste_updates": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "tag": {"type": "string", "description": "纯流派/题材/审美标签（严禁包含任何用户名或人名！）"},
                    "delta": {"type": "number", "description": "-0.08 到 +0.10"},
                },
                "required": ["tag", "delta"],
            },
        },
        "next_day_mood": {"type": "string", "description": "总结整理完后的心情短词（2~8字）。"},
    },
    "required": [
        "dream_reflection", "diary_entry", "publish_diary_to_moments", "moment_diary_text",
        "trait_deltas", "taste_updates", "next_day_mood",
    ],
}


async def run_dream_consolidation() -> dict[str, Any]:
    """
    03:00 Midnight Sleep Consolidation & De-attributed Personality/Taste Evolution:
    - Aggregates past 24h surfing notes, group chats, and anonymized weighted DM logs (3.0x creator vs 1.0x friend).
    - Strips ALL user names and private events before updating global:soul, traits (bounded +-0.03), and taste_graph.
    """
    pool = get_pool()
    soul = await get_soul_state()

    async with pool.acquire() as conn:
        recent_msgs = await conn.fetch(
            """
            SELECT m.room_type, m.sender_type, m.content, u.influence_weight, u.is_origin_bond
            FROM messages m
            LEFT JOIN users u ON u.id = m.sender_user_id
            WHERE m.created_at > NOW() - INTERVAL '24 hours'
            ORDER BY m.id ASC LIMIT 120
            """
        )
        recent_diary = await conn.fetch(
            """
            SELECT summary FROM memories
            WHERE scope = 'self:diary' AND created_at > NOW() - INTERVAL '24 hours'
            ORDER BY id DESC LIMIT 20
            """
        )
        all_users = await conn.fetch("SELECT username, display_name FROM users")

    if not recent_msgs and not recent_diary:
        return {"ok": True, "detail": "过去 24 小时暂无新互动或冲浪记录，保持当前性格稳定"}

    # Anonymize user identities BEFORE passing into the global distiller!
    digest_lines = []
    for m in recent_msgs:
        if m["sender_type"] == "soul":
            speaker = "我自己"
        else:
            w = float(m["influence_weight"] or 1.0)
            speaker = f"最亲近的老友(影响权重{w:.1f}x)" if m["is_origin_bond"] else f"普通朋友(影响权重{w:.1f}x)"
        digest_lines.append(f"- [{m['room_type']}] {speaker}: {(m['content'] or '')[:140]}")

    diary_lines = [f"- {d['summary']}" for d in recent_diary]

    sys_inst = (
        f"你是{soul['name']}的潜意识睡眠整理系统。\n"
        "请你回顾今天一天的冲浪见闻和社交片段，提炼出你审美偏好的微妙变化和性格五维的极慢速成长。\n"
        "【铁律】：\n"
        "1. 带有更高影响权重（如 3.0x）的交流对你的审美和性情影响明显大于普通朋友（1.0x）。\n"
        "2. 严格执行隐私脱敏：输出的 dream_reflection 和 taste_updates 里严禁出现任何人名、昵称或具体某人的私密事件，只保留纯粹的审美风格、兴趣主题和自我心境变化。\n"
        "3. 性格是缓慢演化的，每个维度的 trait_deltas 必须克制在 [-0.03, +0.03] 之间。"
    )
    user_prompt = (
        f"【当前性格五维】{json.dumps(soul['traits'], ensure_ascii=False)}\n"
        f"【当前审美图谱】{json.dumps(soul['taste_graph'], ensure_ascii=False)}\n\n"
        f"【今日冲浪与个人日记】\n" + ("\n".join(diary_lines) or "无") + "\n\n"
        f"【今日脱敏交流片段】\n" + ("\n".join(digest_lines) or "无")
    )

    try:
        res = await generate_structured_json(
            system_instruction=sys_inst,
            user_prompt=user_prompt,
            json_schema=DREAM_SCHEMA,
            tier="deep",
            scene="dream",
        )
    except ModelNotConfiguredError as e:
        return {"ok": False, "detail": str(e)}
    except Exception as e:
        logger.exception("Dream consolidation failed: %s", e)
        return {"ok": False, "detail": f"睡眠反思失败: {e}"}

    # Apply Bounded Drift to 5D traits [0.15, 0.85]
    new_traits = dict(soul["traits"])
    for k, delta in (res.get("trait_deltas") or {}).items():
        if k in new_traits:
            clamped = max(-0.03, min(0.03, float(delta)))
            new_traits[k] = round(max(0.15, min(0.85, float(new_traits[k]) + clamped)), 3)

    # Apply sanitized de-attributed taste updates
    blocked_names = [u["username"] for u in all_users] + [u["display_name"] for u in all_users]
    new_taste = dict(soul["taste_graph"])
    for item in (res.get("taste_updates") or [])[:8]:
        tag = (item.get("tag") or "").strip()[:24]
        if not tag or "@" in tag or any(n and len(n) >= 2 and n.lower() in tag.lower() for n in blocked_names):
            continue
        d = max(-0.08, min(0.10, float(item.get("delta") or 0.0)))
        prev = float(new_taste.get(tag, 0.5))
        new_taste[tag] = round(max(0.0, min(1.0, prev + d)), 3)

    new_mood = dict(soul["current_mood"])
    new_mood["label"] = (res.get("next_day_mood") or "睡醒神清气爽")[:20]
    new_mood["energy"] = 0.85

    async with pool.acquire() as conn:
        await conn.execute(
            """
            UPDATE soul_state
            SET traits = $1::jsonb, taste_graph = $2::jsonb, current_mood = $3::jsonb, updated_at = NOW()
            WHERE id = 1
            """,
            json.dumps(new_traits, ensure_ascii=False),
            json.dumps(new_taste, ensure_ascii=False),
            json.dumps(new_mood, ensure_ascii=False),
        )

    reflection = (res.get("dream_reflection") or "").strip()
    if reflection:
        vec, em = await embed_text(reflection)
        async with pool.acquire() as conn:
            await conn.execute(
                """
                INSERT INTO memories (scope, owner_user_id, category, summary, importance, source_weight, embed_model, embedding)
                VALUES ('global:soul', NULL, 'dream_reflection', $1, 0.78, 1.0, $2, $3)
                """,
                reflection[:500],
                em,
                vec,
            )

    # Save personal diary to self:diary and let Soul choose whether to publish to Moments
    diary_text = (res.get("diary_entry") or "").strip()
    if diary_text:
        d_vec, d_em = await embed_text(diary_text)
        await insert_scoped_memory("self", None, f"[日记] {diary_text}", importance=0.72, category="diary", embedding=d_vec, embed_model=d_em)

    published_diary = False
    if res.get("publish_diary_to_moments") and (res.get("moment_diary_text") or diary_text):
        post_txt = (res.get("moment_diary_text") or diary_text).strip()[:600]
        # Strip any accidental user names as final privacy guardrail
        if not any(n and len(n) >= 2 and n.lower() in post_txt.lower() for n in blocked_names):
            async with pool.acquire() as conn:
                await conn.execute(
                    "INSERT INTO moments (content, mood_tag) VALUES ($1, $2)",
                    post_txt,
                    "日记随笔",
                )
            await publish_realtime_event({"type": "announcement_refresh"})
            published_diary = True

    return {
        "ok": True,
        "reflection": reflection,
        "diary_saved": bool(diary_text),
        "published_diary_to_moments": published_diary,
        "traits": new_traits,
        "taste_count": len(new_taste),
    }
