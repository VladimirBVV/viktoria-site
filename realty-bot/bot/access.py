"""Доступ до бота: білий список Telegram ID."""
from __future__ import annotations

from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, Message, TelegramObject
from sqlalchemy import select

from config import Config
from db import repo
from db.models import AllowedUser, User


async def is_allowed(cfg: Config, user_id: int) -> bool:
    if user_id in cfg.admin_ids or user_id in cfg.allowed_user_ids:
        return True
    async with repo.Session() as s:
        if await s.get(AllowedUser, user_id):
            return True
        # Якщо ніхто не налаштований — бот відкритий (режим першого запуску).
        if not cfg.admin_ids and not cfg.allowed_user_ids:
            return (await s.scalar(select(AllowedUser.id).limit(1))) is None
    return False


async def get_user(user_id: int, name: str = "") -> User:
    async with repo.Session() as s:
        u = await s.get(User, user_id)
        if u is None:
            u = User(id=user_id, name=name)
            s.add(u)
            await s.commit()
        elif name and u.name != name:
            u.name = name
            await s.commit()
        return u


class AccessMiddleware(BaseMiddleware):
    def __init__(self, cfg: Config):
        self.cfg = cfg

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        user = getattr(event, "from_user", None)
        if user is None:
            return None
        if not await is_allowed(self.cfg, user.id):
            text = (
                "⛔ Доступ до бота обмежений.\n"
                f"Ваш Telegram ID: <code>{user.id}</code>\n"
                "Передайте його адміністратору, щоб він додав вас командою /allow."
            )
            if isinstance(event, Message):
                await event.answer(text)
            elif isinstance(event, CallbackQuery):
                await event.answer("Доступ обмежений", show_alert=True)
            return None
        await get_user(user.id, user.full_name)
        data["cfg"] = self.cfg
        return await handler(event, data)
