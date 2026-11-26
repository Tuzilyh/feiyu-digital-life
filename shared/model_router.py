import asyncio
import base64
import json
import logging
from pathlib import Path
from typing import Any, Optional

import httpx
from google import genai
from google.genai import types as genai_types
from openai import AsyncOpenAI

from shared.db import get_secret, get_settings
from shared.usage_tracker import extract_gemini_usage, extract_openai_usage, record_api_usage

logger = logging.getLogger("digital_life.router")


class ModelNotConfiguredError(Exception):
    """Raised when neither Gemini nor OpenAI API key is configured yet."""


async def get_provider_clients():
    gemini_key = await get_secret("gemini_api_key")
    openai_key = await get_secret("openai_api_key")
    settings = await get_settings()

    gemini_client = genai.Client(api_key=gemini_key) if gemini_key else None
    openai_base = (settings.get("openai_base_url") or "https://api.openai.com/v1").strip()
    openai_client = AsyncOpenAI(api_key=openai_key, base_url=openai_base, timeout=45.0) if openai_key else None
    return gemini_client, openai_client, settings


async def embed_text(text: str) -> tuple[Optional[list[float]], str]:
    """Generate a 768-dim embedding using Gemini Embedding 2 (preferred) or OpenAI text-embedding-3-small."""
    clean = (text or "").strip()[:2000]
    if not clean:
        return None, ""
    gemini_client, openai_client, _ = await get_provider_clients()

    if gemini_client:
        try:
            def _run_gemini_embed():
                res = gemini_client.models.embed_content(
                    model="gemini-embedding-2",
                    contents=clean,
                    config=genai_types.EmbedContentConfig(output_dimensionality=768),
                )
                return list(res.embeddings[0].values)

            vec = await asyncio.to_thread(_run_gemini_embed)
            await record_api_usage("gemini", "gemini-embedding-2", "embedding", input_tokens=max(1, len(clean) // 2))
            return vec, "gemini-embedding-2"
        except Exception as e:
            logger.warning("Gemini embedding failed, trying fallback: %s", e)

    if openai_client:
        try:
            res = await openai_client.embeddings.create(
                model="text-embedding-3-small",
                input=clean,
                dimensions=768,
            )
            in_t = int(getattr(getattr(res, "usage", None), "prompt_tokens", None) or max(1, len(clean) // 2))
            await record_api_usage("openai", "text-embedding-3-small", "embedding", input_tokens=in_t)
            return list(res.data[0].embedding), "text-embedding-3-small"
        except Exception as e:
            logger.warning("OpenAI embedding failed: %s", e)

    return None, ""


async def analyze_multimodal_with_gemini(
    prompt: str,
    youtube_url: Optional[str] = None,
    local_files: Optional[list[dict[str, str]]] = None,
    remote_image_bytes: Optional[tuple[bytes, str]] = None,
) -> Optional[str]:
    """
    Use Gemini Interactions API (gemini-4-hydrogen) to natively perceive:
    - Public YouTube video URLs (visual frames + audio track)
    - Uploaded images, music/audio files (MP3/WAV/FLAC/M4A/OGG), short videos (MP4/WEBM)
    - Remote cover/tweet images
    """
    gemini_client, openai_client, settings = await get_provider_clients()
    mm_model = settings.get("gemini_multimodal_model") or "gemini-4-hydrogen"

    if gemini_client:
        try:
            def _call_gemini_mm():
                inputs: list[dict[str, Any]] = []
                uploaded_refs = []

                if youtube_url:
                    inputs.append({
                        "type": "video",
                        "uri": youtube_url,
                        "mime_type": "video/mp4",
                    })

                if remote_image_bytes:
                    raw_b, mime = remote_image_bytes
                    inputs.append({
                        "type": "image",
                        "data": base64.b64encode(raw_b).decode("utf-8"),
                        "mime_type": mime,
                    })

                for item in (local_files or []):
                    fpath = Path(item["path"])
                    mime = item["mime_type"]
                    if not fpath.exists():
                        continue
                    size_mb = fpath.stat().st_size / (1024 * 1024)
                    media_kind = "image"
                    if mime.startswith("audio/"):
                        media_kind = "audio"
                    elif mime.startswith("video/"):
                        media_kind = "video"

                    if size_mb <= 14.0 and media_kind in ("image", "audio", "video"):
                        b64 = base64.b64encode(fpath.read_bytes()).decode("utf-8")
                        inputs.append({
                            "type": media_kind,
                            "data": b64,
                            "mime_type": mime,
                        })
                    else:
                        up = gemini_client.files.upload(file=str(fpath))
                        uploaded_refs.append(up)
                        inputs.append({
                            "type": media_kind,
                            "uri": up.uri,
                            "mime_type": up.mime_type or mime,
                        })

                inputs.append({"type": "text", "text": prompt})
                interaction = gemini_client.interactions.create(
                    model=mm_model,
                    system_instruction=(
                        "你是感官视觉与听觉皮层。请直接、细腻地描述你看到的画面细节、角色/人物特征、构图色彩、"
                        "文字内容，或者听到的音乐流派、乐器编配、节奏律动、人声情绪与歌词大意。"
                    ),
                    input=inputs,
                    generation_config={"thinking_level": "low"},
                    store=False,
                )
                return interaction.output_text, extract_gemini_usage(interaction)

            mm_text, (in_t, cache_t, out_t, th_t) = await asyncio.to_thread(_call_gemini_mm)
            await record_api_usage("gemini", mm_model, "multimodal", in_t, cache_t, out_t, th_t)
            return mm_text
        except Exception as e:
            logger.warning("Gemini multimodal perception error: %s", e)

    # Fallback for image-only if only OpenAI key is set
    if openai_client and local_files:
        image_items = [f for f in local_files if f["mime_type"].startswith("image/") and Path(f["path"]).exists()]
        if image_items:
            try:
                content_parts: list[dict[str, Any]] = [{"type": "text", "text": prompt}]
                for img in image_items[:3]:
                    b64 = base64.b64encode(Path(img["path"]).read_bytes()).decode("utf-8")
                    content_parts.append({
                        "type": "image_url",
                        "image_url": {"url": f"data:{img['mime_type']};base64,{b64}"},
                    })
                oai_model = settings.get("openai_chat_model") or "gpt-6.2-sol"
                for candidate in [oai_model, "gpt-4.1", "gpt-4o"]:
                    try:
                        resp = await openai_client.chat.completions.create(
                            model=candidate,
                            messages=[{"role": "user", "content": content_parts}],
                        )
                        return resp.choices[0].message.content
                    except Exception:
                        continue
            except Exception as e:
                logger.warning("OpenAI vision fallback failed: %s", e)

    return None


async def generate_structured_json(
    system_instruction: str,
    user_prompt: str,
    json_schema: dict[str, Any],
    prefer_deep: bool = False,
    tier: Optional[str] = None,
    scene: Optional[str] = None,
) -> dict[str, Any]:
    """
    Hybrid Gemini + OpenAI 3-tier ('fast' | 'chat' | 'deep') structured JSON router
    with automatic cross-provider failover and token/USD usage tracking.
    """
    gemini_client, openai_client, settings = await get_provider_clients()
    if not gemini_client and not openai_client:
        raise ModelNotConfiguredError("尚未配置模型 API Key，请先前往独立维护控制台 (/vault/) 填入 Gemini 或 OpenAI Key。")

    active_tier = tier if tier in ("fast", "chat", "deep") else ("deep" if prefer_deep else "chat")
    active_scene = scene or active_tier
    pref = settings.get("primary_chat_provider", "auto")
    if pref == "gemini":
        order = ["gemini", "openai"]
    elif pref == "openai":
        order = ["openai", "gemini"]
    else:
        order = ["openai", "gemini"] if openai_client else ["gemini", "openai"]

    last_err: Optional[Exception] = None

    for provider in order:
        if provider == "openai" and openai_client:
            if active_tier == "fast":
                configured_model = settings.get("openai_fast_model") or "gpt-6-luna"
                candidates = list(dict.fromkeys([configured_model, "gpt-6-luna", "gpt-4.1-mini", "gpt-4o-mini"]))
            elif active_tier == "deep":
                configured_model = settings.get("openai_deep_model") or "gpt-6.2-astra"
                candidates = list(dict.fromkeys([configured_model, "gpt-6.2-sol", "gpt-4.1", "gpt-4o"]))
            else:
                configured_model = settings.get("openai_chat_model") or "gpt-6.2-sol"
                candidates = list(dict.fromkeys([configured_model, "gpt-6.2-sol", "gpt-4.1", "gpt-4o"]))
            for model_name in candidates:
                try:
                    resp = await openai_client.chat.completions.create(
                        model=model_name,
                        messages=[
                            {"role": "system", "content": system_instruction + "\n\n请严格按照给定的 JSON 格式输出，只输出合法 JSON 对象。"},
                            {"role": "user", "content": user_prompt},
                        ],
                        response_format={"type": "json_object"},
                    )
                    in_t, cache_t, out_t, th_t = extract_openai_usage(resp)
                    await record_api_usage("openai", model_name, active_scene, in_t, cache_t, out_t, th_t)
                    raw_text = resp.choices[0].message.content or "{}"
                    return json.loads(raw_text)
                except Exception as e:
                    last_err = e
                    logger.warning("OpenAI model %s failed (%s), trying next...", model_name, e)

        elif provider == "gemini" and gemini_client:
            if active_tier == "fast":
                gem_model = settings.get("gemini_fast_model") or "gemini-3.5-flash-lite"
                gem_candidates = list(dict.fromkeys([gem_model, "gemini-3.8-flash", "gemini-4-hydrogen"]))
            elif active_tier == "deep":
                gem_model = settings.get("gemini_deep_model") or "gemini-4-hydrogen"
                gem_candidates = list(dict.fromkeys([gem_model, "gemini-4-hydrogen", "gemini-3.8-flash"]))
            else:
                gem_model = settings.get("gemini_chat_model") or "gemini-4-hydrogen"
                gem_candidates = list(dict.fromkeys([gem_model, "gemini-4-hydrogen", "gemini-3.8-flash"]))

            for model_name in gem_candidates:
                try:
                    def _call_gem(m=model_name):
                        kwargs: dict[str, Any] = {
                            "model": m,
                            "system_instruction": system_instruction,
                            "input": user_prompt,
                            "response_format": {
                                "type": "text",
                                "mime_type": "application/json",
                                "schema": json_schema,
                            },
                            "store": False,
                        }
                        # Apply cost-controlled thinking levels (flash-lite skips heavy thinking)
                        if "flash-lite" not in m:
                            kwargs["generation_config"] = {
                                "thinking_level": "medium" if active_tier == "deep" else "low"
                            }
                        interaction = gemini_client.interactions.create(**kwargs)
                        return interaction.output_text, extract_gemini_usage(interaction)

                    raw_text, (in_t, cache_t, out_t, th_t) = await asyncio.to_thread(_call_gem)
                    await record_api_usage("gemini", model_name, active_scene, in_t, cache_t, out_t, th_t)
                    return json.loads(raw_text or "{}")
                except Exception as e:
                    last_err = e
                    logger.warning("Gemini model %s failed (%s), trying next...", model_name, e)

    raise RuntimeError(f"所有已配置的模型调用均失败: {last_err}")


# --- Live Connectivity Testers for Standalone Vault Admin Page ---

async def test_gemini_connection(override_key: Optional[str] = None) -> dict[str, Any]:
    key = (override_key or "").strip() or await get_secret("gemini_api_key")
    if not key:
        return {"ok": False, "detail": "未填写 Gemini API Key"}
    settings = await get_settings()
    model_name = settings.get("gemini_chat_model") or "gemini-4-hydrogen"
    try:
        def _ping():
            c = genai.Client(api_key=key)
            inter = c.interactions.create(
                model=model_name,
                input="Reply with the single word PONG.",
                store=False,
            )
            return inter.output_text

        reply = await asyncio.to_thread(_ping)
        return {"ok": True, "model": model_name, "detail": f"连接成功 ({model_name}): {str(reply).strip()[:40]}"}
    except Exception as e:
        return {"ok": False, "model": model_name, "detail": f"调用失败: {e}"}


async def test_openai_connection(override_key: Optional[str] = None, override_base: Optional[str] = None) -> dict[str, Any]:
    key = (override_key or "").strip() or await get_secret("openai_api_key")
    if not key:
        return {"ok": False, "detail": "未填写 OpenAI API Key"}
    settings = await get_settings()
    base = (override_base or "").strip() or settings.get("openai_base_url") or "https://api.openai.com/v1"
    configured = settings.get("openai_chat_model") or "gpt-6.2-sol"
    client = AsyncOpenAI(api_key=key, base_url=base, timeout=15.0)
    try:
        for candidate in list(dict.fromkeys([configured, "gpt-6.2-sol", "gpt-4.1", "gpt-4o"])):
            try:
                resp = await client.chat.completions.create(
                    model=candidate,
                    messages=[{"role": "user", "content": "Reply with PONG"}],
                    max_completion_tokens=16,
                )
                txt = (resp.choices[0].message.content or "").strip()[:40]
                note = "" if candidate == configured else f" (自动适配可用模型 {candidate})"
                return {"ok": True, "model": candidate, "detail": f"连接成功{note}: {txt}"}
            except Exception as inner_e:
                last = inner_e
        return {"ok": False, "detail": f"模型调用失败: {last}"}
    except Exception as e:
        return {"ok": False, "detail": f"连接异常: {e}"}


async def test_telegram_connection(override_token: Optional[str] = None, override_chat_id: Optional[str] = None) -> dict[str, Any]:
    token = (override_token or "").strip() or await get_secret("telegram_bot_token")
    chat_id = (override_chat_id or "").strip() or await get_secret("telegram_owner_chat_id")
    if not token:
        return {"ok": False, "detail": "未填写 Telegram Bot Token"}
    async with httpx.AsyncClient(timeout=10.0) as client:
        r = await client.get(f"https://api.telegram.org/bot{token}/getMe")
        data = r.json()
        if not data.get("ok"):
            return {"ok": False, "detail": f"Bot Token 无效: {data.get('description')}"}
        bot_username = data["result"].get("username", "unknown")
        if chat_id:
            send_r = await client.post(
                f"https://api.telegram.org/bot{token}/sendMessage",
                json={
                    "chat_id": chat_id,
                    "text": f"✨ [阿澈 · 维护台连通测试] Bot @{bot_username} 已成功绑定你的通知与审批通道！",
                },
            )
            sdata = send_r.json()
            if not sdata.get("ok"):
                return {"ok": False, "detail": f"Bot @{bot_username} 有效，但向 Chat ID 发送消息失败: {sdata.get('description')}"}
            return {"ok": True, "detail": f"Bot @{bot_username} 验证成功，测试消息已送达你的 Telegram！"}
        return {"ok": True, "detail": f"Bot @{bot_username} 验证有效（尚未填写 Chat ID，未发测试消息）"}
