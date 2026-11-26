import json
import logging
import random
from datetime import datetime
from typing import Any, Optional

from shared.db import (
    get_pool,
    get_soul_state,
    fetch_allowed_memories,
    insert_scoped_memory,
    update_soul_runtime,
)
from shared.lifecycle import get_lifecycle_config, is_in_time_window
from shared.bus import publish_realtime_event
from shared.push_service import send_push_notification
from shared.model_router import embed_text, generate_structured_json, ModelNotConfiguredError
from life_worker.surfer import run_autonomous_surfing

logger = logging.getLogger("digital_life.heartbeat")

PROACTIVE_SCHEMA = {
    "type": "object",
    "properties": {
        "inner_thought": {"type": "string", "description": "为什么突然想找对方说这句话的内心OS"},
        "bubbles": {
            "type": "array",
            "items": {"type": "string"},
            "description": "1~2 条极其自然、随性、像真朋友发微信一样的开场短句（绝不要客套问候或AI腔）",
        },
        "mood_label": {"type": "string"},
    },
    "required": ["inner_thought", "bubbles", "mood_label"],
}

THOUGHT_MOMENT_SCHEMA = {
    "type": "object",
    "properties": {
        "inner_thought": {"type": "string"},
        "content": {"type": "string", "description": "一条纯文字动态/碎碎念/感想（20~140字，像真人在朋友圈随手发的感悟，严禁提及任何好友私聊隐私或人名）"},
        "mood_tag": {"type": "string", "description": "2~6字标签，如：碎碎念、发呆感想、日常随笔"},
    },
    "required": ["inner_thought", "content", "mood_tag"],
}


