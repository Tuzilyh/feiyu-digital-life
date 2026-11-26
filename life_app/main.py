import asyncio
import hmac
import hashlib
import json
import os
import secrets
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Optional

import bcrypt
import redis.asyncio as aioredis
from fastapi import (
    FastAPI,
    WebSocket,
    WebSocketDisconnect,
    UploadFile,
    File,
    Request,
    Response,
    HTTPException,
    Depends,
)
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse
from pydantic import BaseModel

from shared.db import init_db_pool, close_db_pool, get_pool, get_settings, get_soul_state
from shared.bus import CHANNEL_NAME, notify_owner_telegram
from shared.push_service import ensure_vapid_keys, save_push_subscription, remove_push_subscription, send_push_notification
from life_app.soul_engine import process_incoming_turn, process_moment_comment_reply

STATIC_DIR = Path(__file__).parent / "static"
UPLOAD_DIR = Path(os.environ.get("UPLOAD_DIR", "/data/uploads"))
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)

USER_COOKIE = "dl_user_sess"
SESSION_TTL = 86400 * 30  # 30 days for seamless PWA install experience

AVATAR_PALETTE = ["#6c8eef", "#e07a5f", "#52b788", "#b5838d", "#f2cc8f", "#4ea8de"]


def _jwt_secret() -> str:
    return os.environ.get("APP_JWT_SECRET", "fallback-dev-secret-override-in-env")


def _create_user_token(user_id: int) -> str:
    exp = int(time.time()) + SESSION_TTL
    payload = f"{user_id}:{exp}"
    sig = hmac.new(_jwt_secret().encode(), payload.encode(), hashlib.sha256).hexdigest()
    return f"{user_id}.{exp}.{sig}"


def _verify_user_token(token: str) -> Optional[int]:
    if not token or token.count(".") != 2:
        return None
    uid_s, exp_s, sig = token.split(".")
    try:
        uid = int(uid_s)
        exp = int(exp_s)
    except ValueError:
        return None
    if exp < int(time.time()):
        return None
    expected = hmac.new(_jwt_secret().encode(), f"{uid}:{exp}".encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, expected):
        return None
    return uid


async def get_current_user(req: Request) -> dict[str, Any]:
    token = req.cookies.get(USER_COOKIE, "")
    uid = _verify_user_token(token)
    if not uid:
        raise HTTPException(status_code=401, detail="请先登录")
    async with get_pool().acquire() as conn:
        row = await conn.fetchrow(
            "SELECT id, username, display_name, avatar_color, is_origin_bond, influence_weight, trust_level FROM users WHERE id = $1",
            uid,
        )
    if not row:
        raise HTTPException(status_code=401, detail="用户不存在")
    return dict(row)


class ConnectionHub:
    """Manages real-time WebSocket connections and enforces strict room privacy."""

    def __init__(self):
        self.clients: dict[int, set[WebSocket]] = {}

    async def register(self, user_id: int, ws: WebSocket):
        await ws.accept()
        self.clients.setdefault(user_id, set()).add(ws)

    def unregister(self, user_id: int, ws: WebSocket):
        if user_id in self.clients:
            self.clients[user_id].discard(ws)
            if not self.clients[user_id]:
                del self.clients[user_id]

    async def broadcast_event(self, event: dict[str, Any]):
        """
        PRIVACY ENFORCEMENT:
        - If event['room_type'] == 'dm', ONLY sockets belonging to event['dm_user_id'] receive it!
        - Group events and global status updates go to all authenticated connected users.
        """
        room_type = event.get("room_type")
        dm_uid = event.get("dm_user_id")

        if room_type == "dm" and dm_uid is not None:
            targets = list(self.clients.get(int(dm_uid), set()))
        else:
            targets = [ws for conns in self.clients.values() for ws in conns]

        dead = []
        payload = json.dumps(event, ensure_ascii=False)
        for ws in targets:
            try:
                await ws.send_text(payload)
            except Exception:
                dead.append(ws)
        for d in dead:
            for uid in list(self.clients.keys()):
                self.unregister(uid, d)


