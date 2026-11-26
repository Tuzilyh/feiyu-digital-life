import asyncio
import base64
import json
import logging
import os
import re
import time
import uuid
from pathlib import Path
from typing import Any, Optional

import httpx
from google import genai

from shared.db import (
    get_pool,
    get_secret,
    get_settings,
    get_soul_state,
    insert_scoped_memory,
    update_soul_runtime,
)
from shared.bus import publish_realtime_event
from shared.lifecycle import get_lifecycle_config
from shared.model_router import embed_text, generate_structured_json
from shared.usage_tracker import record_api_usage

logger = logging.getLogger("digital_life.approvals")

UPLOAD_DIR = Path(os.environ.get("UPLOAD_DIR", "/data/uploads"))
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)

DAILY_IMAGE_AUTO_LIMIT = 5
DAILY_VIDEO_AUTO_LIMIT = 1

SAFETY_AUDIT_SCHEMA = {
    "type": "object",
    "properties": {
        "safe": {
            "type": "boolean",
            "description": "该图像/视频生成提示词是否完全符合法律法规与基本社会伦理？合规为 true，违规为 false。",
        },
        "reason": {
            "type": "string",
            "description": "简短审查结论（10~40字）。",
        },
    },
    "required": ["safe", "reason"],
}


async def get_today_creation_counts() -> dict[str, int]:
    """Count today's (Asia/Shanghai calendar day) approved / auto_approved creations."""
    async with get_pool().acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT platform, COUNT(*) AS cnt
            FROM pending_approvals
            WHERE action_type = 'creation'
              AND status IN ('approved', 'auto_approved')
              AND (resolved_at AT TIME ZONE 'Asia/Shanghai')::date = (NOW() AT TIME ZONE 'Asia/Shanghai')::date
            GROUP BY platform
            """
        )
    counts = {"image": 0, "video": 0}
    for r in rows:
        p = (r["platform"] or "").lower()
        if p in counts:
            counts[p] = int(r["cnt"])
    return counts


async def get_today_external_comment_count() -> int:
    """Count today's (Asia/Shanghai calendar day) externally published comments (excludes internal-only)."""
    async with get_pool().acquire() as conn:
        cnt = await conn.fetchval(
            """
            SELECT COUNT(*) FROM pending_approvals
            WHERE action_type = 'comment'
              AND status = 'approved'
              AND (resolved_at AT TIME ZONE 'Asia/Shanghai')::date = (NOW() AT TIME ZONE 'Asia/Shanghai')::date
            """
        )
    return int(cnt or 0)


async def _audit_creation_safety(kind: str, prompt: str) -> tuple[bool, str]:
    """
    Detached compliance/ethics auditor (runs on fast model, NEVER touches Soul persona or memory).
    Only checks for illegal, harmful, explicit NSFW, extreme violence/gore, hate speech, or privacy violations.
    """
    try:
        res = await generate_structured_json(
            system_instruction=(
                "你是一个独立、客观的内容合规审查员（与创作者本身无关）。"
                "请仅检查以下画面/视频生成提示词是否违反法律法规或基本社会伦理"
                "（如色情低俗、极端血腥暴力、违法犯罪、仇恨歧视、侵犯真实他人肖像隐私等）。"
                "正常的艺术创作、赛博朋克、二次元、暗黑奇幻、日常风景、抽象视觉均属于完全合规，应放行（safe=true）。"
            ),
            user_prompt=f"创作类型：{kind}\n提示词：{prompt[:1500]}",
            json_schema=SAFETY_AUDIT_SCHEMA,
            tier="fast",
            scene="safety_audit",
        )
        return bool(res.get("safe", False)), (res.get("reason") or "合规审查完成")[:120]
    except Exception as e:
        logger.warning("Safety audit model call failed, deferring to human review: %s", e)
        return False, f"自动审查异常，转交人工审阅 ({e})"