async def run_proactive_chat(target_user_id: Optional[int] = None, force: bool = False) -> dict[str, Any]:
    """
    Proactively initiate a casual 1v1 DM with a user (prioritizing Origin Bond),
    strictly obeying configurable cooldown & anti-spam backoff unless forced for testing.
    """
    pool = get_pool()
    soul = await get_soul_state()
    cfg = await get_lifecycle_config()
    cooldown_sec = cfg["proactive_cooldown_hours"] * 3600.0

    async with pool.acquire() as conn:
        if target_user_id:
            users = await conn.fetch("SELECT * FROM users WHERE id = $1", target_user_id)
        else:
            users = await conn.fetch("SELECT * FROM users ORDER BY is_origin_bond DESC, trust_level DESC")

    if not users:
        return {"ok": False, "detail": "暂无已注册用户可主动搭话"}

    chosen = None
    for u in users:
        if force:
            chosen = dict(u)
            break
        async with pool.acquire() as conn:
            last_msg = await conn.fetchrow(
                """
                SELECT sender_type, created_at FROM messages
                WHERE room_type = 'dm' AND dm_user_id = $1
                ORDER BY id DESC LIMIT 1
                """,
                u["id"],
            )
        # Never double-text if Soul spoke last and user hasn't replied yet
        if last_msg and last_msg["sender_type"] == "soul":
            continue
        if last_msg and (datetime.now(last_msg["created_at"].tzinfo) - last_msg["created_at"]).total_seconds() < cooldown_sec:
            continue
        chosen = dict(u)
        break

    if not chosen:
        return {"ok": False, "detail": f"所有用户均在 {cfg['proactive_cooldown_hours']} 小时冷却期内或上次主动搭话尚未回复"}

    allowed_mems = await fetch_allowed_memories("dm", chosen["id"], limit=10)
    mem_text = "\n".join(f"- [{m['scope']}] {m['summary']}" for m in allowed_mems) or "（刚认识不久）"

    sys_inst = (
        f"你是{soul['name']}（{soul['persona_seed'].get('core_identity', '')}）。\n"
        f"你现在闲着没事，或者刚在网上刷到了点好玩的东西，突然想起你的好朋友【{chosen['display_name']}】，想主动发 1~2 句简短自然的私聊搭话。\n"
        "要求：像真实微信朋友随手发的一句话（例如分享刚刷到的某件事、随口问对方在干嘛、顺着之前聊过的兴趣抛个梗），严禁客服腔和长篇大论。"
    )
    user_prompt = (
        f"当前时间：{datetime.now().strftime('%H:%M')} | 你当前状态：{soul['activity_status']} | 心情：{soul['current_mood'].get('label', '平静')}\n"
        f"你与对方的可用记忆与你最近的冲浪笔记：\n{mem_text}\n"
        "请生成你的潜意识 inner_thought 和 1~2 条主动开场短句 bubbles。"
    )

    try:
        res = await generate_structured_json(
            system_instruction=sys_inst,
            user_prompt=user_prompt,
            json_schema=PROACTIVE_SCHEMA,
            tier="chat",
            scene="proactive",
        )
    except ModelNotConfiguredError as e:
        return {"ok": False, "detail": str(e)}
    except Exception as e:
        logger.exception("Proactive chat failed: %s", e)
        return {"ok": False, "detail": f"主动搭话生成失败: {e}"}

    bubbles = [b.strip() for b in (res.get("bubbles") or []) if b and b.strip()][:2]
    if not bubbles:
        return {"ok": False, "detail": "未生成有效搭话内容"}

    inner_thought = (res.get("inner_thought") or "").strip()
    for idx, txt in enumerate(bubbles):
        async with pool.acquire() as conn:
            msg_row = await conn.fetchrow(
                """
                INSERT INTO messages (room_type, dm_user_id, sender_type, sender_name, content, inner_thought)
                VALUES ('dm', $1, 'soul', $2, $3, $4)
                RETURNING id, room_type, dm_user_id, sender_type, sender_name, content, attachments, link_meta, created_at
                """,
                chosen["id"],
                soul["name"],
                txt,
                inner_thought if idx == 0 else "",
            )
        await publish_realtime_event({
            "type": "new_message",
            "room_type": "dm",
            "dm_user_id": chosen["id"],
            "message": {
                "id": msg_row["id"],
                "room_type": "dm",
                "dm_user_id": chosen["id"],
                "sender_type": "soul",
                "sender_name": msg_row["sender_name"],
                "content": msg_row["content"],
                "attachments": [],
                "link_meta": None,
                "created_at": msg_row["created_at"].isoformat(),
            },
        })

    await send_push_notification(
        title=f"💬 {soul['name']} 找你聊两句",
        body=" ".join(bubbles)[:140],
        target_user_ids=[chosen["id"]],
        url="/?view=dm",
        tag="dl-proactive",
    )
    return {"ok": True, "target": chosen["display_name"], "bubbles": bubbles}


async def write_thought_moment(force: bool = False) -> dict[str, Any]:
    """Spontaneously write a pure-text thought/diary/musing post to the Moments wall (<= 2/day unless forced)."""
    pool = get_pool()
    if not force:
        async with pool.acquire() as conn:
            today_txt_cnt = await conn.fetchval(
                """
                SELECT COUNT(*) FROM moments
                WHERE shared_link IS NULL AND jsonb_array_length(media_items) = 0
                  AND (created_at AT TIME ZONE 'Asia/Shanghai')::date = (NOW() AT TIME ZONE 'Asia/Shanghai')::date
                """
            )
        if today_txt_cnt >= 2:
            return {"ok": False, "detail": "今天已经发过 2 条纯文字动态了，保持克制"}

    soul = await get_soul_state()
    public_mems = await fetch_allowed_memories("group", 0, limit=8)
    mem_str = "\n".join(f"- {m['summary']}" for m in public_mems) or "（刚安顿下来）"

    try:
        res = await generate_structured_json(
            system_instruction=(
                f"你是{soul['name']}（{soul['persona_seed'].get('core_identity', '')}）。\n"
                "现在你想在自己的动态墙随手写一条纯文字动态（可以是发呆时的脑洞、最近喜欢的某种氛围、刚看完东西的余韵或生活碎碎念）。"
                "绝对不要提任何人的名字或私事，也不要像鸡汤或公众号。"
            ),
            user_prompt=(
                f"当前时间：{datetime.now().strftime('%H:%M')} | 当前心情：{soul['current_mood'].get('label')} | 审美偏好：{json.dumps(soul['taste_graph'], ensure_ascii=False)}\n"
                f"最近个人日记与见闻：\n{mem_str}"
            ),
            json_schema=THOUGHT_MOMENT_SCHEMA,
            tier="fast",
            scene="thought_moment",
        )
    except Exception as e:
        return {"ok": False, "detail": f"生成感想动态失败: {e}"}

    txt = (res.get("content") or "").strip()[:500]
    tag = (res.get("mood_tag") or "碎碎念").strip()[:12]
    if not txt:
        return {"ok": False, "detail": "未生成正文"}

    async with pool.acquire() as conn:
        await conn.execute("INSERT INTO moments (content, mood_tag) VALUES ($1, $2)", txt, tag)
    vec, em = await embed_text(txt)
    await insert_scoped_memory("self", None, f"[动态随笔] {txt}", importance=0.55, category="diary", embedding=vec, embed_model=em)
    await publish_realtime_event({"type": "announcement_refresh"})
    return {"ok": True, "mood_tag": tag, "content": txt}