hub = ConnectionHub()


async def _redis_realtime_listener():
    """Subscribe to cross-container Vault events (announcements / feedback replies) and push to WebSockets."""
    redis_url = os.environ.get("REDIS_URL", "redis://redis:6379/0")
    while True:
        try:
            r = aioredis.from_url(redis_url, decode_responses=True)
            pubsub = r.pubsub()
            await pubsub.subscribe(CHANNEL_NAME)
            async for msg in pubsub.listen():
                if msg and msg.get("type") == "message":
                    try:
                        ev = json.loads(msg["data"])
                        await hub.broadcast_event(ev)
                    except Exception:
                        pass
        except asyncio.CancelledError:
            break
        except Exception:
            await asyncio.sleep(3)


@asynccontextmanager
async def lifespan(app: FastAPI):
    await init_db_pool()
    sub_task = asyncio.create_task(_redis_realtime_listener())
    yield
    sub_task.cancel()
    await close_db_pool()


app = FastAPI(title="Digital Life PWA", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)


# --- User Auth (Invite-Only Registration + Login) ---

class RegisterPayload(BaseModel):
    username: str
    display_name: str
    password: str
    invite_code: str


@app.post("/api/auth/register")
async def register_user(payload: RegisterPayload, resp: Response):
    uname = payload.username.strip().lower()
    dname = payload.display_name.strip()
    code = payload.invite_code.strip().upper()
    if not uname or len(uname) < 2 or len(uname) > 24 or not uname.replace("_", "").isalnum():
        raise HTTPException(status_code=400, detail="用户名需为 2~24 位字母、数字或下划线")
    if not dname or len(dname) > 20:
        raise HTTPException(status_code=400, detail="昵称长度需在 1~20 字之间")
    if len(payload.password) < 6:
        raise HTTPException(status_code=400, detail="密码至少 6 位")

    settings = await get_settings()
    max_users = int(settings.get("max_users") or 12)
    creator_w = float(settings.get("creator_influence_weight") or 3.0)
    friend_w = float(settings.get("friend_influence_weight") or 1.0)

    async with get_pool().acquire() as conn:
        async with conn.transaction():
            total = await conn.fetchval("SELECT COUNT(*) FROM users")
            if total >= max_users:
                raise HTTPException(status_code=403, detail=f"小窝人数已达上限 ({max_users} 人)")

            inv = await conn.fetchrow("SELECT code, role, used_by FROM invite_codes WHERE UPPER(code) = $1 FOR UPDATE", code)
            if not inv or inv["used_by"] is not None:
                raise HTTPException(status_code=400, detail="邀请码无效或已被使用")

            exists = await conn.fetchval("SELECT 1 FROM users WHERE username = $1", uname)
            if exists:
                raise HTTPException(status_code=400, detail="该用户名已被注册")

            is_origin = inv["role"] == "origin_bond"
            weight = creator_w if is_origin else friend_w
            trust = 0.85 if is_origin else 0.45
            color = AVATAR_PALETTE[total % len(AVATAR_PALETTE)]
            pw_hash = bcrypt.hashpw(payload.password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")

            user_row = await conn.fetchrow(
                """
                INSERT INTO users (username, display_name, password_hash, avatar_color, is_origin_bond, influence_weight, trust_level)
                VALUES ($1, $2, $3, $4, $5, $6, $7)
                RETURNING id, username, display_name, avatar_color
                """,
                uname,
                dname,
                pw_hash,
                color,
                is_origin,
                weight,
                trust,
            )
            await conn.execute(
                "UPDATE invite_codes SET used_by = $1, used_at = NOW() WHERE code = $2",
                user_row["id"],
                inv["code"],
            )

    tok = _create_user_token(user_row["id"])
    resp.set_cookie(USER_COOKIE, tok, max_age=SESSION_TTL, httponly=True, secure=True, samesite="lax", path="/")
    return {"ok": True, "user": dict(user_row)}


class LoginPayload(BaseModel):
    username: str
    password: str


@app.post("/api/auth/login")
async def login_user(payload: LoginPayload, resp: Response):
    uname = payload.username.strip().lower()
    async with get_pool().acquire() as conn:
        row = await conn.fetchrow(
            "SELECT id, username, display_name, avatar_color, password_hash FROM users WHERE username = $1",
            uname,
        )
    if not row or not bcrypt.checkpw(payload.password.encode("utf-8"), row["password_hash"].encode("utf-8")):
        raise HTTPException(status_code=401, detail="用户名或密码错误")

    tok = _create_user_token(row["id"])
    resp.set_cookie(USER_COOKIE, tok, max_age=SESSION_TTL, httponly=True, secure=True, samesite="lax", path="/")
    return {
        "ok": True,
        "user": {
            "id": row["id"],
            "username": row["username"],
            "display_name": row["display_name"],
            "avatar_color": row["avatar_color"],
        },
    }


@app.post("/api/auth/logout")
async def logout_user(resp: Response):
    resp.delete_cookie(USER_COOKIE, path="/")
    return {"ok": True}


@app.get("/api/bootstrap")
async def bootstrap_state(user: dict[str, Any] = Depends(get_current_user)):
    soul = await get_soul_state()
    async with get_pool().acquire() as conn:
        dm_rows = await conn.fetch(
            """
            SELECT id, room_type, dm_user_id, sender_type, sender_user_id, sender_name, content, attachments, link_meta, created_at
            FROM messages
            WHERE room_type = 'dm' AND dm_user_id = $1
            ORDER BY id DESC LIMIT 60
            """,
            user["id"],
        )
        grp_rows = await conn.fetch(
            """
            SELECT id, room_type, dm_user_id, sender_type, sender_user_id, sender_name, content, attachments, link_meta, created_at
            FROM messages
            WHERE room_type = 'group'
            ORDER BY id DESC LIMIT 80
            """
        )
        moments_rows = await conn.fetch("SELECT * FROM moments ORDER BY id DESC LIMIT 30")
        members = await conn.fetch("SELECT id, display_name, avatar_color FROM users ORDER BY id ASC")
        ann_rows = await conn.fetch("SELECT id, title, content, pinned, author_name, created_at FROM announcements ORDER BY pinned DESC, id DESC LIMIT 30")
        fb_rows = await conn.fetch(
            "SELECT id, category, content, status, owner_reply, replied_at, created_at FROM feedbacks WHERE user_id = $1 ORDER BY id DESC LIMIT 40",
            user["id"],
        )

    def _fmt_msg(r):
        return {
            "id": r["id"],
            "room_type": r["room_type"],
            "dm_user_id": r["dm_user_id"],
            "sender_type": r["sender_type"],
            "sender_user_id": r["sender_user_id"],
            "sender_name": r["sender_name"],
            "content": r["content"],
            "attachments": json.loads(r["attachments"]) if isinstance(r["attachments"], str) else r["attachments"],
            "link_meta": json.loads(r["link_meta"]) if isinstance(r["link_meta"], str) else r["link_meta"],
            "created_at": r["created_at"].isoformat(),
        }

    return {
        "me": {
            "id": user["id"],
            "username": user["username"],
            "display_name": user["display_name"],
            "avatar_color": user["avatar_color"],
            "is_origin_bond": bool(user.get("is_origin_bond")),
        },
        "soul": {
            "name": soul["name"],
            "mood": soul["current_mood"].get("label", "平静"),
            "activity_status": soul["activity_status"],
        },
        "members": [dict(m) for m in members],
        "dm_messages": [_fmt_msg(r) for r in reversed(dm_rows)],
        "group_messages": [_fmt_msg(r) for r in reversed(grp_rows)],
        "announcements": [
            {**dict(a), "created_at": a["created_at"].isoformat()}
            for a in ann_rows
        ],
        "my_feedbacks": [
            {
                **dict(f),
                "created_at": f["created_at"].isoformat(),
                "replied_at": f["replied_at"].isoformat() if f["replied_at"] else None,
            }
            for f in fb_rows
        ],
        "moments": [
            {
                "id": m["id"],
                "content": m["content"],
                "media_items": json.loads(m["media_items"]) if isinstance(m["media_items"], str) else m["media_items"],
                "shared_link": json.loads(m["shared_link"]) if isinstance(m["shared_link"], str) else m["shared_link"],
                "mood_tag": m["mood_tag"],
                "likes": json.loads(m["likes"]) if isinstance(m["likes"], str) else m["likes"],
                "comments": json.loads(m["comments"]) if isinstance(m["comments"], str) else m["comments"],
                "created_at": m["created_at"].isoformat(),
            }
            for m in moments_rows
        ],
    }


# --- Media Upload (Images, Music MP3/FLAC/WAV/OGG/M4A, Videos MP4/WEBM) ---

ALLOWED_PREFIXES = ("image/", "audio/", "video/")
MAX_UPLOAD_BYTES = 35 * 1024 * 1024  # 35 MB


@app.post("/api/upload")
async def upload_media(file: UploadFile = File(...), user: dict[str, Any] = Depends(get_current_user)):
    ct = (file.content_type or "application/octet-stream").lower()
    if not ct.startswith(ALLOWED_PREFIXES):
        raise HTTPException(status_code=400, detail="仅支持上传图片、音频(音乐/语音)或短视频文件")

    data = await file.read()
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="单个文件请控制在 35MB 以内")

    ext = Path(file.filename or "file").suffix.lower()[:10] or ".bin"
    safe_name = f"{int(time.time())}_{uuid.uuid4().hex[:10]}{ext}"
    dest = UPLOAD_DIR / safe_name
    dest.write_bytes(data)

    kind = "image" if ct.startswith("image/") else ("audio" if ct.startswith("audio/") else "video")
    return {
        "ok": True,
        "attachment": {
            "id": safe_name,
            "url": f"/uploads/{safe_name}",
            "mime_type": ct,
            "kind": kind,
            "original_name": (file.filename or safe_name)[:80],
        },
    }


