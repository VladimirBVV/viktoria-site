"""Точка входу: python main.py"""
from __future__ import annotations

import asyncio
import logging
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)  # відносні шляхи (storage/bot.db, .env) — від теки бота

from aiogram import Bot, Dispatcher  # noqa: E402
from aiogram.client.default import DefaultBotProperties  # noqa: E402
from aiogram.fsm.storage.memory import MemoryStorage  # noqa: E402
from aiogram.types import BotCommand  # noqa: E402

from bot import sender  # noqa: E402
from bot.access import AccessMiddleware  # noqa: E402
from bot.handlers import admin, editor, menu, subs  # noqa: E402
from config import Config  # noqa: E402
from db import repo  # noqa: E402
from scheduler import setup_scheduler  # noqa: E402

COMMANDS = [
    BotCommand(command="start", description="Головне меню"),
    BotCommand(command="new", description="Нова підписка"),
    BotCommand(command="subs", description="Мої підписки"),
    BotCommand(command="fav", description="Обране"),
    BotCommand(command="stats", description="Статистика"),
    BotCommand(command="settings", description="Налаштування"),
    BotCommand(command="pause", description="Призупинити сповіщення"),
    BotCommand(command="resume", description="Відновити сповіщення"),
    BotCommand(command="help", description="Довідка"),
]


async def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)
    cfg = Config.load()
    sender.set_timezone(cfg.timezone)

    if cfg.database_url.startswith("sqlite"):
        db_path = cfg.database_url.split("///", 1)[-1]
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    await repo.init_db(cfg.database_url)

    bot = Bot(cfg.bot_token, default=DefaultBotProperties(parse_mode="HTML"))
    dp = Dispatcher(storage=MemoryStorage())
    mw = AccessMiddleware(cfg)
    dp.message.outer_middleware(mw)
    dp.callback_query.outer_middleware(mw)
    # Порядок важливий: кнопки меню мають спрацьовувати навіть під час введення тексту.
    dp.include_routers(admin.router, menu.router, editor.router, subs.router)

    scheduler, sources = setup_scheduler(bot, cfg)
    dp["scheduler"] = scheduler
    scheduler.start()

    try:
        await bot.set_my_commands(COMMANDS)
        logging.info("Бот запущено. Джерела: %s", ", ".join(s.name for s in sources) or "немає")
        await dp.start_polling(bot)
    finally:
        scheduler.shutdown(wait=False)
        for s in sources:
            await s.close()
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())
