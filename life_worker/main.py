import asyncio
import logging
from datetime import datetime

from shared.db import init_db_pool, close_db_pool
from shared.lifecycle import get_lifecycle_config, _parse_hhmm
from life_worker.heartbeat import run_heartbeat_tick
from life_worker.dream_loop import run_dream_consolidation

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("digital_life.worker")


async def _heartbeat_loop():
    await asyncio.sleep(15)
    while True:
        sleep_mins = 20
        try:
            cfg = await get_lifecycle_config()
            sleep_mins = cfg["heartbeat_interval_minutes"]
            logger.info("Running heartbeat tick (next in %s min)...", sleep_mins)
            await run_heartbeat_tick()
        except asyncio.CancelledError:
            break
        except Exception as e:
            logger.exception("Heartbeat loop error: %s", e)
        await asyncio.sleep(sleep_mins * 60)


async def _daily_summary_loop():
    last_summary_date = ""
    while True:
        try:
            cfg = await get_lifecycle_config()
            target_min = _parse_hhmm(cfg["summary_time"], 5, 30)
            now = datetime.now()
            cur_min = now.hour * 60 + now.minute
            today_str = now.strftime("%Y-%m-%d")
            # Fire once per day within [summary_time, summary_time + 15min)
            if target_min <= cur_min < target_min + 15 and last_summary_date != today_str:
                logger.info("Triggering daily data summary, de-attribution & diary at %s (%s)...", cfg["summary_time"], today_str)
                res = await run_dream_consolidation()
                logger.info("Daily summary & diary result: %s", res)
                last_summary_date = today_str
        except asyncio.CancelledError:
            break
        except Exception as e:
            logger.exception("Daily summary loop error: %s", e)
        await asyncio.sleep(45)


async def main():
    logger.info("Starting Digital Life Autonomous Worker (Lifecycle-Aware)...")
    await init_db_pool()
    try:
        await asyncio.gather(
            _heartbeat_loop(),
            _daily_summary_loop(),
        )
    finally:
        await close_db_pool()


if __name__ == "__main__":
    asyncio.run(main())