# --- Send Message & Moments Interaction ---

class SendMessagePayload(BaseModel):
    room_type: str  # 'dm' | 'group'
    content: str = ""
    attachments: list[dict[str, str]] = []


@app.post("/api/messages")
async def send_message(payload: SendMessagePayload, user: dict[str, Any] = Depends(get_current_user)):
    room_type = "dm" if payload.room_type == "dm" else "group"
    text = payload.content.strip()
    if not text and not payload.attachments:
        raise HTTPException(status_code=400, detail="消息不能为空")

    clean_atts = []
    local_files_for_ai = []
    for att in payload.attachments[:4]:
        fid = Path(att.get("id", "")).name
        fpath = UPLOAD_DIR / fid
        if fpath.exists():
            clean_atts.append({
                "id": fid,
                "url": f"/uploads/{fid}",
                "mime_type": att.get("mime_type", "application/octet-stream"),
                "kind": att.get("kind", "image"),
                "original_name": att.get("original_name", fid),
            })
            local_files_for_ai.append({
                "path": str(fpath),
                "mime_type": att.get("mime_type", "application/octet-stream"),
                "original_name": att.get("original_name", fid),
            })

    dm_uid = user["id"] if room_type == "dm" else None
    async with get_pool().acquire() as conn:
        row = await conn.fetchrow(
            """
            INSERT INTO messages (room_type, dm_user_id, sender_type, sender_user_id, sender_name, content, attachments)
            VALUES ($1, $2, 'user', $3, $4, $5, $6::jsonb)
            RETURNING id, room_type, dm_user_id, sender_type, sender_user_id, sender_name, content, attachments, link_meta, created_at
            """,
            room_type,
            dm_uid,
            user["id"],
            user["display_name"],
            text[:4000],
            json.dumps(clean_atts, ensure_ascii=False),
        )

    msg_dict = {
        "id": row["id"],
        "room_type": row["room_type"],
        "dm_user_id": row["dm_user_id"],
        "sender_type": "user",
        "sender_user_id": row["sender_user_id"],
        "sender_name": row["sender_name"],
        "content": row["content"],
        "attachments": clean_atts,
        "link_meta": None,
        "created_at": row["created_at"].isoformat(),
    }

    await hub.broadcast_event({
        "type": "new_message",
        "room_type": room_type,
        "dm_user_id": dm_uid,
        "message": msg_dict,
    })

    if room_type == "group":
        asyncio.create_task(
            send_push_notification(
                title=f"🛋️ 小客厅 · {user['display_name']}",
                body=text or "[媒体分享]",
                target_user_ids=None,
                exclude_user_id=user["id"],
                url="/?view=group",
                tag="dl-group",
            )
        )

    # Launch asynchronous Soul perception & response loop
    asyncio.create_task(
        process_incoming_turn(
            room_type=room_type,
            sender_user=user,
            user_message_row=msg_dict,
            local_attachments_for_ai=local_files_for_ai,
            broadcast_fn=hub.broadcast_event,
        )
    )
    return {"ok": True, "message": msg_dict}


