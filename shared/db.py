import os
import json
import secrets
from typing import Any, Optional
import asyncpg
from pgvector.asyncpg import register_vector

from shared.config_crypto import encrypt_secret, decrypt_secret, mask_secret
from shared.seed_soul import SEED_SOUL_V0_1, DEFAULT_SETTINGS

_pool: Optional[asyncpg.Pool] = None


async def _init_conn(conn: asyncpg.Connection):
    await register_vector(conn)


async def init_db_pool() -> asyncpg.Pool:
    global _pool
    if _pool is not None:
        return _pool

    db_url = os.environ["DATABASE_URL"]
    # First connect once to ensure vector extension exists before registering type
    raw_conn = await asyncpg.connect(db_url)
    try:
        await raw_conn.execute("CREATE EXTENSION IF NOT EXISTS vector;")
        await _create_schema(raw_conn)
    finally:
        await raw_conn.close()

    _pool = await asyncpg.create_pool(
        db_url,
        min_size=2,
        max_size=10,
        init=_init_conn,
    )
    await _seed_defaults(_pool)
    return _pool


async def close_db_pool():
    global _pool
    if _pool is not None:
        await _pool.close()
        _pool = None


def get_pool() -> asyncpg.Pool:
    if _pool is None:
        raise RuntimeError("Database pool not initialized")
    return _pool


