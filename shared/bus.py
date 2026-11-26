import json
import logging
import os
from typing import Any

import httpx
import redis.asyncio as aioredis

from shared.db import get_secret

logger = logging.getLogger("digital_life.bus")
CHANNEL_NAME = "dl:realtime"


async def publish_realtime_event(event: dict[str, Any]):
    """Publish cross-process event over Redis so Vault Admin actions push live to PWA WebSockets."""
    redis_url = os.environ.get("REDIS_URL", "redis://redis:6379/0")
    try:
        r = aioredis.from_url(redis_url, decode_responses=True)
        try:
            await r.publish(CHANNEL_NAME, json.dumps(event, ensure_ascii=False))
        finally:
            await r.aclose()
    except Exception as e:
        logger.warning("Redis publish error: %s", e)


async def notify_owner_telegram(text: str):
    """Send optional Telegram alert to owner if Bot Token & Chat ID are configured."""
    try:
        token = await get_secret("telegram_bot_token")
        chat_id = await get_secret("telegram_owner_chat_id")
        if not token or not chat_id:
            return
        async with httpx.AsyncClient(timeout=8.0) as client:
            await client.post(
                f"https://api.telegram.org/bot{token}/sendMessage",
                json={"chat_id": chat_id, "text": text},
            )
    except Exception as e:
        logger.warning("Telegram notification skipped: %s", e)
