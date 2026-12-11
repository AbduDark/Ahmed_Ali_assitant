"""Dedicated background service entrypoint for running the Telegram bot on Windows Server."""

from __future__ import annotations

import asyncio
import signal
import sys
from pathlib import Path

from sqlalchemy import text

from app.config import PROJECT_ROOT, settings
from app.core.logging import get_logger, setup_logging
from app.database import engine
from app.dependencies import close_redis, init_redis
from app.messaging.telegram.bot import telegram_bot
from app.messaging.telegram.handlers import set_standalone_mode
from app.rag.book_index import get_book_index

logger = get_logger(__name__)


async def _probe_database() -> bool:
    """Check whether PostgreSQL is reachable with a short timeout."""
    try:
        async def _ping() -> None:
            async with engine.connect() as conn:
                await conn.execute(text("SELECT 1"))

        await asyncio.wait_for(_ping(), timeout=2.5)
        return True
    except Exception as e:
        logger.info(f"PostgreSQL not reachable ({type(e).__name__}: {e}) — running in standalone mode")
        return False


async def _probe_redis() -> bool:
    """Initialize Redis if reachable; continue gracefully if unavailable."""
    try:
        redis = await asyncio.wait_for(init_redis(), timeout=2.0)
        await asyncio.wait_for(redis.ping(), timeout=2.0)
        logger.info("Redis connected")
        return True
    except Exception as e:
        logger.info(f"Redis not reachable ({type(e).__name__}: {e}) — using in-memory rate limiting")
        try:
            await close_redis()
        except Exception:
            pass
        return False


def _register_stop_signals(loop: asyncio.AbstractEventLoop, stop_event: asyncio.Event) -> None:
    """Register cross-platform shutdown signals (Windows SIGBREAK/SIGINT/SIGTERM)."""
    def _handle_signal(signum: int, _frame) -> None:
        logger.info(f"Received shutdown signal ({signum}), stopping service...")
        loop.call_soon_threadsafe(stop_event.set)

    signals = [signal.SIGINT, signal.SIGTERM]
    sigbreak = getattr(signal, "SIGBREAK", None)
    if sigbreak is not None:
        signals.append(sigbreak)

    for sig in signals:
        try:
            signal.signal(sig, _handle_signal)
        except (ValueError, OSError):
            pass


async def run_service() -> int:
    """Run the Telegram bot background service until stopped."""
    log_path = Path(settings.log_dir) / "bot.log" if settings.log_dir else PROJECT_ROOT / "logs" / "bot.log"
    setup_logging(log_file=log_path)

    logger.info(f"Starting {settings.app_name} Telegram Background Service")

    if not settings.telegram_bot_token:
        logger.error("TELEGRAM_BOT_TOKEN is not configured in .env — cannot start bot service")
        return 1

    # 1. Preload primary book index
    try:
        stats = await asyncio.to_thread(get_book_index().ensure_loaded)
        logger.info(
            f"Primary book index ready: {len(stats.get('files', []))} files, "
            f"{stats.get('total_pages', 0)} pages, {stats.get('total_chunks', 0)} chunks "
            f"(from_cache={stats.get('from_cache', False)})"
        )
    except Exception as e:
        logger.error(f"Failed to load primary book index: {e}")

    # 2. Detect DB/Redis availability unless forced standalone
    if settings.standalone_mode:
        set_standalone_mode(True)
        logger.info("STANDALONE_MODE=true — skipping PostgreSQL and Redis")
    else:
        db_ok = await _probe_database()
        set_standalone_mode(not db_ok)
        if db_ok:
            logger.info("PostgreSQL connected — full database persistence enabled")
            await _probe_redis()

    # 3. Start Telegram bot in Polling mode
    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    _register_stop_signals(loop, stop_event)

    try:
        await telegram_bot.initialize()
        await telegram_bot.start(force_polling=True)
        logger.info("Telegram bot service is running in polling mode (ready for messages)")
        await stop_event.wait()
    except Exception as e:
        logger.error(f"Fatal bot service error: {e}")
        return 1
    finally:
        logger.info("Shutting down bot service...")
        try:
            await telegram_bot.stop()
        except Exception as e:
            logger.warning(f"Telegram bot shutdown warning: {e}")
        try:
            await close_redis()
        except Exception:
            pass
        try:
            await engine.dispose()
        except Exception:
            pass
        logger.info("Bot service stopped cleanly")

    return 0


def main() -> None:
    """CLI entrypoint for `python -m app.bot_service`."""
    try:
        exit_code = asyncio.run(run_service())
    except KeyboardInterrupt:
        exit_code = 0
    sys.exit(exit_code)


if __name__ == "__main__":
    main()