async def _create_schema(conn: asyncpg.Connection):
    await conn.execute("""
    CREATE TABLE IF NOT EXISTS vault_auth (
        id INT PRIMARY KEY DEFAULT 1 CHECK (id = 1),
        password_hash TEXT NOT NULL,
        totp_secret TEXT DEFAULT '',
        totp_enabled BOOLEAN DEFAULT FALSE,
        session_secret TEXT NOT NULL,
        updated_at TIMESTAMPTZ DEFAULT NOW()
    );

    CREATE TABLE IF NOT EXISTS vault_secrets (
        key TEXT PRIMARY KEY,
        encrypted_value TEXT NOT NULL DEFAULT '',
        updated_at TIMESTAMPTZ DEFAULT NOW()
    );

    CREATE TABLE IF NOT EXISTS app_settings (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL,
        updated_at TIMESTAMPTZ DEFAULT NOW()
    );

    CREATE TABLE IF NOT EXISTS users (
        id SERIAL PRIMARY KEY,
        username TEXT UNIQUE NOT NULL,
        display_name TEXT NOT NULL,
        password_hash TEXT NOT NULL,
        avatar_color TEXT NOT NULL DEFAULT '#7c9cbf',
        is_origin_bond BOOLEAN NOT NULL DEFAULT FALSE,
        influence_weight REAL NOT NULL DEFAULT 1.0,
        trust_level REAL NOT NULL DEFAULT 0.45,
        public_impression TEXT NOT NULL DEFAULT '',
        private_notes TEXT NOT NULL DEFAULT '',
        last_seen_at TIMESTAMPTZ DEFAULT NOW(),
        created_at TIMESTAMPTZ DEFAULT NOW()
    );

    CREATE TABLE IF NOT EXISTS invite_codes (
        code TEXT PRIMARY KEY,
        role TEXT NOT NULL DEFAULT 'friend', -- 'origin_bond' | 'friend'
        note TEXT NOT NULL DEFAULT '',
        used_by INT REFERENCES users(id) ON DELETE SET NULL,
        created_at TIMESTAMPTZ DEFAULT NOW(),
        used_at TIMESTAMPTZ
    );

    CREATE TABLE IF NOT EXISTS soul_state (
        id INT PRIMARY KEY DEFAULT 1 CHECK (id = 1),
        name TEXT NOT NULL,
        persona_seed JSONB NOT NULL,
        traits JSONB NOT NULL,
        current_mood JSONB NOT NULL,
        activity_status TEXT NOT NULL,
        taste_graph JSONB NOT NULL DEFAULT '{}'::jsonb,
        updated_at TIMESTAMPTZ DEFAULT NOW()
    );

    CREATE TABLE IF NOT EXISTS messages (
        id BIGSERIAL PRIMARY KEY,
        room_type TEXT NOT NULL CHECK (room_type IN ('dm', 'group')),
        dm_user_id INT REFERENCES users(id) ON DELETE CASCADE,
        sender_type TEXT NOT NULL CHECK (sender_type IN ('user', 'soul')),
        sender_user_id INT REFERENCES users(id) ON DELETE SET NULL,
        sender_name TEXT NOT NULL,
        content TEXT NOT NULL DEFAULT '',
        attachments JSONB NOT NULL DEFAULT '[]'::jsonb,
        link_meta JSONB,
        inner_thought TEXT,
        created_at TIMESTAMPTZ DEFAULT NOW()
    );
    CREATE INDEX IF NOT EXISTS idx_messages_room ON messages (room_type, dm_user_id, created_at DESC);

    CREATE TABLE IF NOT EXISTS memories (
        id BIGSERIAL PRIMARY KEY,
        scope TEXT NOT NULL,
        owner_user_id INT REFERENCES users(id) ON DELETE CASCADE,
        category TEXT NOT NULL DEFAULT 'episodic',
        summary TEXT NOT NULL,
        importance REAL NOT NULL DEFAULT 0.5,
        source_weight REAL NOT NULL DEFAULT 1.0,
        embed_model TEXT DEFAULT '',
        embedding vector(768),
        created_at TIMESTAMPTZ DEFAULT NOW()
    );
    CREATE INDEX IF NOT EXISTS idx_memories_scope ON memories (scope, created_at DESC);

    CREATE TABLE IF NOT EXISTS moments (
        id BIGSERIAL PRIMARY KEY,
        content TEXT NOT NULL,
        media_items JSONB NOT NULL DEFAULT '[]'::jsonb,
        shared_link JSONB,
        mood_tag TEXT NOT NULL DEFAULT '日常',
        likes JSONB NOT NULL DEFAULT '[]'::jsonb,
        comments JSONB NOT NULL DEFAULT '[]'::jsonb,
        created_at TIMESTAMPTZ DEFAULT NOW()
    );

    CREATE TABLE IF NOT EXISTS pending_approvals (
        id BIGSERIAL PRIMARY KEY,
        action_type TEXT NOT NULL CHECK (action_type IN ('comment', 'creation')),
        platform TEXT NOT NULL DEFAULT '',
        target_url TEXT NOT NULL DEFAULT '',
        draft_content TEXT NOT NULL,
        inner_reason TEXT NOT NULL DEFAULT '',
        estimated_cost_usd REAL NOT NULL DEFAULT 0.0,
        status TEXT NOT NULL DEFAULT 'pending',
        review_note TEXT NOT NULL DEFAULT '',
        created_at TIMESTAMPTZ DEFAULT NOW(),
        resolved_at TIMESTAMPTZ
    );
    ALTER TABLE pending_approvals ADD COLUMN IF NOT EXISTS review_note TEXT NOT NULL DEFAULT '';
    ALTER TABLE pending_approvals DROP CONSTRAINT IF EXISTS pending_approvals_status_check;
    ALTER TABLE pending_approvals ADD CONSTRAINT pending_approvals_status_check
        CHECK (status IN ('pending', 'approved', 'approved_internal', 'rejected', 'auto_approved', 'auto_rejected'));

    CREATE TABLE IF NOT EXISTS announcements (
        id BIGSERIAL PRIMARY KEY,
        title TEXT NOT NULL,
        content TEXT NOT NULL,
        pinned BOOLEAN NOT NULL DEFAULT FALSE,
        author_name TEXT NOT NULL DEFAULT '站长',
        created_at TIMESTAMPTZ DEFAULT NOW()
    );

    CREATE TABLE IF NOT EXISTS feedbacks (
        id BIGSERIAL PRIMARY KEY,
        user_id INT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        user_name TEXT NOT NULL,
        category TEXT NOT NULL DEFAULT 'suggestion', -- 'suggestion' | 'bug' | 'note'
        content TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'replied', 'resolved')),
        owner_reply TEXT NOT NULL DEFAULT '',
        replied_at TIMESTAMPTZ,
        created_at TIMESTAMPTZ DEFAULT NOW()
    );
    CREATE INDEX IF NOT EXISTS idx_feedbacks_user ON feedbacks (user_id, created_at DESC);

    CREATE TABLE IF NOT EXISTS surf_history (
        id BIGSERIAL PRIMARY KEY,
        platform TEXT NOT NULL,
        url TEXT NOT NULL,
        title TEXT NOT NULL,
        liked BOOLEAN NOT NULL DEFAULT FALSE,
        interest_score REAL NOT NULL DEFAULT 0.5,
        inner_thought TEXT NOT NULL DEFAULT '',
        drafted_comment BOOLEAN NOT NULL DEFAULT FALSE,
        created_at TIMESTAMPTZ DEFAULT NOW()
    );
    CREATE INDEX IF NOT EXISTS idx_surf_history_url ON surf_history (url, created_at DESC);

    CREATE TABLE IF NOT EXISTS api_usage_logs (
        id BIGSERIAL PRIMARY KEY,
        provider TEXT NOT NULL,
        model TEXT NOT NULL,
        scene TEXT NOT NULL DEFAULT 'chat',
        input_tokens INT NOT NULL DEFAULT 0,
        cached_tokens INT NOT NULL DEFAULT 0,
        output_tokens INT NOT NULL DEFAULT 0,
        thought_tokens INT NOT NULL DEFAULT 0,
        estimated_cost_usd DOUBLE PRECISION NOT NULL DEFAULT 0.0,
        created_at TIMESTAMPTZ DEFAULT NOW()
    );
    CREATE INDEX IF NOT EXISTS idx_api_usage_created ON api_usage_logs (created_at DESC);

    CREATE TABLE IF NOT EXISTS push_subscriptions (
        id BIGSERIAL PRIMARY KEY,
        user_id INT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        endpoint TEXT UNIQUE NOT NULL,
        p256dh TEXT NOT NULL,
        auth TEXT NOT NULL,
        device_label TEXT NOT NULL DEFAULT '',
        created_at TIMESTAMPTZ DEFAULT NOW()
    );
    CREATE INDEX IF NOT EXISTS idx_push_subs_user ON push_subscriptions (user_id);

    CREATE TABLE IF NOT EXISTS interest_subscriptions (
        id BIGSERIAL PRIMARY KEY,
        platform TEXT NOT NULL,           -- 'Bilibili' | 'YouTube' | 'X' | 'Web'
        source_type TEXT NOT NULL,        -- 'bilibili_up' | 'youtube_channel' | 'rss' | 'web_site'
        source_key TEXT UNIQUE NOT NULL,  -- e.g. 'bili:mid:12345' | 'yt:UCxxxx' | 'rss:https://...' | 'web:https://...'
        display_name TEXT NOT NULL,
        url TEXT NOT NULL,
        auto_added BOOLEAN NOT NULL DEFAULT TRUE,
        like_hits INT NOT NULL DEFAULT 1,
        last_checked_at TIMESTAMPTZ,
        created_at TIMESTAMPTZ DEFAULT NOW()
    );

    CREATE TABLE IF NOT EXISTS published_comments (
        id BIGSERIAL PRIMARY KEY,
        approval_id BIGINT UNIQUE,
        platform TEXT NOT NULL,
        target_url TEXT NOT NULL DEFAULT '',
        target_title TEXT NOT NULL DEFAULT '',
        content TEXT NOT NULL,
        inner_reason TEXT NOT NULL DEFAULT '',
        publish_mode TEXT NOT NULL DEFAULT 'external', -- 'external' | 'internal'
        created_at TIMESTAMPTZ DEFAULT NOW()
    );
    CREATE INDEX IF NOT EXISTS idx_published_comments_created ON published_comments (created_at DESC);

    INSERT INTO published_comments (approval_id, platform, target_url, target_title, content, inner_reason, publish_mode, created_at)
    SELECT pa.id,
           pa.platform,
           pa.target_url,
           COALESCE((SELECT sh.title FROM surf_history sh WHERE sh.url = pa.target_url ORDER BY sh.id DESC LIMIT 1), ''),
           pa.draft_content,
           pa.inner_reason,
           CASE WHEN pa.status = 'approved_internal' THEN 'internal' ELSE 'external' END,
           COALESCE(pa.resolved_at, pa.created_at)
    FROM pending_approvals pa
    WHERE pa.action_type = 'comment' AND pa.status IN ('approved', 'approved_internal')
    ON CONFLICT (approval_id) DO NOTHING;
    """)


