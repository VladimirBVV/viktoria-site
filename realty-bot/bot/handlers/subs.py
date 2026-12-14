"""Список підписок, картка підписки, дії з нею."""
from __future__ import annotations

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy import select

from bot.handlers.editor import start_editor
from bot.sender import send_listing
from core.filters import Filters, describe
from db import repo
from db.models import Subscription, User

router = Router(name="subs")
B = InlineKeyboardButton


async def sub_card(sub_id: int) -> tuple[str, InlineKeyboardMarkup]:
    async with repo.Session() as s:
        sub = await s.get(Subscription, sub_id)
    status = "🟢 активна" if sub.active else "⏸ на паузі"
    text = f"🔔 <b>{sub.name}</b> — {status}\n\n{describe(Filters.from_dict(sub.filters))}"
    kb = [
        [B(text="🔎 Показати останні збіги", callback_data=f"s:r:{sub.id}")],
        [B(text="✏️ Редагувати", callback_data=f"s:e:{sub.id}"),
         B(text="▶️ Увімкнути" if not sub.active else "⏸ Пауза", callback_data=f"s:p:{sub.id}")],
        [B(text="📄 Копіювати", callback_data=f"s:c:{sub.id}"),
         B(text="🗑 Видалити", callback_data=f"s:d:{sub.id}")],
        [B(text="⬅️ До списку", callback_data="s:list")],
    ]
    return text, InlineKeyboardMarkup(inline_keyboard=kb)


async def subs_list(user_id: int) -> tuple[str, InlineKeyboardMarkup]:
    async with repo.Session() as s:
        subs = (
            await s.execute(select(Subscription).where(Subscription.user_id == user_id).order_by(Subscription.id))
        ).scalars().all()
    if not subs:
        return (
            "У вас ще немає підписок. Створіть першу — і я надсилатиму нові оголошення від власників.",
            InlineKeyboardMarkup(inline_keyboard=[[B(text="➕ Нова підписка", callback_data="s:new")]]),
        )
    kb = [[B(text=("🟢 " if x.active else "⏸ ") + x.name, callback_data=f"s:v:{x.id}")] for x in subs]
    kb.append([B(text="➕ Нова підписка", callback_data="s:new")])
    return "📋 <b>Ваші підписки</b> (натисніть, щоб переглянути):", InlineKeyboardMarkup(inline_keyboard=kb)


async def _own(user_id: int, sub_id: int) -> Subscription | None:
    async with repo.Session() as s:
        sub = await s.get(Subscription, sub_id)
        return sub if sub and sub.user_id == user_id else None


@router.callback_query(F.data.startswith("s:"))
async def on_sub(cb: CallbackQuery, state: FSMContext) -> None:
    parts = cb.data.split(":")
    action = parts[1]
    if action == "list":
        text, kb = await subs_list(cb.from_user.id)
        await cb.message.edit_text(text, reply_markup=kb)
        return await cb.answer()
    if action == "new":
        await cb.answer()
        return await start_editor(cb.message, state)

    sub = await _own(cb.from_user.id, int(parts[2]))
    if not sub:
        return await cb.answer("Підписку не знайдено", show_alert=True)

    if action == "v":
        text, kb = await sub_card(sub.id)
        await cb.message.edit_text(text, reply_markup=kb)
        await cb.answer()
    elif action == "e":
        await cb.answer()
        await start_editor(cb.message, state, sub)
    elif action == "c":
        await cb.answer()
        await start_editor(cb.message, state, sub, clone=True)
    elif action == "p":
        async with repo.Session() as s:
            row = await s.get(Subscription, sub.id)
            row.active = not row.active
            await s.commit()
        text, kb = await sub_card(sub.id)
        await cb.message.edit_text(text, reply_markup=kb)
        await cb.answer("Готово")
    elif action == "d":
        kb = InlineKeyboardMarkup(inline_keyboard=[[
            B(text="🗑 Так, видалити", callback_data=f"s:dd:{sub.id}"),
            B(text="Ні", callback_data=f"s:v:{sub.id}"),
        ]])
        await cb.message.edit_text(f"Видалити підписку «{sub.name}»?", reply_markup=kb)
        await cb.answer()
    elif action == "dd":
        async with repo.Session() as s:
            await s.delete(await s.get(Subscription, sub.id))
            await s.commit()
        text, kb = await subs_list(cb.from_user.id)
        await cb.message.edit_text("🗑 Видалено.\n\n" + text, reply_markup=kb)
        await cb.answer()
    elif action == "r":
        await cb.answer("Шукаю…")
        rows = await repo.recent_matches(Filters.from_dict(sub.filters), days=3, limit=10)
        if not rows:
            await cb.message.answer(
                "За останні 3 дні в базі немає оголошень під цю підписку. "
                "Нові надходитимуть автоматично, щойно з'являться."
            )
            return
        async with repo.Session() as s:
            user = await s.get(User, cb.from_user.id)
        await cb.message.answer(f"🔎 Останні {len(rows)} збігів за 3 дні (від нових до старих):")
        for row in rows:
            await send_listing(cb.bot, user, row, sub_name=sub.name)


@router.callback_query(F.data.startswith("e:"))
async def stale_editor(cb: CallbackQuery) -> None:
    await cb.answer("Цей редактор уже неактивний. Відкрийте підписку ще раз.", show_alert=True)


async def show_list(message: Message) -> None:
    text, kb = await subs_list(message.from_user.id)
    await message.answer(text, reply_markup=kb)
