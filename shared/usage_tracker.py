"""Token usage & USD cost estimation tracker for Gemini + OpenAI models."""
import logging
from datetime import datetime
from typing import Any

from shared.db import get_pool

logger = logging.getLogger("digital_life.usage")


def _get_model_rates(model: str) -> tuple[float, float, float]:
    """
    Return (input_per_1M_usd, cached_input_per_1M_usd, output_per_1M_usd)
    based on current 2026 official API rate cards.
    """
    m = (model or "").lower()
    now = datetime.now()
    is_dec_2026_or_later = (now.year > 2026) or (now.year == 2026 and now.month >= 12)

    # Gemini 4 family
    if "gemini-4-carbon" in m:
        return (4.00, 0.20, 20.00) if is_dec_2026_or_later else (2.00, 0.10, 10.00)
    if "gemini-4-neon" in m:
        return (3.00, 0.15, 15.00)
    if "gemini-4-argon" in m:
        return (2.00, 0.10, 10.00)
    if "gemini-4-hydrogen" in m:
        return (1.50, 0.075, 7.50)

    # Gemini 3.x Flash / Lite / Embeddings
    if "gemini-3.8-flash" in m:
        return (0.75, 0.0375, 3.75)
    if "flash-lite" in m:
        return (0.10, 0.01, 0.40)
    if "gemini-embedding" in m:
        return (0.15, 0.0, 0.0)

    # OpenAI GPT-6 & legacy 4.x
    if "gpt-6" in m and "astra" in m:
        return (8.00, 0.40, 40.00)
    if "gpt-6" in m and "sol" in m:
        return (2.00, 0.10, 10.00)
    if "gpt-6" in m and "luna" in m:
        return (0.10, 0.01, 0.50)
    if "gpt-4.1-mini" in m or "gpt-4o-mini" in m:
        return (0.40, 0.10, 1.60)
    if "gpt-4" in m:
        return (2.00, 0.50, 8.00)
    if "text-embedding-3-small" in m:
        return (0.02, 0.0, 0.0)

    # Safe default fallback
    return (1.50, 0.075, 7.50)


def estimate_cost_usd(
    model: str,
    input_tokens: int,
    cached_tokens: int,
    output_tokens: int,
    thought_tokens: int = 0,
    flat_override_usd: float | None = None,
) -> float:
    if flat_override_usd is not None:
        return round(float(flat_override_usd), 6)

    in_rate, cache_rate, out_rate = _get_model_rates(model)
    uncached_in = max(0, input_tokens - cached_tokens)
    # Note: Gemini output rate covers both response + thought tokens; OpenAI reasoning is already inside completion_tokens
    billable_out = output_tokens + (thought_tokens if "gemini" in (model or "").lower() else 0)
    cost = (
        (uncached_in / 1_000_000.0) * in_rate
        + (cached_tokens / 1_000_000.0) * cache_rate
        + (billable_out / 1_000_000.0) * out_rate
    )
    return round(cost, 6)


def extract_gemini_usage(interaction: Any) -> tuple[int, int, int, int]:
    """Safely extract (input_tokens, cached_tokens, output_tokens, thought_tokens) from google-genai Interaction."""
    u = getattr(interaction, "usage", None)
    if not u:
        return 0, 0, 0, 0
    in_tok = int(getattr(u, "total_input_tokens", None) or getattr(u, "input_tokens", None) or getattr(u, "prompt_token_count", None) or 0)
    cached_tok = int(getattr(u, "total_cached_tokens", None) or getattr(u, "cached_tokens", None) or getattr(u, "cached_content_token_count", None) or 0)
    out_tok = int(getattr(u, "total_output_tokens", None) or getattr(u, "output_tokens", None) or getattr(u, "candidates_token_count", None) or 0)
    thought_tok = int(getattr(u, "total_thought_tokens", None) or getattr(u, "thought_tokens", None) or getattr(u, "thoughts_token_count", None) or 0)
    return in_tok, cached_tok, out_tok, thought_tok


def extract_openai_usage(resp: Any) -> tuple[int, int, int, int]:
    """Safely extract (input_tokens, cached_tokens, output_tokens, thought_tokens) from OpenAI ChatCompletion."""
    u = getattr(resp, "usage", None)
    if not u:
        return 0, 0, 0, 0
    in_tok = int(getattr(u, "prompt_tokens", None) or 0)
    out_tok = int(getattr(u, "completion_tokens", None) or 0)
    details = getattr(u, "prompt_tokens_details", None)
    cached_tok = int(getattr(details, "cached_tokens", None) or 0) if details else 0
    c_details = getattr(u, "completion_tokens_details", None)
    thought_tok = int(getattr(c_details, "reasoning_tokens", None) or 0) if c_details else 0
    return in_tok, cached_tok, out_tok, thought_tok


async def record_api_usage(
    provider: str,
    model: str,
    scene: str,
    input_tokens: int = 0,
    cached_tokens: int = 0,
    output_tokens: int = 0,
    thought_tokens: int = 0,
    flat_override_usd: float | None = None,
):
    """Persist one API call's token counts & estimated USD cost into PostgreSQL."""
    try:
        cost = estimate_cost_usd(
            model=model,
            input_tokens=input_tokens,
            cached_tokens=cached_tokens,
            output_tokens=output_tokens,
            thought_tokens=thought_tokens,
            flat_override_usd=flat_override_usd,
        )
        async with get_pool().acquire() as conn:
            await conn.execute(
                """
                INSERT INTO api_usage_logs
                  (provider, model, scene, input_tokens, cached_tokens, output_tokens, thought_tokens, estimated_cost_usd)
                VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
                """,
                provider,
                model,
                scene,
                int(input_tokens),
                int(cached_tokens),
                int(output_tokens),
                int(thought_tokens),
                cost,
            )
    except Exception as e:
        logger.warning("Failed to record API usage: %s", e)