async def _seed_defaults(pool: asyncpg.Pool):
    async with pool.acquire() as conn:
        # 1. Seed vault_auth from VAULT_BOOTSTRAP_HASH_B64 if empty
        row = await conn.fetchrow("SELECT id FROM vault_auth WHERE id = 1")
        if not row:
            import base64
            b64_hash = os.environ.get("VAULT_BOOTSTRAP_HASH_B64", "")
            bootstrap_hash = base64.b64decode(b64_hash).decode("utf-8") if b64_hash else os.environ.get("VAULT_BOOTSTRAP_HASH", "")
            if bootstrap_hash:
                await conn.execute(
                    "INSERT INTO vault_auth (id, password_hash, session_secret) VALUES (1, $1, $2)",
                    bootstrap_hash,
                    secrets.token_hex(32),
                )

        # 2. Seed default app_settings
        for k, v in DEFAULT_SETTINGS.items():
            await conn.execute(
                "INSERT INTO app_settings (key, value) VALUES ($1, $2) ON CONFLICT (key) DO NOTHING",
                k,
                str(v),
            )

        # 3. Seed Soul v0.1
        soul_row = await conn.fetchrow("SELECT id FROM soul_state WHERE id = 1")
        if not soul_row:
            await conn.execute(
                """
                INSERT INTO soul_state (id, name, persona_seed, traits, current_mood, activity_status, taste_graph)
                VALUES (1, $1, $2::jsonb, $3::jsonb, $4::jsonb, $5, $6::jsonb)
                """,
                SEED_SOUL_V0_1["name"],
                json.dumps(SEED_SOUL_V0_1, ensure_ascii=False),
                json.dumps(SEED_SOUL_V0_1["traits"], ensure_ascii=False),
                json.dumps(SEED_SOUL_V0_1["initial_mood"], ensure_ascii=False),
                SEED_SOUL_V0_1["initial_activity"],
                json.dumps(SEED_SOUL_V0_1["taste_graph"], ensure_ascii=False),
            )

        # 4. Seed initial invite code for Origin Bond (creator) if no invites exist
        inv_count = await conn.fetchval("SELECT COUNT(*) FROM invite_codes")
        if inv_count == 0:
            origin_code = os.environ.get("ORIGIN_INVITE_CODE") or f"ORIGIN-{secrets.token_hex(4).upper()}"
            await conn.execute(
                "INSERT INTO invite_codes (code, role, note) VALUES ($1, 'origin_bond', '创造者专属初始羁绊邀请码 (3.0x 性格影响权重)')",
                origin_code,
            )

        # 5. Seed first Moment if moments table is empty
        mom_count = await conn.fetchval("SELECT COUNT(*) FROM moments")
        if mom_count == 0:
            await conn.execute(
                """
                INSERT INTO moments (content, mood_tag)
                VALUES ($1, $2)
                """,
                "刚搬进这个小窝，信号还挺稳。先泡杯冰水四处转转，有啥好听的歌或者怪视频记得甩给我。",
                "初来乍到",
            )


