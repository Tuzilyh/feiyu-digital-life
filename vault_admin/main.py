import hmac
import hashlib
import json
import secrets
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Optional

import bcrypt
import pyotp
from fastapi import FastAPI, Request, Response, HTTPException, Depends
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel

from shared.db import (
    init_db_pool,
    close_db_pool,
    get_pool,
    set_secret,
    get_all_masked_secrets,
    get_settings,
    update_settings,
    get_soul_state,
)
from shared.seed_soul import SECRET_KEYS_SCHEMA
from shared.bus import publish_realtime_event
from shared.lifecycle import get_lifecycle_config, is_in_time_window
from shared.usage_tracker import get_usage_dashboard_summary
from shared.model_router import (
    test_gemini_connection,
    test_openai_connection,
    test_telegram_connection,
)
from life_worker.approvals import resolve_approval, get_today_creation_counts
from life_worker.surfer import run_autonomous_surfing
from life_worker.heartbeat import run_proactive_chat, write_thought_moment
from life_worker.dream_loop import run_dream_consolidation

STATIC_DIR = Path(__file__).parent / "static"
COOKIE_NAME = "dl_vault_sess"
SESSION_TTL_SECONDS = 86400 * 7  # 7 days

# In-memory brute-force protection: ip -> {"fails": int, "locked_until": float}
_login_attempts: dict[str, dict[str, float]] = {}
MAX_FAILS = 5
LOCKOUT_SECONDS = 900  # 15 minutes


@asynccontextmanager
async def lifespan(app: FastAPI):
    await init_db_pool()
    yield
    await close_db_pool()


app = FastAPI(title="Digital Life Vault Console", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)


def _client_ip(req: Request) -> str:
    xff = req.headers.get("x-forwarded-for", "")
    if xff:
        return xff.split(",")[0].strip()
    xri = req.headers.get("x-real-ip", "")
    if xri:
        return xri.strip()
    return req.client.host if req.client else "unknown"