async def get_usage_dashboard_summary() -> dict[str, Any]:
    """Aggregate Today (CST), Current Month (CST), By-Scene, By-Model, and Last-14-Days billing stats."""
    async with get_pool().acquire() as conn:
        today_row = await conn.fetchrow(
            """
            SELECT
                COUNT(*) AS calls,
                COALESCE(SUM(input_tokens), 0) AS input_tokens,
                COALESCE(SUM(cached_tokens), 0) AS cached_tokens,
                COALESCE(SUM(output_tokens), 0) AS output_tokens,
                COALESCE(SUM(thought_tokens), 0) AS thought_tokens,
                COALESCE(SUM(estimated_cost_usd), 0.0) AS cost_usd
            FROM api_usage_logs
            WHERE (created_at AT TIME ZONE 'Asia/Shanghai')::date = (NOW() AT TIME ZONE 'Asia/Shanghai')::date
            """
        )
        month_row = await conn.fetchrow(
            """
            SELECT
                COUNT(*) AS calls,
                COALESCE(SUM(input_tokens), 0) AS input_tokens,
                COALESCE(SUM(cached_tokens), 0) AS cached_tokens,
                COALESCE(SUM(output_tokens), 0) AS output_tokens,
                COALESCE(SUM(thought_tokens), 0) AS thought_tokens,
                COALESCE(SUM(estimated_cost_usd), 0.0) AS cost_usd,
                COUNT(DISTINCT (created_at AT TIME ZONE 'Asia/Shanghai')::date) AS active_days
            FROM api_usage_logs
            WHERE date_trunc('month', created_at AT TIME ZONE 'Asia/Shanghai')
                  = date_trunc('month', NOW() AT TIME ZONE 'Asia/Shanghai')
            """
        )
        by_scene_rows = await conn.fetch(
            """
            SELECT
                scene,
                COUNT(*) AS calls,
                COALESCE(SUM(input_tokens), 0) AS input_tokens,
                COALESCE(SUM(cached_tokens), 0) AS cached_tokens,
                COALESCE(SUM(output_tokens + thought_tokens), 0) AS output_tokens,
                COALESCE(SUM(estimated_cost_usd), 0.0) AS cost_usd
            FROM api_usage_logs
            WHERE date_trunc('month', created_at AT TIME ZONE 'Asia/Shanghai')
                  = date_trunc('month', NOW() AT TIME ZONE 'Asia/Shanghai')
            GROUP BY scene
            ORDER BY cost_usd DESC
            """
        )
        by_model_rows = await conn.fetch(
            """
            SELECT
                model,
                COUNT(*) AS calls,
                COALESCE(SUM(input_tokens), 0) AS input_tokens,
                COALESCE(SUM(cached_tokens), 0) AS cached_tokens,
                COALESCE(SUM(output_tokens + thought_tokens), 0) AS output_tokens,
                COALESCE(SUM(estimated_cost_usd), 0.0) AS cost_usd
            FROM api_usage_logs
            WHERE date_trunc('month', created_at AT TIME ZONE 'Asia/Shanghai')
                  = date_trunc('month', NOW() AT TIME ZONE 'Asia/Shanghai')
            GROUP BY model
            ORDER BY cost_usd DESC
            """
        )
        daily_rows = await conn.fetch(
            """
            SELECT
                TO_CHAR((created_at AT TIME ZONE 'Asia/Shanghai')::date, 'YYYY-MM-DD') AS day,
                COUNT(*) AS calls,
                COALESCE(SUM(input_tokens), 0) AS input_tokens,
                COALESCE(SUM(cached_tokens), 0) AS cached_tokens,
                COALESCE(SUM(output_tokens + thought_tokens), 0) AS output_tokens,
                COALESCE(SUM(estimated_cost_usd), 0.0) AS cost_usd
            FROM api_usage_logs
            WHERE created_at > NOW() - INTERVAL '14 days'
            GROUP BY day
            ORDER BY day DESC
            """
        )

    active_days = max(1, int(month_row["active_days"] or 1))
    month_cost = float(month_row["cost_usd"] or 0.0)
    projected_month_usd = round((month_cost / active_days) * 30.0, 4)

    return {
        "today": {k: (float(v) if k == "cost_usd" else int(v)) for k, v in dict(today_row).items()},
        "month": {
            **{k: (float(v) if k == "cost_usd" else int(v)) for k, v in dict(month_row).items()},
            "projected_30d_usd": projected_month_usd,
        },
        "by_scene": [
            {
                "scene": r["scene"],
                "calls": int(r["calls"]),
                "input_tokens": int(r["input_tokens"]),
                "cached_tokens": int(r["cached_tokens"]),
                "output_tokens": int(r["output_tokens"]),
                "cost_usd": round(float(r["cost_usd"]), 5),
            }
            for r in by_scene_rows
        ],
        "by_model": [
            {
                "model": r["model"],
                "calls": int(r["calls"]),
                "input_tokens": int(r["input_tokens"]),
                "cached_tokens": int(r["cached_tokens"]),
                "output_tokens": int(r["output_tokens"]),
                "cost_usd": round(float(r["cost_usd"]), 5),
            }
            for r in by_model_rows
        ],
        "daily_14d": [
            {
                "day": r["day"],
                "calls": int(r["calls"]),
                "input_tokens": int(r["input_tokens"]),
                "cached_tokens": int(r["cached_tokens"]),
                "output_tokens": int(r["output_tokens"]),
                "cost_usd": round(float(r["cost_usd"]), 5),
            }
            for r in daily_rows
        ],
    }