# --- Secret & Settings Helpers ---

async def set_secret(key: str, plain_value: str):
    enc = encrypt_secret(plain_value.strip()) if plain_value.strip() else ""
    async with get_pool().acquire() as conn:
        await conn.execute(
            """
            INSERT INTO vault_secrets (key, encrypted_value, updated_at)
            VALUES ($1, $2, NOW())
            ON CONFLICT (key) DO UPDATE SET encrypted_value = EXCLUDED.encrypted_value, updated_at = NOW()
            """,
            key,
            enc,
        )


async def get_secret(key: str) -> str:
    async with get_pool().acquire() as conn:
        enc = await conn.fetchval("SELECT encrypted_value FROM vault_secrets WHERE key = $1", key)
    if not enc:
        return ""
    return decrypt_secret(enc)


async def get_all_masked_secrets(keys: list[str]) -> dict[str, dict[str, Any]]:
    async with get_pool().acquire() as conn:
        rows = await conn.fetch("SELECT key, encrypted_value, updated_at FROM vault_secrets WHERE key = ANY($1::text[])", keys)
    found = {}
    for r in rows:
        plain = decrypt_secret(r["encrypted_value"]) if r["encrypted_value"] else ""
        found[r["key"]] = {
            "configured": bool(plain),
            "masked": mask_secret(plain) if plain else "",
            "updated_at": r["updated_at"].isoformat() if r["updated_at"] else None,
        }
    for k in keys:
        if k not in found:
            found[k] = {"configured": False, "masked": "", "updated_at": None}
    return found