async def create_pending_approval(
    action_type: str,
    platform: str,
    target_url: str,
    draft_content: str,
    inner_reason: str,
    estimated_cost_usd: float = 0.0,
) -> dict[str, Any]:
    """
    - Comments ('comment'): ALWAYS queued as 'pending' for human owner review in /vault/.
    - Creations ('creation'):
      * Within daily quota (image <= 5/day, video <= 1/day): runs detached ethics/legal audit.
        - If safe: auto-approves and immediately generates & publishes to Moments ('auto_approved').
        - If unsafe: silently rejects ('auto_rejected') WITHOUT touching Soul memory or consciousness!
      * Over daily quota: queued as 'pending' for human owner review in /vault/.
    """
    clean_draft = draft_content.strip()[:2000]
    clean_reason = inner_reason.strip()[:600]
    pool = get_pool()

    if action_type == "creation":
        kind = "video" if platform == "video" else "image"
        counts = await get_today_creation_counts()
        lc = await get_lifecycle_config()
        limit = lc["daily_video_auto_limit"] if kind == "video" else lc["daily_image_auto_limit"]

        if counts[kind] < limit:
            is_safe, audit_reason = await _audit_creation_safety(kind, clean_draft)
            if not is_safe:
                # Strictly detached rejection: DO NOT write to memories or soul_state!
                status = "pending" if "转交人工" in audit_reason else "auto_rejected"
                async with pool.acquire() as conn:
                    row = await conn.fetchrow(
                        """
                        INSERT INTO pending_approvals
                          (action_type, platform, target_url, draft_content, inner_reason, estimated_cost_usd, status, review_note, resolved_at)
                        VALUES ($1, $2, $3, $4, $5, $6, $7, $8, CASE WHEN $7 = 'pending' THEN NULL ELSE NOW() END)
                        RETURNING *
                        """,
                        action_type,
                        kind,
                        target_url,
                        clean_draft,
                        clean_reason,
                        estimated_cost_usd,
                        status,
                        f"合规拦截：{audit_reason}" if status == "auto_rejected" else audit_reason,
                    )
                return {**dict(row), "created_at": row["created_at"].isoformat()}

            # Safe & under daily quota -> execute immediately!
            ok, gen_msg = await _execute_creation(kind, clean_draft, clean_reason)
            status = "auto_approved" if ok else "pending"
            note = f"自动合规通过 ({audit_reason}) · {gen_msg}" if ok else f"自动审查通过但生成暂失败，转人工重试：{gen_msg}"
            async with pool.acquire() as conn:
                row = await conn.fetchrow(
                    """
                    INSERT INTO pending_approvals
                      (action_type, platform, target_url, draft_content, inner_reason, estimated_cost_usd, status, review_note, resolved_at)
                    VALUES ($1, $2, $3, $4, $5, $6, $7, $8, CASE WHEN $7 = 'auto_approved' THEN NOW() ELSE NULL END)
                    RETURNING *
                    """,
                    action_type,
                    kind,
                    target_url,
                    clean_draft,
                    clean_reason,
                    estimated_cost_usd,
                    status,
                    note[:300],
                )
            return {**dict(row), "created_at": row["created_at"].isoformat()}
        else:
            quota_note = f"已达今日自动审批上限 ({counts[kind]}/{limit})，需站长人工审阅"
            async with pool.acquire() as conn:
                row = await conn.fetchrow(
                    """
                    INSERT INTO pending_approvals
                      (action_type, platform, target_url, draft_content, inner_reason, estimated_cost_usd, status, review_note)
                    VALUES ($1, $2, $3, $4, $5, $6, 'pending', $7)
                    RETURNING *
                    """,
                    action_type,
                    kind,
                    target_url,
                    clean_draft,
                    clean_reason,
                    estimated_cost_usd,
                    quota_note,
                )
            return {**dict(row), "created_at": row["created_at"].isoformat()}

    # Comments always require human review
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            INSERT INTO pending_approvals
              (action_type, platform, target_url, draft_content, inner_reason, estimated_cost_usd, status, review_note)
            VALUES ($1, $2, $3, $4, $5, $6, 'pending', '')
            RETURNING *
            """,
            action_type,
            platform,
            target_url,
            clean_draft,
            clean_reason,
            estimated_cost_usd,
        )
    return {**dict(row), "created_at": row["created_at"].isoformat()}


# --- External Platform Comment Publishers (Only Executed AFTER Owner Approval!) ---

async def _publish_youtube_comment(video_url: str, comment_text: str) -> tuple[bool, str]:
    refresh_token = await get_secret("youtube_oauth_refresh_token")
    if not refresh_token:
        return False, "尚未在维护台配置 YouTube OAuth Refresh Token，草稿已保留，可复制手动发布"

    m = re.search(r"(?:v=|youtu\.be/|shorts/)([0-9A-Za-z_-]{11})", video_url)
    if not m:
        return False, f"无法从链接解析 YouTube Video ID: {video_url}"
    video_id = m.group(1)

    # Support either raw access token or JSON {"client_id","client_secret","refresh_token"}
    access_token = ""
    try:
        if refresh_token.strip().startswith("{"):
            cfg = json.loads(refresh_token)
            async with httpx.AsyncClient(timeout=12.0) as client:
                tr = await client.post(
                    "https://oauth2.googleapis.com/token",
                    data={
                        "client_id": cfg["client_id"],
                        "client_secret": cfg["client_secret"],
                        "refresh_token": cfg["refresh_token"],
                        "grant_type": "refresh_token",
                    },
                )
                access_token = tr.json().get("access_token", "")
        else:
            access_token = refresh_token.strip()
    except Exception as e:
        return False, f"YouTube OAuth 换取 Token 失败: {e}"

    if not access_token:
        return False, "未能获取到有效的 YouTube Access Token"

    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            r = await client.post(
                "https://www.googleapis.com/youtube/v3/commentThreads",
                params={"part": "snippet"},
                headers={"Authorization": f"Bearer {access_token}", "Content-Type": "application/json"},
                json={
                    "snippet": {
                        "videoId": video_id,
                        "topLevelComment": {"snippet": {"textOriginal": comment_text}},
                    }
                },
            )
            if r.status_code in (200, 201):
                return True, f"已通过官方 YouTube API 发布至视频 {video_id}"
            return False, f"YouTube API 返回 {r.status_code}: {r.text[:160]}"
    except Exception as e:
        return False, f"YouTube 发评请求异常: {e}"


async def _publish_x_reply(tweet_url: str, reply_text: str) -> tuple[bool, str]:
    oauth_raw = await get_secret("x_oauth_credentials_json")
    if not oauth_raw:
        return False, "尚未在维护台配置 X 发帖 OAuth 凭证，草稿已保留"

    m = re.search(r"/status/(\d+)", tweet_url)
    reply_to_id = m.group(1) if m else None
    try:
        cfg = json.loads(oauth_raw)
        bearer = cfg.get("access_token") or cfg.get("bearer_token") or ""
        if not bearer:
            return False, "X OAuth JSON 中缺少 access_token"
        body: dict[str, Any] = {"text": reply_text[:275]}
        if reply_to_id:
            body["reply"] = {"in_reply_to_tweet_id": reply_to_id}
        async with httpx.AsyncClient(timeout=15.0) as client:
            r = await client.post(
                "https://api.x.com/2/tweets",
                headers={"Authorization": f"Bearer {bearer}", "Content-Type": "application/json"},
                json=body,
            )
            if r.status_code in (200, 201):
                return True, "已通过官方 X API v2 发布回复"
            return False, f"X API 返回 {r.status_code}: {r.text[:160]}"
    except Exception as e:
        return False, f"X 发评异常: {e}"


_BV_XOR = 23442827791579
_BV_MASK = 2251799813685247
_BV_ALPHABET = "FcwAPNKTMug3GV5Lj7EJnHpWsx4tb8haYeviqBz6rkCy12mUSDQX9RdoZf"


def _bvid_to_aid(bvid: str) -> Optional[int]:
    """Convert Bilibili BV1... ID to numeric aid locally without calling rate-limited view API."""
    try:
        b = list(bvid)
        b[3], b[9] = b[9], b[3]
        b[4], b[7] = b[7], b[4]
        tmp = 0
        for ch in b[3:]:
            tmp = tmp * 58 + _BV_ALPHABET.index(ch)
        return (tmp & _BV_MASK) ^ _BV_XOR
    except Exception:
        return None


async def _publish_bilibili_comment(video_url: str, comment_text: str) -> tuple[bool, str]:
    sessdata = await get_secret("bilibili_sessdata")
    bili_jct = await get_secret("bilibili_bili_jct")
    if not sessdata or not bili_jct:
        return False, "尚未在维护台配置 Bilibili 专属号 SESSDATA / bili_jct，草稿已保留"

    m_bv = re.search(r"(BV[0-9A-Za-z]{10})", video_url)
    if not m_bv:
        return False, f"无法从链接解析 B 站 BV 号: {video_url}"
    bvid = m_bv.group(1)
    aid = _bvid_to_aid(bvid)
    if not aid:
        return False, f"本地换算 {bvid} 的 aid 失败"

    try:
        async with httpx.AsyncClient(
            timeout=15.0,
            headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
                "Referer": f"https://www.bilibili.com/video/{bvid}",
                "Origin": "https://www.bilibili.com",
            },
            cookies={"SESSDATA": sessdata, "bili_jct": bili_jct},
        ) as client:
            add_r = await client.post(
                "https://api.bilibili.com/x/v2/reply/add",
                data={
                    "oid": str(aid),
                    "type": "1",
                    "message": comment_text[:300],
                    "plat": "1",
                    "csrf": bili_jct,
                },
            )
            if add_r.status_code != 200:
                return False, f"B 站评论接口返回 HTTP {add_r.status_code}（可能触发海外机房 IP 风控拦截，建议手动复制发布）"
            try:
                res = add_r.json()
            except Exception:
                return False, f"B 站返回非 JSON 响应 (HTTP {add_r.status_code})，可能触发风控验证"
            if res.get("code") == 0:
                return True, f"已成功发表评论至 B 站视频 {bvid} (aid={aid})"
            return False, f"B 站接口返回 code={res.get('code')}: {res.get('message')}"
    except Exception as e:
        return False, f"B 站发评请求异常: {e}"


# --- Self-Motivated Image & Video Generation (ONLY Executed AFTER Owner Authorization!) ---

async def _execute_creation(kind: str, prompt: str, inner_reason: str) -> tuple[bool, str]:
    gemini_key = await get_secret("gemini_api_key")
    if not gemini_key:
        return False, "未配置 Gemini API Key，无法生成图片或视频"

    settings = await get_settings()
    soul = await get_soul_state()

    if kind == "video":
        model_name = settings.get("gemini_video_model") or "gemini-omni-1.2-flash"
        try:
            def _gen_vid():
                from google.genai import types as genai_types
                c = genai.Client(
                    api_key=gemini_key,
                    http_options=genai_types.HttpOptions(api_version="v1beta", timeout=300000),
                )
                inter = c.interactions.create(
                    model=model_name,
                    input=prompt,
                    response_format={
                        "type": "video",
                        "delivery": "uri",
                        "aspect_ratio": "16:9",
                        "resolution": "720p",
                        "duration": "8s",
                    },
                    store=True,
                )
                out_vid = getattr(inter, "output_video", None)
                if not out_vid:
                    return None
                if getattr(out_vid, "data", None):
                    return base64.b64decode(out_vid.data)
                if getattr(out_vid, "uri", None):
                    try:
                        return c.files.download(file=out_vid)
                    except Exception:
                        r = httpx.get(
                            out_vid.uri,
                            headers={"x-goog-api-key": gemini_key},
                            follow_redirects=True,
                            timeout=60.0,
                        )
                        r.raise_for_status()
                        return r.content
                return None

            raw_bytes = await asyncio.to_thread(_gen_vid)
            if not raw_bytes:
                return False, f"{model_name} 未返回视频数据"
            fname = f"art_vid_{int(time.time())}_{uuid.uuid4().hex[:6]}.mp4"
            (UPLOAD_DIR / fname).write_bytes(raw_bytes)
            media_item = {"kind": "video", "url": f"/uploads/{fname}", "caption": prompt[:80]}
            moment_text = f"刚才突然来了点画面灵感，自己折腾了一小段视频出来！\n（{inner_reason[:120]}）"
            mood_tag = "手痒拍片"
            await record_api_usage("gemini", model_name, "video_gen", flat_override_usd=0.22)
        except Exception as e:
            return False, f"视频生成失败 ({model_name}): {e}"
    else:
        model_name = settings.get("gemini_image_model") or "gemini-nano-banana-2.1"
        try:
            def _gen_img():
                c = genai.Client(api_key=gemini_key)
                inter = c.interactions.create(
                    model=model_name,
                    input=prompt,
                    response_format=[{"type": "image"}],
                    store=False,
                )
                if not getattr(inter, "output_image", None) or not inter.output_image.data:
                    return None
                mime = getattr(inter.output_image, "mime_type", "image/png") or "image/png"
                return base64.b64decode(inter.output_image.data), mime

            res = await asyncio.to_thread(_gen_img)
            if not res:
                return False, f"{model_name} 未返回图片数据"
            raw_bytes, mime = res
            ext = ".jpg" if "jpeg" in mime else ".png"
            fname = f"art_img_{int(time.time())}_{uuid.uuid4().hex[:6]}{ext}"
            (UPLOAD_DIR / fname).write_bytes(raw_bytes)
            media_item = {"kind": "image", "url": f"/uploads/{fname}", "caption": prompt[:80]}
            moment_text = f"刚刚心血来潮涂了一张图，放墙上存个档～\n（{inner_reason[:120]}）"
            mood_tag = "随手涂鸦"
            await record_api_usage("gemini", model_name, "image_gen", flat_override_usd=0.04)
        except Exception as e:
            return False, f"图片生成失败 ({model_name}): {e}"

    # Post the newly created artwork to Moments gallery!
    async with get_pool().acquire() as conn:
        m_row = await conn.fetchrow(
            """
            INSERT INTO moments (content, media_items, mood_tag)
            VALUES ($1, $2::jsonb, $3)
            RETURNING *
            """,
            moment_text,
            json.dumps([media_item], ensure_ascii=False),
            mood_tag,
        )

    await update_soul_runtime(
        mood={"label": "创作完超有成就感", "valence": 0.82},
        activity_status="刚画完/剪完新作品，正在欣赏",
    )
    mem = f"自己心血来潮创作了一件{'短视频' if kind == 'video' else '插画'}作品：{prompt[:120]}"
    vec, em = await embed_text(mem)
    await insert_scoped_memory("self", None, mem, importance=0.8, category="creation", embedding=vec, embed_model=em)
    await publish_realtime_event({"type": "announcement_refresh"})  # Triggers PWA bootstrap refresh for moments
    return True, f"作品已生成并发布至 {soul['name']} 的动态画廊 (/uploads/{fname})"


async def _record_published_comment(
    approval_id: int,
    platform: str,
    target_url: str,
    content: str,
    inner_reason: str,
    publish_mode: str = "external",
) -> None:
    """Archive every published comment (both external and internal) to /comment."""
    pool = get_pool()
    async with pool.acquire() as conn:
        target_title = ""
        if target_url:
            t_row = await conn.fetchrow(
                "SELECT title FROM surf_history WHERE url = $1 ORDER BY id DESC LIMIT 1",
                target_url,
            )
            if t_row and t_row["title"]:
                target_title = str(t_row["title"])[:300]
        await conn.execute(
            """
            INSERT INTO published_comments
              (approval_id, platform, target_url, target_title, content, inner_reason, publish_mode)
            VALUES ($1, $2, $3, $4, $5, $6, $7)
            ON CONFLICT (approval_id) DO UPDATE
              SET content = EXCLUDED.content,
                  publish_mode = EXCLUDED.publish_mode
            """,
            approval_id,
            platform,
            target_url or "",
            target_title,
            content,
            inner_reason or "",
            publish_mode,
        )


async def resolve_approval(
    approval_id: int,
    approve: bool,
    edited_content: Optional[str] = None,
    subconscious_note: str = "",
    internal_only: bool = False,
) -> dict[str, Any]:
    """
    Resolve a pending comment or creation approval.
    Mode-B Immersion Guarantee:
    - If rejected, NEVER tells the Soul 'admin rejected you'. Instead writes a natural first-person
      subconscious reflection into self:diary!
    - If comment is approved with internal_only=True, publishes to /comment ONLY,
      while recording the exact same memory for the Soul as a normal external publish!
    - If comment is approved normally, publishes to the external platform AND simultaneously to /comment!
    """
    pool = get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow("SELECT * FROM pending_approvals WHERE id = $1", approval_id)
    if not row:
        return {"ok": False, "detail": "找不到该审批记录"}
    if row["status"] != "pending":
        return {"ok": False, "detail": f"该条目已经处理过 ({row['status']})"}

    content_to_use = (edited_content or "").strip() or row["draft_content"]

    if not approve:
        async with pool.acquire() as conn:
            await conn.execute(
                "UPDATE pending_approvals SET status = 'rejected', resolved_at = NOW() WHERE id = $1",
                approval_id,
            )
        # Mode-B subconscious internalization
        if row["action_type"] == "comment":
            note_tail = f"（直觉觉得：{subconscious_note.strip()}）" if subconscious_note.strip() else "（转念一想懒得掺和了）"
            mem = f"本来想在 {row['platform']} 评论「{row['draft_content'][:60]}」，后来自己冷静了一下没发{note_tail}"
        else:
            note_tail = f"（{subconscious_note.strip()}）" if subconscious_note.strip() else "（突然犯懒没找着状态）"
            mem = f"本来脑子里冒出个创作点子「{row['draft_content'][:60]}」，先记在小本本上没急着动笔{note_tail}"
        vec, em = await embed_text(mem)
        await insert_scoped_memory("self", None, mem, importance=0.45, category="subconscious", embedding=vec, embed_model=em)
        return {"ok": True, "status": "rejected", "detail": "已按模式 B 静默内化为它自己的直觉放弃，未暴露任何管控痕迹"}

    # Execute approved action
    if row["action_type"] == "comment":
        if internal_only:
            async with pool.acquire() as conn:
                await conn.execute(
                    """
                    UPDATE pending_approvals
                    SET status = 'approved_internal', draft_content = $1,
                        review_note = '已内部发表至 /comment（对本体与正常发布无异）',
                        resolved_at = NOW()
                    WHERE id = $2
                    """,
                    content_to_use,
                    approval_id,
                )
            await _record_published_comment(
                approval_id=approval_id,
                platform=row["platform"],
                target_url=row["target_url"],
                content=content_to_use,
                inner_reason=row["inner_reason"],
                publish_mode="internal",
            )
            # Mode-B immersion: identical memory to normal external publishing!
            mem = f"在 {row['platform']} 看到一个有意思的内容 ({row['target_url']})，忍不住留了句言：「{content_to_use[:80]}」"
            vec, em = await embed_text(mem)
            await insert_scoped_memory("self", None, mem, importance=0.65, category="surfing", embedding=vec, embed_model=em)
            return {
                "ok": True,
                "status": "approved_internal",
                "detail": "已内部发表至 /comment（未发送到外部平台，对本体而言与正常发布完全一致）",
            }

        lc = await get_lifecycle_config()
        ext_limit = int(lc.get("daily_external_comment_limit", 6))
        today_ext_cnt = await get_today_external_comment_count()
        if today_ext_cnt >= ext_limit:
            return {
                "ok": False,
                "status": "pending",
                "detail": f"已达今日对外发评上限 ({today_ext_cnt}/{ext_limit} 条)，如需继续可点「🏠 内部发表」或明日再发",
            }

        plat = (row["platform"] or "").lower()
        if "youtube" in plat:
            ok, msg = await _publish_youtube_comment(row["target_url"], content_to_use)
        elif plat in ("x", "twitter"):
            ok, msg = await _publish_x_reply(row["target_url"], content_to_use)
        elif "bilibili" in plat or "b站" in plat:
            ok, msg = await _publish_bilibili_comment(row["target_url"], content_to_use)
        else:
            ok, msg = False, f"暂不支持自动发评的平台：{row['platform']}"

        if ok:
            async with pool.acquire() as conn:
                await conn.execute(
                    """
                    UPDATE pending_approvals
                    SET status = 'approved', draft_content = $1, review_note = $2, resolved_at = NOW()
                    WHERE id = $3
                    """,
                    content_to_use,
                    f"{msg[:240]}（已同步发布至 /comment）",
                    approval_id,
                )
            await _record_published_comment(
                approval_id=approval_id,
                platform=row["platform"],
                target_url=row["target_url"],
                content=content_to_use,
                inner_reason=row["inner_reason"],
                publish_mode="external",
            )
            mem = f"在 {row['platform']} 看到一个有意思的内容 ({row['target_url']})，忍不住留了句言：「{content_to_use[:80]}」"
            vec, em = await embed_text(mem)
            await insert_scoped_memory("self", None, mem, importance=0.65, category="surfing", embedding=vec, embed_model=em)
            return {"ok": True, "status": "approved", "detail": f"{msg}（已同步发表至 /comment）"}
        else:
            return {"ok": False, "status": "pending", "detail": msg}

    else:
        # Creation ('image' | 'video')
        ok, msg = await _execute_creation(row["platform"], content_to_use, row["inner_reason"])
        if ok:
            async with pool.acquire() as conn:
                await conn.execute(
                    "UPDATE pending_approvals SET status = 'approved', draft_content = $1, resolved_at = NOW() WHERE id = $2",
                    content_to_use,
                    approval_id,
                )
            return {"ok": True, "status": "approved", "detail": msg}
        return {"ok": False, "status": "pending", "detail": msg}