@app.post("/api/moments/{moment_id}/like")
async def toggle_moment_like(moment_id: int, user: dict[str, Any] = Depends(get_current_user)):
    async with get_pool().acquire() as conn:
        r = await conn.fetchrow("SELECT likes FROM moments WHERE id = $1", moment_id)
        if not r:
            raise HTTPException(status_code=404, detail="动态不存在")
        likes: list[str] = json.loads(r["likes"]) if isinstance(r["likes"], str) else list(r["likes"])
        dname = user["display_name"]
        if dname in likes:
            likes.remove(dname)
        else:
            likes.append(dname)
        await conn.execute("UPDATE moments SET likes = $1::jsonb WHERE id = $2", json.dumps(likes, ensure_ascii=False), moment_id)
    await hub.broadcast_event({"type": "moment_update", "moment_id": moment_id, "likes": likes})
    return {"ok": True, "likes": likes}


class MomentCommentPayload(BaseModel):
    text: str


@app.post("/api/moments/{moment_id}/comment")
async def comment_on_moment(moment_id: int, payload: MomentCommentPayload, user: dict[str, Any] = Depends(get_current_user)):
    txt = payload.text.strip()[:300]
    if not txt:
        raise HTTPException(status_code=400, detail="评论不能为空")
    now_ts = time.time()
    deduplicated = False
    async with get_pool().acquire() as conn:
        async with conn.transaction():
            r = await conn.fetchrow("SELECT comments FROM moments WHERE id = $1 FOR UPDATE", moment_id)
            if not r:
                raise HTTPException(status_code=404, detail="动态不存在")
            comments: list[dict] = json.loads(r["comments"]) if isinstance(r["comments"], str) else list(r["comments"])
            # Server-side idempotency: ignore accidental double-click duplicates from same author within 10s
            for recent in comments[-4:]:
                if (
                    not recent.get("is_soul")
                    and recent.get("author") == user["display_name"]
                    and recent.get("text") == txt
                    and (now_ts - float(recent.get("ts") or 0)) < 10.0
                ):
                    deduplicated = True
                    break
            if not deduplicated:
                comments.append({
                    "author": user["display_name"],
                    "text": txt,
                    "time": time.strftime("%m-%d %H:%M"),
                    "ts": round(now_ts, 3),
                })
                await conn.execute(
                    "UPDATE moments SET comments = $1::jsonb WHERE id = $2",
                    json.dumps(comments, ensure_ascii=False),
                    moment_id,
                )
    if deduplicated:
        return {"ok": True, "comments": comments, "deduplicated": True}

    await hub.broadcast_event({"type": "moment_update", "moment_id": moment_id, "comments": comments})
    asyncio.create_task(
        process_moment_comment_reply(
            moment_id=moment_id,
            commenter_user=user,
            comment_text=txt,
            broadcast_fn=hub.broadcast_event,
        )
    )
    return {"ok": True, "comments": comments}