async def get_settings() -> dict[str, str]:
    async with get_pool().acquire() as conn:
        rows = await conn.fetch("SELECT key, value FROM app_settings")
    merged = dict(DEFAULT_SETTINGS)
    for r in rows:
        merged[r["key"]] = r["value"]
    return merged


async def update_settings(updates: dict[str, str]):
    async with get_pool().acquire() as conn:
        for k, v in updates.items():
            await conn.execute(
                """
                INSERT INTO app_settings (key, value, updated_at)
                VALUES ($1, $2, NOW())
                ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = NOW()
                """,
                k,
                str(v),
            )


# --- Soul & Strict Hard-Isolated Memory Helpers ---

async def get_soul_state() -> dict[str, Any]:
    async with get_pool().acquire() as conn:
        r = await conn.fetchrow("SELECT * FROM soul_state WHERE id = 1")
    return {
        "name": r["name"],
        "persona_seed": json.loads(r["persona_seed"]) if isinstance(r["persona_seed"], str) else r["persona_seed"],
        "traits": json.loads(r["traits"]) if isinstance(r["traits"], str) else r["traits"],
        "current_mood": json.loads(r["current_mood"]) if isinstance(r["current_mood"], str) else r["current_mood"],
        "activity_status": r["activity_status"],
        "taste_graph": json.loads(r["taste_graph"]) if isinstance(r["taste_graph"], str) else r["taste_graph"],
        "updated_at": r["updated_at"].isoformat() if r["updated_at"] else None,
    }