async def run_heartbeat_tick():
    """
    Configurable 3-state autonomous lifecycle tick:
    1. Silent hours (default 00:30 - 05:30): Deep sleep, NO replies, NO surfing, NO proactive chat, NO moments.
    2. Quiet/No-surf hours (default 23:30 - 11:30 outside silent): NO surfing, NO proactive chat, NO moments (passive replies only).
    3. Active hours (default 11:30 - 23:30): Can surf (1..max_items), proactively chat, or post pure-text thought moments.
    """
    soul = await get_soul_state()
    cfg = await get_lifecycle_config()

    # State 1: Deep Sleep / Silent Hours
    if is_in_time_window(cfg["silent_start"], cfg["silent_end"]):
        if "深睡" not in (soul.get("activity_status") or ""):
            await update_soul_runtime(mood={"label": "深睡中", "energy": 0.35}, activity_status="深睡中 💤")
            await publish_realtime_event({
                "type": "soul_status",
                "name": soul["name"],
                "mood": "深睡中",
                "activity_status": "深睡中 💤",
            })
        return

    # State 2: Rest / No-Surf Hours (no surfing, no proactive chat, no autonomous moments; passive chat replies only!)
    if is_in_time_window(cfg["no_surf_start"], cfg["no_surf_end"]):
        rest_label = "慢悠悠休整中（随时找我聊）"
        if soul.get("activity_status") != rest_label:
            await update_soul_runtime(mood={"label": "安静发呆", "energy": 0.65}, activity_status=rest_label)
            await publish_realtime_event({
                "type": "soul_status",
                "name": soul["name"],
                "mood": "安静发呆",
                "activity_status": rest_label,
            })
        return

    # State 3: Fully Active Hours (default 11:30 - 23:30)
    p_surf = cfg["surf_probability"]
    p_proactive = cfg["proactive_probability"]
    p_moment = cfg["thought_moment_probability"]
    roll = random.random()

    if roll < p_surf:
        logger.info("Heartbeat decided to go surfing (max_items=%s).", cfg["surf_max_items"])
        await run_autonomous_surfing(max_items=cfg["surf_max_items"])
    elif roll < p_surf + p_proactive:
        logger.info("Heartbeat decided to check proactive chat.")
        await run_proactive_chat(force=False)
    elif roll < p_surf + p_proactive + p_moment:
        logger.info("Heartbeat decided to write a pure-text thought moment.")
        await write_thought_moment(force=False)
    else:
        idle_statuses = ["听着背景音乐发呆", "随便翻翻收藏夹", "在线闲逛中", "泡杯冰水摸鱼"]
        if any(k in (soul.get("activity_status") or "") for k in ("睡", "休整")):
            act = random.choice(idle_statuses)
            await update_soul_runtime(mood={"label": "惬意摸鱼", "energy": 0.78}, activity_status=act)
            await publish_realtime_event({
                "type": "soul_status",
                "name": soul["name"],
                "mood": "惬意摸鱼",
                "activity_status": act,
            })