# --- Announcements & Friend Feedback (Board Tab) ---

class SubmitFeedbackPayload(BaseModel):
    category: str = "suggestion"  # 'suggestion' | 'bug' | 'note'
    content: str


@app.post("/api/feedbacks")
async def submit_feedback(payload: SubmitFeedbackPayload, user: dict[str, Any] = Depends(get_current_user)):
    txt = payload.content.strip()[:2000]
    if not txt:
        raise HTTPException(status_code=400, detail="反馈内容不能为空")
    cat = payload.category if payload.category in ("suggestion", "bug", "note") else "suggestion"

    async with get_pool().acquire() as conn:
        row = await conn.fetchrow(
            """
            INSERT INTO feedbacks (user_id, user_name, category, content)
            VALUES ($1, $2, $3, $4)
            RETURNING id, category, content, status, owner_reply, replied_at, created_at
            """,
            user["id"],
            user["display_name"],
            cat,
            txt,
        )

    cat_label = {"suggestion": "建议想法", "bug": "问题反馈", "note": "留言"}[cat]
    asyncio.create_task(
        notify_owner_telegram(f"💌 [收到好友反馈]\n来自：{user['display_name']} (@{user['username']})\n类型：{cat_label}\n内容：{txt[:500]}")
    )

    return {
        "ok": True,
        "feedback": {
            **dict(row),
            "created_at": row["created_at"].isoformat(),
            "replied_at": None,
        },
    }


