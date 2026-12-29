import asyncio
import logging
import os
import sys

import aiohttp

from aiogram import Bot
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.client.telegram import TelegramAPIServer

from approvals import (
    PendingStore,
    expire_pending,
    load_json_file,
    process_updates,
    send_candidates,
)
from config import BASE_DIR, Config
from image_generator import ImageGenerator
from news_parser import fetch_news, PostedStore
from telegram_poster import TelegramPoster
from selection import select_news
from editorial import History

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("main")


def setup_file_logging() -> None:
    """Дублирует логи в bot.log рядом с main.py — чтобы бот можно было запустить без консоли."""
    handler = logging.FileHandler(
        os.path.join(BASE_DIR, "bot.log"), encoding="utf-8"
    )
    handler.setFormatter(
        logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    )
    logging.getLogger().addHandler(handler)


async def run_once(session: aiohttp.ClientSession, config: Config) -> None:
    """Один цикл: выполнить решения владельца → прислать ему новые кандидаты.
    В канал публикуется только то, что владелец одобрил в личке."""
    store = PostedStore(config.POSTED_JSON_PATH)
    pending = PendingStore(config.PENDING_JSON_PATH)
    state_dir = os.path.dirname(config.PENDING_JSON_PATH)
    owner_path = os.path.join(state_dir, "owner.json")
    history = History(os.path.join(state_dir, "editorial_history.json"))

    api_server = TelegramAPIServer(
        base=f"{config.TELEGRAM_API_BASE}/bot{{token}}/{{method}}",
        file=f"{config.TELEGRAM_API_BASE}/file/bot{{token}}/{{path}}",
    )
    bot = Bot(token=config.TELEGRAM_BOT_TOKEN, session=AiohttpSession(api=api_server))
    generator = ImageGenerator(
        api_key=config.OPENAI_API_KEY,
        model=config.OPENAI_IMAGE_MODEL,
        size=config.OPENAI_IMAGE_SIZE,
    )
    poster = TelegramPoster(
        bot=bot, channel_id=config.TELEGRAM_CHANNEL_ID,
        topic_id=config.TELEGRAM_TOPIC_ID,
    )

    try:
        # 1) сначала выполняем накопившиеся решения владельца (кнопки, команды)
        await process_updates(
            bot, session, config, pending, store, generator, poster, owner_path, history
        )
        # 2) чистим очередь от устаревших кандидатов
        await expire_pending(bot, pending, config, history)

        # 3) шлём новые кандидаты, если есть куда и есть место в очереди
        owner = load_json_file(owner_path, None)
        if not owner:
            logger.info(
                "Владелец ещё не привязан. Напиши боту /start в Telegram — "
                "после этого новости будут приходить в личку на одобрение."
            )
            return

        free = config.MAX_PENDING - len(pending.items)
        if free <= 0:
            logger.info(
                "В очереди уже %d кандидатов — жду решения по ним.", len(pending.items)
            )
            return

        fresh = await select_news(session, config, store, history, pending)
        # One candidate per source in a batch; avoid overwhelming the owner's inbox.
        batch = []
        sources = set()
        for item in fresh:
            if item.source in sources: continue
            if not history.allowed({"source": item.source, "link": item.link}, config.MAX_POSTS_PER_DAY, config.MAX_POSTS_PER_SOURCE): continue
            sources.add(item.source)
            batch.append(item)
            if len(batch) >= min(config.CANDIDATES_PER_RUN, free): break
        if not batch:
            logger.info("Новых релевантных новостей для одобрения нет.")
            return

        sent = await send_candidates(bot, session, config, pending, batch, owner)
        logger.info("Отправлено кандидатов владельцу: %d", sent)

    except Exception as exc:
        logger.error("Ошибка цикла: %s", type(exc).__name__)
        if config.CHECK_INTERVAL_MINUTES <= 0:
            raise
    finally:
        await bot.session.close()


async def main() -> None:
    if "--dry-run" in sys.argv:
        os.environ.setdefault("TELEGRAM_BOT_TOKEN","123:dry-run")
        os.environ.setdefault("TELEGRAM_CHANNEL_ID","dry-run")
    config = Config.from_env()
    logging.getLogger().setLevel(
        getattr(logging, config.LOG_LEVEL.upper(), logging.INFO)
    )
    timeout = aiohttp.ClientTimeout(total=180)
    # Dry-run only RSS + local scoring: no Telegram API or paid model requests.
    if "--dry-run" in sys.argv:
        from dataclasses import replace
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as tmp:
            async with aiohttp.ClientSession(timeout=timeout, trust_env=True) as session:
                items = await select_news(session, replace(config, LLM_FILTER_ENABLED=False), PostedStore(os.path.join(tmp,"posted.json")), History(os.path.join(tmp,"history.json")), PendingStore(os.path.join(tmp,"pending.json")))
                for item in items[:10]: logger.info("DRY-RUN %d | %s | %s | %s",item.score,item.source,item.title,item.link)
        return

    if config.CHECK_INTERVAL_MINUTES <= 0:
        # Одноразовый режим: один проход и выход (для GitHub Actions / хостинга).
        async with aiohttp.ClientSession(timeout=timeout, trust_env=True) as session:
            await run_once(session, config)
        return

    interval_minutes = max(config.CHECK_INTERVAL_MINUTES, 1)
    logger.info(
        "Бот запущен. Проверка каждые %d мин. Канал: %s",
        interval_minutes,
        config.TELEGRAM_CHANNEL_ID,
    )
    async with aiohttp.ClientSession(timeout=timeout, trust_env=True) as session:
        while True:
            await run_once(session, config)
            logger.info("Следующая проверка через %d минут.", interval_minutes)
            await asyncio.sleep(interval_minutes * 60)


if __name__ == "__main__":
    try:
        setup_file_logging()
        asyncio.run(main())
    except KeyboardInterrupt:
        logger.info("Бот остановлен пользователем.")
        sys.exit(0)
