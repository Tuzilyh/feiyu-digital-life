"""VAPID Web Push Notification Engine (supports iOS PWA, Android PWA, Desktop Browsers)."""
import asyncio
import base64
import json
import os
import logging
from typing import Optional

from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives import serialization
from pywebpush import webpush, WebPushException

from shared.db import get_pool, get_secret, set_secret

logger = logging.getLogger("digital_life.push")


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


async def ensure_vapid_keys() -> tuple[str, str]:
    """Return (private_key_b64url, public_key_b64url), generating & persisting once in encrypted vault_secrets."""
    priv = await get_secret("vapid_private_key")
    pub = await get_secret("vapid_public_key")
    if priv and pub:
        return priv, pub

    private_key = ec.generate_private_key(ec.SECP256R1())
    priv_num = private_key.private_numbers().private_value
    priv_bytes = priv_num.to_bytes(32, byteorder="big")
    pub_bytes = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.X962,
        format=serialization.PublicFormat.UncompressedPoint,
    )
    priv_b64 = _b64url(priv_bytes)
    pub_b64 = _b64url(pub_bytes)
    await set_secret("vapid_private_key", priv_b64)
    await set_secret("vapid_public_key", pub_b64)
    logger.info("Generated and persisted new VAPID keypair for Web Push.")
    return priv_b64, pub_b64


async def save_push_subscription(user_id: int, endpoint: str, p256dh: str, auth: str, device_label: str = ""):
    async with get_pool().acquire() as conn:
        await conn.execute(
            """
            INSERT INTO push_subscriptions (user_id, endpoint, p256dh, auth, device_label)
            VALUES ($1, $2, $3, $4, $5)
            ON CONFLICT (endpoint) DO UPDATE
            SET user_id = EXCLUDED.user_id, p256dh = EXCLUDED.p256dh, auth = EXCLUDED.auth, device_label = EXCLUDED.device_label
            """,
            user_id,
            endpoint.strip(),
            p256dh.strip(),
            auth.strip(),
            device_label.strip()[:60],
        )


async def remove_push_subscription(endpoint: str):
    async with get_pool().acquire() as conn:
        await conn.execute("DELETE FROM push_subscriptions WHERE endpoint = $1", endpoint)


async def send_push_notification(
    title: str,
    body: str,
    target_user_ids: Optional[list[int]] = None,
    exclude_user_id: Optional[int] = None,
    url: str = "/",
    tag: str = "dl-msg",
):
    """Send encrypted VAPID Web Push notifications asynchronously; auto-prune expired endpoints."""
    try:
        priv_key, _ = await ensure_vapid_keys()
        async with get_pool().acquire() as conn:
            if target_user_ids is not None:
                rows = await conn.fetch(
                    "SELECT id, user_id, endpoint, p256dh, auth FROM push_subscriptions WHERE user_id = ANY($1::int[])",
                    target_user_ids,
                )
            else:
                rows = await conn.fetch("SELECT id, user_id, endpoint, p256dh, auth FROM push_subscriptions")

        if not rows:
            return

        payload = json.dumps(
            {
                "title": title[:60],
                "body": body[:160],
                "url": url,
                "tag": tag,
            },
            ensure_ascii=False,
        )

        def _send_one(sub_info: dict):
            webpush(
                subscription_info=sub_info,
                data=payload,
                vapid_private_key=priv_key,
                vapid_claims={"sub": f"mailto:{os.environ.get('VAPID_SUBJECT_EMAIL', 'owner@example.com')}"},
                ttl=3600,
            )

        for r in rows:
            if exclude_user_id is not None and int(r["user_id"]) == int(exclude_user_id):
                continue
            sub_info = {
                "endpoint": r["endpoint"],
                "keys": {"p256dh": r["p256dh"], "auth": r["auth"]},
            }
            try:
                await asyncio.to_thread(_send_one, sub_info)
            except WebPushException as wpe:
                status_code = getattr(getattr(wpe, "response", None), "status_code", None)
                if status_code in (404, 410):
                    await remove_push_subscription(r["endpoint"])
                else:
                    logger.warning("WebPush failed (%s): %s", status_code, wpe)
            except Exception as e:
                logger.warning("WebPush error: %s", e)
    except Exception as e:
        logger.warning("send_push_notification outer error: %s", e)