class OwnerAnnouncementPayload(BaseModel):
    title: str
    content: str
    pinned: bool = False


@app.post("/api/announcements")
async def owner_post_announcement(payload: OwnerAnnouncementPayload, user: dict[str, Any] = Depends(get_current_user)):
    if not user.get("is_origin_bond"):
        raise HTTPException(status_code=403, detail="仅站长可发布公告")
    title = payload.title.strip()[:100]
    content = payload.content.strip()[:4000]
    if not title or not content:
        raise HTTPException(status_code=400, detail="公告标题和正文不能为空")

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
            user["display_name"],
        )
    ann_dict = {**dict(row), "created_at": row["created_at"].isoformat()}
    await hub.broadcast_event({"type": "announcement_new", "announcement": ann_dict})
    asyncio.create_task(
        send_push_notification(
            title=f"📢 新公告：{title}",
            body=content[:120],
            target_user_ids=None,
            exclude_user_id=user["id"],
            url="/?view=announcements",
            tag="dl-ann",
        )
    )
    return {"ok": True, "announcement": ann_dict}


# --- Web Push & Native Notification Subscription Endpoints ---

@app.get("/api/push/vapid-key")
async def get_vapid_public_key(user: dict[str, Any] = Depends(get_current_user)):
    _, pub = await ensure_vapid_keys()
    return {"public_key": pub}


class PushSubscribePayload(BaseModel):
    endpoint: str
    keys: dict[str, str]
    device_label: str = ""


@app.post("/api/push/subscribe")
async def subscribe_push(payload: PushSubscribePayload, user: dict[str, Any] = Depends(get_current_user)):
    p256dh = payload.keys.get("p256dh", "")
    auth = payload.keys.get("auth", "")
    if not payload.endpoint or not p256dh or not auth:
        raise HTTPException(status_code=400, detail="推送订阅参数不完整")
    await save_push_subscription(user["id"], payload.endpoint, p256dh, auth, payload.device_label)
    return {"ok": True}


class PushUnsubscribePayload(BaseModel):
    endpoint: str


@app.post("/api/push/unsubscribe")
async def unsubscribe_push(payload: PushUnsubscribePayload, user: dict[str, Any] = Depends(get_current_user)):
    await remove_push_subscription(payload.endpoint)
    return {"ok": True}


@app.post("/api/push/test")
async def test_my_push(user: dict[str, Any] = Depends(get_current_user)):
    await send_push_notification(
        title="🔔 小飞鱼通知已就绪",
        body="以后飞鱼主动找你聊天、回复评论或有新公告时，都会第一时间推送给你！",
        target_user_ids=[user["id"]],
        url="/",
        tag="dl-test",
    )
    return {"ok": True}