def _sign_token(session_secret: str, exp: int) -> str:
    payload = f"vault_owner:{exp}"
    sig = hmac.new(session_secret.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{exp}.{sig}"


def _verify_token(token: str, session_secret: str) -> bool:
    if not token or "." not in token:
        return False
    exp_str, sig = token.split(".", 1)
    try:
        exp = int(exp_str)
    except ValueError:
        return False
    if exp < int(time.time()):
        return False
    expected = _sign_token(session_secret, exp).split(".", 1)[1]
    return hmac.compare_digest(sig, expected)


async def require_vault_owner(req: Request):
    token = req.cookies.get(COOKIE_NAME, "")
    if not token:
        raise HTTPException(status_code=401, detail="未登录维护台")
    async with get_pool().acquire() as conn:
        row = await conn.fetchrow("SELECT session_secret FROM vault_auth WHERE id = 1")
    if not row or not _verify_token(token, row["session_secret"]):
        raise HTTPException(status_code=401, detail="维护会话已过期，请重新验证身份")
    # CSRF check on mutating requests
    if req.method in ("POST", "PUT", "DELETE", "PATCH"):
        if req.headers.get("x-vault-request") != "1":
            raise HTTPException(status_code=403, detail="CSRF 校验失败")
    return True


@app.middleware("http")
async def security_headers_middleware(request: Request, call_next):
    resp: Response = await call_next(request)
    resp.headers["X-Frame-Options"] = "DENY"
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Referrer-Policy"] = "no-referrer"
    resp.headers["Cache-Control"] = "no-store"
    return resp


# --- Auth Endpoints ---

class LoginPayload(BaseModel):
    password: str
    totp_code: Optional[str] = ""


@app.get("/api/auth/status")
async def auth_status(req: Request):
    token = req.cookies.get(COOKIE_NAME, "")
    async with get_pool().acquire() as conn:
        row = await conn.fetchrow("SELECT session_secret, totp_enabled FROM vault_auth WHERE id = 1")
    if not row:
        return {"authenticated": False, "totp_required": False}
    authed = _verify_token(token, row["session_secret"])
    return {"authenticated": authed, "totp_enabled": bool(row["totp_enabled"])}


@app.post("/api/auth/login")
async def vault_login(payload: LoginPayload, req: Request, resp: Response):
    if req.headers.get("x-vault-request") != "1":
        raise HTTPException(status_code=403, detail="非法请求来源")

    ip = _client_ip(req)
    now = time.time()
    rec = _login_attempts.get(ip, {"fails": 0, "locked_until": 0.0})
    if rec["locked_until"] > now:
        rem = int(rec["locked_until"] - now)
        raise HTTPException(status_code=429, detail=f"密码连续错误次数过多，已锁定 {rem} 秒后再试")

    async with get_pool().acquire() as conn:
        auth_row = await conn.fetchrow("SELECT password_hash, totp_secret, totp_enabled, session_secret FROM vault_auth WHERE id = 1")
    if not auth_row:
        raise HTTPException(status_code=500, detail="Vault 认证尚未初始化")

    pw_ok = bcrypt.checkpw(payload.password.encode("utf-8"), auth_row["password_hash"].encode("utf-8"))
    if not pw_ok:
        rec["fails"] = rec.get("fails", 0) + 1
        if rec["fails"] >= MAX_FAILS:
            rec["locked_until"] = now + LOCKOUT_SECONDS
            rec["fails"] = 0
        _login_attempts[ip] = rec
        raise HTTPException(status_code=401, detail="维护主密码错误")

    if auth_row["totp_enabled"] and auth_row["totp_secret"]:
        code = (payload.totp_code or "").strip()
        totp = pyotp.TOTP(auth_row["totp_secret"])
        if not code or not totp.verify(code, valid_window=1):
            rec["fails"] = rec.get("fails", 0) + 1
            if rec["fails"] >= MAX_FAILS:
                rec["locked_until"] = now + LOCKOUT_SECONDS
            _login_attempts[ip] = rec
            raise HTTPException(status_code=401, detail="动态口令 (2FA TOTP) 错误或未填写")

    _login_attempts.pop(ip, None)
    exp = int(now) + SESSION_TTL_SECONDS
    token = _sign_token(auth_row["session_secret"], exp)
    resp.set_cookie(
        key=COOKIE_NAME,
        value=token,
        max_age=SESSION_TTL_SECONDS,
        httponly=True,
        secure=True,
        samesite="strict",
        path="/vault",
    )
    return {"ok": True}


@app.post("/api/auth/logout", dependencies=[Depends(require_vault_owner)])
async def vault_logout(resp: Response):
    # Rotate session_secret so all issued cookies immediately expire
    async with get_pool().acquire() as conn:
        await conn.execute("UPDATE vault_auth SET session_secret = $1, updated_at = NOW() WHERE id = 1", secrets.token_hex(32))
    resp.delete_cookie(COOKIE_NAME, path="/vault")
    return {"ok": True}


class PasswordChangePayload(BaseModel):
    current_password: str
    new_password: str


@app.post("/api/auth/change-password", dependencies=[Depends(require_vault_owner)])
async def change_vault_password(payload: PasswordChangePayload, resp: Response):
    if len(payload.new_password.strip()) < 10:
        raise HTTPException(status_code=400, detail="新主密码长度请至少 10 位")
    async with get_pool().acquire() as conn:
        row = await conn.fetchrow("SELECT password_hash FROM vault_auth WHERE id = 1")
        if not bcrypt.checkpw(payload.current_password.encode("utf-8"), row["password_hash"].encode("utf-8")):
            raise HTTPException(status_code=400, detail="当前主密码验证失败")
        new_hash = bcrypt.hashpw(payload.new_password.strip().encode("utf-8"), bcrypt.gensalt()).decode("utf-8")
        new_sess = secrets.token_hex(32)
        await conn.execute(
            "UPDATE vault_auth SET password_hash = $1, session_secret = $2, updated_at = NOW() WHERE id = 1",
            new_hash,
            new_sess,
        )
    exp = int(time.time()) + SESSION_TTL_SECONDS
    resp.set_cookie(
        key=COOKIE_NAME,
        value=_sign_token(new_sess, exp),
        max_age=SESSION_TTL_SECONDS,
        httponly=True,
        secure=True,
        samesite="strict",
        path="/vault",
    )
    return {"ok": True, "message": "主密码已更新，其余旧会话已全部失效"}


@app.post("/api/auth/totp/setup", dependencies=[Depends(require_vault_owner)])
async def setup_totp():
    secret = pyotp.random_base32()
    uri = pyotp.totp.TOTP(secret).provisioning_uri(name=os.environ.get("VAULT_TOTP_ACCOUNT", "owner@example.com"), issuer_name="DigitalLife-Vault")
    async with get_pool().acquire() as conn:
        await conn.execute("UPDATE vault_auth SET totp_secret = $1 WHERE id = 1", secret)
    return {"secret": secret, "otpauth_uri": uri}


class TotpVerifyPayload(BaseModel):
    code: str
    enable: bool = True


@app.post("/api/auth/totp/toggle", dependencies=[Depends(require_vault_owner)])
async def toggle_totp(payload: TotpVerifyPayload):
    async with get_pool().acquire() as conn:
        row = await conn.fetchrow("SELECT totp_secret FROM vault_auth WHERE id = 1")
        if payload.enable:
            if not row["totp_secret"]:
                raise HTTPException(status_code=400, detail="请先生成 TOTP 密钥")
            if not pyotp.TOTP(row["totp_secret"]).verify(payload.code.strip(), valid_window=1):
                raise HTTPException(status_code=400, detail="6位动态验证码不匹配，请核对手机时间")
            await conn.execute("UPDATE vault_auth SET totp_enabled = TRUE, updated_at = NOW() WHERE id = 1")
            return {"ok": True, "totp_enabled": True}
        else:
            await conn.execute("UPDATE vault_auth SET totp_enabled = FALSE, updated_at = NOW() WHERE id = 1")
            return {"ok": True, "totp_enabled": False}


# --- Dashboard Overview, Secrets & Routing ---

@app.get("/api/dashboard", dependencies=[Depends(require_vault_owner)])
async def get_dashboard():
    schema_keys = [item["key"] for item in SECRET_KEYS_SCHEMA]
    masked_secrets = await get_all_masked_secrets(schema_keys)
    settings = await get_settings()
    soul = await get_soul_state()

    async with get_pool().acquire() as conn:
        users = await conn.fetch(
            "SELECT id, username, display_name, is_origin_bond, influence_weight, trust_level, last_seen_at, created_at FROM users ORDER BY id ASC"
        )
        invites = await conn.fetch(
            """
            SELECT i.code, i.role, i.note, i.used_by, u.display_name AS used_by_name, i.created_at, i.used_at
            FROM invite_codes i
            LEFT JOIN users u ON u.id = i.used_by
            ORDER BY i.created_at DESC
            """
        )
        recent_thoughts = await conn.fetch(
            """
            SELECT id, room_type, sender_name, content, inner_thought, created_at
            FROM messages
            WHERE sender_type = 'soul' AND inner_thought IS NOT NULL AND inner_thought != ''
            ORDER BY id DESC LIMIT 12
            """
        )
        mem_counts = await conn.fetch(
            "SELECT scope, COUNT(*) AS cnt FROM memories GROUP BY scope ORDER BY scope"
        )
        approvals = await conn.fetch(
            "SELECT * FROM pending_approvals ORDER BY CASE WHEN status = 'pending' THEN 0 ELSE 1 END, id DESC LIMIT 40"
        )
        announcements = await conn.fetch(
            "SELECT * FROM announcements ORDER BY pinned DESC, id DESC LIMIT 50"
        )
        feedbacks = await conn.fetch(
            """
            SELECT f.*, u.username
            FROM feedbacks f
            LEFT JOIN users u ON u.id = f.user_id
            ORDER BY CASE WHEN f.status = 'open' THEN 0 ELSE 1 END, f.id DESC
            LIMIT 100
            """
        )
        surf_history = await conn.fetch(
            "SELECT * FROM surf_history ORDER BY id DESC LIMIT 30"
        )
        interest_subs = await conn.fetch(
            "SELECT * FROM interest_subscriptions ORDER BY like_hits DESC, id DESC LIMIT 60"
        )
    today_counts = await get_today_creation_counts()
    usage_summary = await get_usage_dashboard_summary()
    lc = await get_lifecycle_config()
    if is_in_time_window(lc["silent_start"], lc["silent_end"]):
        lc_phase = f"🌙 深睡静默期 ({lc['silent_start']} - {lc['silent_end']}：不回复任何消息，无主动行为)"
    elif is_in_time_window(lc["no_surf_start"], lc["no_surf_end"]):
        lc_phase = f"🛌 休整期 ({lc['no_surf_start']} - {lc['no_surf_end']}：仅被动回复聊天/评论，不冲浪/不主动搭话/不发动态)"
    else:
        lc_phase = "☀️ 完全活跃期（可自主冲浪、主动搭话、写感想动态与正常聊天）"

    return {
        "secret_schema": SECRET_KEYS_SCHEMA,
        "secrets_status": masked_secrets,
        "settings": settings,
        "soul": soul,
        "users": [
            {
                **dict(u),
                "last_seen_at": u["last_seen_at"].isoformat() if u["last_seen_at"] else None,
                "created_at": u["created_at"].isoformat() if u["created_at"] else None,
            }
            for u in users
        ],
        "invites": [
            {
                **dict(iv),
                "created_at": iv["created_at"].isoformat() if iv["created_at"] else None,
                "used_at": iv["used_at"].isoformat() if iv["used_at"] else None,
            }
            for iv in invites
        ],
        "recent_thoughts": [
            {
                **dict(t),
                "created_at": t["created_at"].isoformat() if t["created_at"] else None,
            }
            for t in recent_thoughts
        ],
        "memory_stats": {r["scope"]: r["cnt"] for r in mem_counts},
        "pending_approvals": [
            {
                **dict(a),
                "created_at": a["created_at"].isoformat() if a["created_at"] else None,
                "resolved_at": a["resolved_at"].isoformat() if a["resolved_at"] else None,
            }
            for a in approvals
        ],
        "daily_creation_quota": {
            "image_used": today_counts["image"],
            "image_limit": lc["daily_image_auto_limit"],
            "video_used": today_counts["video"],
            "video_limit": lc["daily_video_auto_limit"],
        },
        "lifecycle_phase": lc_phase,
        "usage_summary": usage_summary,
        "announcements": [
            {
                **dict(an),
                "created_at": an["created_at"].isoformat() if an["created_at"] else None,
            }
            for an in announcements
        ],
        "feedbacks": [
            {
                **dict(fb),
                "created_at": fb["created_at"].isoformat() if fb["created_at"] else None,
                "replied_at": fb["replied_at"].isoformat() if fb["replied_at"] else None,
            }
            for fb in feedbacks
        ],
        "surf_history": [
            {
                **dict(sh),
                "created_at": sh["created_at"].isoformat() if sh["created_at"] else None,
            }
            for sh in surf_history
        ],
        "interest_subscriptions": [
            {
                **dict(sb),
                "last_checked_at": sb["last_checked_at"].isoformat() if sb["last_checked_at"] else None,
                "created_at": sb["created_at"].isoformat() if sb["created_at"] else None,
            }
            for sb in interest_subs
        ],
    }


class SecretsUpdatePayload(BaseModel):
    secrets: dict[str, str]  # Only non-empty values update; "__CLEAR__" clears a secret
    settings: Optional[dict[str, str]] = None


@app.post("/api/secrets", dependencies=[Depends(require_vault_owner)])
async def save_secrets_and_settings(payload: SecretsUpdatePayload):
    valid_keys = {item["key"] for item in SECRET_KEYS_SCHEMA}
    updated_keys = []
    for k, val in payload.secrets.items():
        if k not in valid_keys:
            continue
        if val == "__CLEAR__":
            await set_secret(k, "")
            updated_keys.append(k)
        elif val and val.strip():
            await set_secret(k, val.strip())
            updated_keys.append(k)

    if payload.settings:
        await update_settings(payload.settings)

    return {"ok": True, "updated_secrets": updated_keys}


class TestConnectionPayload(BaseModel):
    target: str  # 'gemini' | 'openai' | 'telegram'
    temp_key: Optional[str] = None
    temp_extra: Optional[str] = None


@app.post("/api/test-connection", dependencies=[Depends(require_vault_owner)])
async def run_connection_test(payload: TestConnectionPayload):
    if payload.target == "gemini":
        return await test_gemini_connection(payload.temp_key)
    elif payload.target == "openai":
        return await test_openai_connection(payload.temp_key, payload.temp_extra)
    elif payload.target == "telegram":
        return await test_telegram_connection(payload.temp_key, payload.temp_extra)
    raise HTTPException(status_code=400, detail="未知测试目标")


# --- Invites, Users & Soul Tuning ---

class CreateInvitePayload(BaseModel):
    role: str = "friend"  # 'origin_bond' | 'friend'
    note: str = ""


@app.post("/api/invites", dependencies=[Depends(require_vault_owner)])
async def create_invite(payload: CreateInvitePayload):
    role = "origin_bond" if payload.role == "origin_bond" else "friend"
    prefix = "ORIGIN" if role == "origin_bond" else "FRIEND"
    code = f"{prefix}-{secrets.token_hex(4).upper()}"
    async with get_pool().acquire() as conn:
        await conn.execute(
            "INSERT INTO invite_codes (code, role, note) VALUES ($1, $2, $3)",
            code,
            role,
            payload.note.strip()[:80],
        )
    return {"ok": True, "code": code}


@app.delete("/api/invites/{code}", dependencies=[Depends(require_vault_owner)])
async def delete_invite(code: str):
    async with get_pool().acquire() as conn:
        await conn.execute("DELETE FROM invite_codes WHERE code = $1 AND used_by IS NULL", code)
    return {"ok": True}


class UserWeightPayload(BaseModel):
    influence_weight: float
    is_origin_bond: bool


@app.post("/api/users/{user_id}/weight", dependencies=[Depends(require_vault_owner)])
async def update_user_weight(user_id: int, payload: UserWeightPayload):
    w = max(0.1, min(10.0, payload.influence_weight))
    async with get_pool().acquire() as conn:
        await conn.execute(
            "UPDATE users SET influence_weight = $1, is_origin_bond = $2 WHERE id = $3",
            w,
            payload.is_origin_bond,
            user_id,
        )
    return {"ok": True}


class SoulUpdatePayload(BaseModel):
    name: str
    core_identity: str
    traits: dict[str, float]
    wake_start: str
    wake_end: str


@app.post("/api/soul", dependencies=[Depends(require_vault_owner)])
async def update_soul_seed(payload: SoulUpdatePayload):
    clean_name = payload.name.strip()[:24] or "阿澈"
    clean_traits = {
        k: round(max(0.05, min(0.95, float(v))), 2)
        for k, v in payload.traits.items()
        if k in ("curiosity", "autonomy", "extraversion", "warmth", "playfulness")
    }
    async with get_pool().acquire() as conn:
        r = await conn.fetchrow("SELECT persona_seed FROM soul_state WHERE id = 1")
        seed = json.loads(r["persona_seed"]) if isinstance(r["persona_seed"], str) else dict(r["persona_seed"])
        seed["name"] = clean_name
        seed["core_identity"] = payload.core_identity.strip()[:800]
        seed["traits"] = clean_traits
        seed.setdefault("daily_rhythm", {})["wake_start"] = payload.wake_start.strip()[:8]
        seed.setdefault("daily_rhythm", {})["wake_end"] = payload.wake_end.strip()[:8]

        await conn.execute(
            """
            UPDATE soul_state
            SET name = $1, persona_seed = $2::jsonb, traits = $3::jsonb, updated_at = NOW()
            WHERE id = 1
            """,
            clean_name,
            json.dumps(seed, ensure_ascii=False),
            json.dumps(clean_traits, ensure_ascii=False),
        )
    return {"ok": True}


# --- Announcements & Friend Feedback Management ---

class AnnouncementCreatePayload(BaseModel):
    title: str
    content: str
    pinned: bool = False
    author_name: str = "站长"


@app.post("/api/announcements", dependencies=[Depends(require_vault_owner)])
async def create_announcement(payload: AnnouncementCreatePayload):
    title = payload.title.strip()[:100]
    content = payload.content.strip()[:4000]
    if not title or not content:
        raise HTTPException(status_code=400, detail="公告标题和内容不能为空")
    async with get_pool().acquire() as conn:
        row = await conn.fetchrow(
            """
            INSERT INTO announcements (title, content, pinned, author_name)
            VALUES ($1, $2, $3, $4)
            RETURNING id, title, content, pinned, author_name, created_at
            """,
            title,
            content,
            payload.pinned,
            (payload.author_name or "站长").strip()[:24],
        )
    ann_dict = {**dict(row), "created_at": row["created_at"].isoformat()}
    await publish_realtime_event({"type": "announcement_new", "announcement": ann_dict})
    return {"ok": True, "announcement": ann_dict}


@app.post("/api/announcements/{ann_id}/pin", dependencies=[Depends(require_vault_owner)])
async def toggle_announcement_pin(ann_id: int):
    async with get_pool().acquire() as conn:
        await conn.execute("UPDATE announcements SET pinned = NOT pinned WHERE id = $1", ann_id)
    await publish_realtime_event({"type": "announcement_refresh"})
    return {"ok": True}


@app.delete("/api/announcements/{ann_id}", dependencies=[Depends(require_vault_owner)])
async def delete_announcement(ann_id: int):
    async with get_pool().acquire() as conn:
        await conn.execute("DELETE FROM announcements WHERE id = $1", ann_id)
    await publish_realtime_event({"type": "announcement_refresh"})
    return {"ok": True}


class FeedbackReplyPayload(BaseModel):
    owner_reply: str
    status: str = "replied"  # 'open' | 'replied' | 'resolved'


@app.post("/api/feedbacks/{fb_id}/reply", dependencies=[Depends(require_vault_owner)])
async def reply_feedback(fb_id: int, payload: FeedbackReplyPayload):
    st = payload.status if payload.status in ("open", "replied", "resolved") else "replied"
    reply_txt = payload.owner_reply.strip()[:2000]
    async with get_pool().acquire() as conn:
        row = await conn.fetchrow(
            """
            UPDATE feedbacks
            SET owner_reply = $1, status = $2, replied_at = NOW()
            WHERE id = $3
            RETURNING id, user_id, status, owner_reply, replied_at
            """,
            reply_txt,
            st,
            fb_id,
        )
    if not row:
        raise HTTPException(status_code=404, detail="该条反馈不存在")
    await publish_realtime_event({
        "type": "feedback_replied",
        "room_type": "dm",  # Scopes push strictly to this user_id in ConnectionHub!
        "dm_user_id": row["user_id"],
        "feedback_id": row["id"],
        "status": row["status"],
        "owner_reply": row["owner_reply"],
        "replied_at": row["replied_at"].isoformat() if row["replied_at"] else None,
    })
    return {"ok": True}


# --- Autonomous Life Actions & Web Approval Queue ---

class ResolveApprovalPayload(BaseModel):
    approve: bool
    edited_content: Optional[str] = None
    subconscious_note: str = ""
    internal_only: bool = False


@app.post("/api/approvals/{approval_id}/resolve", dependencies=[Depends(require_vault_owner)])
async def resolve_pending_item(approval_id: int, payload: ResolveApprovalPayload):
    return await resolve_approval(
        approval_id=approval_id,
        approve=payload.approve,
        edited_content=payload.edited_content,
        subconscious_note=payload.subconscious_note,
        internal_only=payload.internal_only,
    )


class TriggerActionPayload(BaseModel):
    action: str  # 'surf' | 'surf_create' | 'proactive_chat' | 'dream'
    platform: Optional[str] = None


@app.post("/api/life/trigger", dependencies=[Depends(require_vault_owner)])
async def trigger_life_action(payload: TriggerActionPayload):
    act = payload.action
    lc = await get_lifecycle_config()
    if act == "surf":
        return await run_autonomous_surfing(preferred_platform=payload.platform, force_creation_check=False, max_items=lc["surf_max_items"])
    elif act == "surf_create":
        return await run_autonomous_surfing(preferred_platform=payload.platform, force_creation_check=True, max_items=lc["surf_max_items"])
    elif act == "proactive_chat":
        return await run_proactive_chat(force=True)
    elif act == "thought_moment":
        return await write_thought_moment(force=True)
    elif act == "dream":
        return await run_dream_consolidation()
    raise HTTPException(status_code=400, detail="未知触发动作")


class AddSubscriptionPayload(BaseModel):
    platform: str = "Web"
    source_type: str = "rss"  # 'youtube_channel' | 'rss' | 'web_site' | 'bilibili_up'
    display_name: str
    url: str


@app.post("/api/subscriptions", dependencies=[Depends(require_vault_owner)])
async def add_interest_subscription(payload: AddSubscriptionPayload):
    name = payload.display_name.strip()[:60]
    url = payload.url.strip()[:300]
    if not name or not url:
        raise HTTPException(status_code=400, detail="订阅名称和链接不能为空")
    st = payload.source_type if payload.source_type in ("youtube_channel", "rss", "web_site", "bilibili_up") else "rss"
    skey = f"manual:{st}:{url}"
    async with get_pool().acquire() as conn:
        await conn.execute(
            """
            INSERT INTO interest_subscriptions (platform, source_type, source_key, display_name, url, auto_added, like_hits)
            VALUES ($1, $2, $3, $4, $5, FALSE, 2)
            ON CONFLICT (source_key) DO UPDATE SET display_name = EXCLUDED.display_name
            """,
            payload.platform.strip()[:24] or "Web",
            st,
            skey,
            name,
            url,
        )
    return {"ok": True}


@app.delete("/api/subscriptions/{sub_id}", dependencies=[Depends(require_vault_owner)])
async def delete_interest_subscription(sub_id: int):
    async with get_pool().acquire() as conn:
        await conn.execute("DELETE FROM interest_subscriptions WHERE id = $1", sub_id)
    return {"ok": True}


# --- Static Files ---
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/")
async def index():
    return FileResponse(STATIC_DIR / "index.html")