async def update_soul_runtime(
    mood: Optional[dict] = None,
    activity_status: Optional[str] = None,
    taste_tag: Optional[str] = None,
    taste_delta: float = 0.0,
):
    """Update live mood, activity, and sanitized de-attributed taste graph."""
    async with get_pool().acquire() as conn:
        r = await conn.fetchrow("SELECT current_mood, activity_status, taste_graph FROM soul_state WHERE id = 1")
        cur_mood = json.loads(r["current_mood"]) if isinstance(r["current_mood"], str) else dict(r["current_mood"])
        cur_act = r["activity_status"]
        cur_taste = json.loads(r["taste_graph"]) if isinstance(r["taste_graph"], str) else dict(r["taste_graph"])

        if mood:
            cur_mood.update(mood)
            cur_mood["valence"] = round(max(0.05, min(0.95, float(cur_mood.get("valence", 0.6)))), 3)
            cur_mood["energy"] = round(max(0.05, min(0.98, float(cur_mood.get("energy", 0.7)))), 3)
        if activity_status:
            cur_act = activity_status[:60]
        if taste_tag and abs(taste_delta) > 0.001:
            clean_tag = taste_tag.strip()[:28]
            prev = float(cur_taste.get(clean_tag, 0.5))
            # Bounded drift per interaction to prevent instant brainwashing
            clamped_delta = max(-0.15, min(0.15, taste_delta))
            cur_taste[clean_tag] = round(max(0.0, min(1.0, prev + clamped_delta)), 3)

        await conn.execute(
            """
            UPDATE soul_state
            SET current_mood = $1::jsonb, activity_status = $2, taste_graph = $3::jsonb, updated_at = NOW()
            WHERE id = 1
            """,
            json.dumps(cur_mood, ensure_ascii=False),
            cur_act,
            json.dumps(cur_taste, ensure_ascii=False),
        )


async def fetch_allowed_memories(
    room_type: str,
    current_user_id: int,
    query_embedding: Optional[list[float]] = None,
    embed_model: str = "",
    limit: int = 12,
) -> list[dict[str, Any]]:
    """
    HARD DATABASE-LEVEL PRIVACY SANDBOX:
    - If room_type == 'group': ONLY scopes ('global:soul', 'self:diary', 'public:group') are queried.
      ALL 'dm:*' private memories are physically excluded at the SQL level!
    - If room_type == 'dm': ONLY ('global:soul', 'self:diary', 'public:group', f'dm:{current_user_id}') are queried.
      Other users' DM memories are physically excluded at the SQL level!
    """
    if room_type == "dm":
        allowed_scopes = ["global:soul", "self:diary", "public:group", f"dm:{current_user_id}"]
    else:
        allowed_scopes = ["global:soul", "self:diary", "public:group"]

    async with get_pool().acquire() as conn:
        if query_embedding and embed_model:
            rows = await conn.fetch(
                """
                SELECT id, scope, category, summary, importance, created_at,
                       1 - (embedding <=> $2) AS similarity
                FROM memories
                WHERE scope = ANY($1::text[])
                  AND embed_model = $3
                  AND embedding IS NOT NULL
                ORDER BY (1 - (embedding <=> $2)) * 0.7 + importance * 0.3 DESC
                LIMIT $4
                """,
                allowed_scopes,
                query_embedding,
                embed_model,
                limit,
            )
            if rows:
                return [dict(r) for r in rows]

        # Fallback or supplement with most important & recent allowed memories
        rows = await conn.fetch(
            """
            SELECT id, scope, category, summary, importance, created_at
            FROM memories
            WHERE scope = ANY($1::text[])
            ORDER BY importance DESC, created_at DESC
            LIMIT $2
            """,
            allowed_scopes,
            limit,
        )
        return [dict(r) for r in rows]


async def insert_scoped_memory(
    room_type: str,
    user_id: Optional[int],
    summary: str,
    importance: float = 0.6,
    source_weight: float = 1.0,
    category: str = "episodic",
    embedding: Optional[list[float]] = None,
    embed_model: str = "",
):
    """Write memory strictly into its isolated compartment."""
    if not summary or not summary.strip():
        return
    if room_type == "dm" and user_id is not None:
        scope = f"dm:{user_id}"
        owner_id = user_id
    elif room_type == "self":
        scope = "self:diary"
        owner_id = None
    else:
        scope = "public:group"
        owner_id = None

    async with get_pool().acquire() as conn:
        await conn.execute(
            """
            INSERT INTO memories (scope, owner_user_id, category, summary, importance, source_weight, embed_model, embedding)
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
            """,
            scope,
            owner_id,
            category,
            summary.strip()[:500],
            max(0.1, min(1.0, importance)),
            source_weight,
            embed_model,
            embedding,
        )