@app.delete("/api/announcements/{ann_id}")
async def owner_delete_announcement(ann_id: int, user: dict[str, Any] = Depends(get_current_user)):
    if not user.get("is_origin_bond"):
        raise HTTPException(status_code=403, detail="仅站长可删除公告")
    async with get_pool().acquire() as conn:
        await conn.execute("DELETE FROM announcements WHERE id = $1", ann_id)
    await hub.broadcast_event({"type": "announcement_refresh"})
    return {"ok": True}


# --- Real-Time WebSocket ---

@app.websocket("/ws")
async def websocket_endpoint(ws: WebSocket):
    token = ws.cookies.get(USER_COOKIE, "")
    uid = _verify_user_token(token)
    if not uid:
        await ws.close(code=4401)
        return

    await hub.register(uid, ws)
    try:
        while True:
            data = await ws.receive_text()
            if data == "ping":
                await ws.send_text('{"type":"pong"}')
    except WebSocketDisconnect:
        pass
    finally:
        hub.unregister(uid, ws)


# --- Uploaded Media & PWA Static Assets ---

app.mount("/uploads", StaticFiles(directory=str(UPLOAD_DIR)), name="uploads")
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/manifest.json")
async def pwa_manifest():
    return FileResponse(STATIC_DIR / "manifest.json", media_type="application/manifest+json")


@app.get("/sw.js")
async def service_worker():
    return FileResponse(STATIC_DIR / "sw.js", media_type="application/javascript")


@app.get("/icon-192.svg")
async def pwa_icon():
    return FileResponse(STATIC_DIR / "icon-192.svg", media_type="image/svg+xml")


@app.get("/robots.txt")
async def robots_txt():
    return Response(content="User-agent: *\nDisallow: /\n", media_type="text/plain")


CLIENT_DOWNLOAD_FILES: dict[str, tuple[str, str]] = {
    "xiaofeiyu-windows-1.0.0.exe": ("小飞鱼-Windows-1.0.0.exe", "application/octet-stream"),
    "xiaofeiyu-android-1.0.0.apk": ("小飞鱼-Android-1.0.0.apk", "application/vnd.android.package-archive"),
    "xiaofeiyu-android-1.0.0.zip": ("小飞鱼-Android-1.0.0.zip", "application/zip"),
}


@app.get("/downloads")
@app.get("/downloads/")
async def client_downloads_page():
    return FileResponse(STATIC_DIR / "downloads.html", media_type="text/html")


@app.get("/comment")
@app.get("/comment/")
async def public_comments_page():
    return FileResponse(STATIC_DIR / "comment.html", media_type="text/html")


@app.get("/api/public-comments")
async def list_public_comments(limit: int = 100):
    safe_limit = max(1, min(200, int(limit)))
    soul = await get_soul_state()
    async with get_pool().acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT id, platform, target_url, target_title, content, created_at
            FROM published_comments
            ORDER BY created_at DESC, id DESC
            LIMIT $1
            """,
            safe_limit,
        )
    return {
        "soul_name": soul.get("name") or "飞鱼",
        "comments": [
            {
                "id": r["id"],
                "platform": r["platform"],
                "target_url": r["target_url"],
                "target_title": r["target_title"],
                "content": r["content"],
                "created_at": r["created_at"].isoformat() if r["created_at"] else None,
            }
            for r in rows
        ],
    }


@app.get("/downloads/files/{filename}")
async def download_client_binary(filename: str):
    spec = CLIENT_DOWNLOAD_FILES.get(filename)
    if not spec:
        raise HTTPException(status_code=404, detail="安装包不存在")
    display_name, media_type = spec
    file_path = UPLOAD_DIR / "clients" / filename
    if not file_path.is_file():
        raise HTTPException(status_code=404, detail="安装包文件尚未就绪")
    return FileResponse(path=file_path, media_type=media_type, filename=display_name)


@app.get("/")
async def pwa_root():
    return FileResponse(STATIC_DIR / "index.html")
