"""Пошук за запитом: фільтр → період → результати (картками, списком або файлом Excel)."""
from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import (
    BufferedInputFile,
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)
from sqlalchemy import func, select

from bot.buttons import BTN_FIND
from bot.sender import NO_PREVIEW, send_listing
from core.export import to_csv
from core.filters import Filters
from core.formatting import escape, short_line
from db import repo, search
from db.models import ListingRow, Subscription, User, utcnow

router = Router(name="search")
B = InlineKeyboardButton
CARDS_BATCH = 5
LIST_PAGE = 10


async def _subs(user_id: int) -> list[Subscription]:
    async with repo.Session() as s:
        return list(
            (
                await s.execute(select(Subscription).where(Subscription.user_id == user_id).order_by(Subscription.id))
            ).scalars()
        )


async def _sub(user_id: int, sub_id: int) -> Subscription | None:
    async with repo.Session() as s:
        sub = await s.get(Subscription, sub_id)
        return sub if sub and sub.user_id == user_id else None


# ---------- крок 1: вибір фільтра ----------

async def choose_filter_view(user_id: int) -> tuple[str, InlineKeyboardMarkup]:
    subs = await _subs(user_id)
    if not subs:
        return (
            "Спочатку створіть фільтр: що шукаємо (тип, район, ЖК, ціна…). "
            "Потім одним натисканням отримуватимете оголошення за потрібний період.",
            InlineKeyboardMarkup(inline_keyboard=[[B(text="➕ Створити фільтр", callback_data="s:new")]]),
        )
    kb = [[B(text=f"🔎 {x.name}", callback_data=f"q:s:{x.id}")] for x in subs]
    kb.append([B(text="➕ Новий фільтр", callback_data="s:new")])
    return "🔎 <b>Що шукаємо?</b> Оберіть фільтр:", InlineKeyboardMarkup(inline_keyboard=kb)


@router.message(Command("find"))
@router.message(F.text == BTN_FIND)
async def cmd_find(message: Message, state: FSMContext) -> None:
    await state.clear()
    subs = await _subs(message.from_user.id)
    if len(subs) == 1:
        text, kb = await period_view(message.from_user.id, subs[0])
    else:
        text, kb = await choose_filter_view(message.from_user.id)
    await message.answer(text, reply_markup=kb)


# ---------- крок 2: вибір періоду ----------

async def _collecting_since() -> str | None:
    """Якщо база молодша за місяць — підказка, з якого дня є дані."""
    async with repo.Session() as s:
        oldest = await s.scalar(select(func.min(ListingRow.published_at)))
    if oldest and utcnow() - oldest < timedelta(days=29):
        return oldest.replace(tzinfo=ZoneInfo("UTC")).astimezone(ZoneInfo("Europe/Kyiv")).strftime("%d.%m")
    return None


async def period_view(user_id: int, sub: Subscription) -> tuple[str, InlineKeyboardMarkup]:
    counts = await search.period_counts(user_id, Filters.from_dict(sub.filters), sub.last_viewed_at)
    c = lambda code: f" ({counts[code]})"  # noqa: E731
    text = f"🔎 <b>{escape(sub.name)}</b>\n\nЗа який час показати оголошення від власників?"
    if since := await _collecting_since():
        text += f"\n\nℹ️ Бот збирає оголошення з {since}, тож дані за тиждень/місяць ще накопичуються."
    kb = [
        [B(text=search.PERIODS["new"][0] + c("new"), callback_data=f"q:r:{sub.id}:new:all")],
        [B(text="За добу" + c("d1"), callback_data=f"q:r:{sub.id}:d1:all"),
         B(text="За 3 дні" + c("d3"), callback_data=f"q:r:{sub.id}:d3:all")],
        [B(text="За тиждень" + c("d7"), callback_data=f"q:r:{sub.id}:d7:all"),
         B(text="За місяць" + c("d30"), callback_data=f"q:r:{sub.id}:d30:all")],
        [B(text="🔥 Нижче ринку (місяць)", callback_data=f"q:r:{sub.id}:d30:cheap"),
         B(text="📉 Знизили ціну (місяць)", callback_data=f"q:r:{sub.id}:d30:drop")],
        [B(text="🔁 Повторні публікації (місяць)", callback_data=f"q:r:{sub.id}:d30:repost")],
        [B(text="⚙️ Змінити фільтр", callback_data=f"s:v:{sub.id}"),
         B(text="⬅️ Інший фільтр", callback_data="q:f")],
    ]
    return text, InlineKeyboardMarkup(inline_keyboard=kb)


# ---------- крок 3: результати ----------

async def _run(
    state: FSMContext, user_id: int, sub: Subscription, period: str, kind: str, sort: str,
    since: datetime | None = None,
) -> dict:
    # Точку відліку фіксуємо, щоб зміна сортування/виду не «з'їдала» результати «Нові з минулого перегляду».
    since = since or search.period_since(period, sub.last_viewed_at)
    res = await search.search(user_id, Filters.from_dict(sub.filters), period, kind, sort, since=since)
    # «Переглянуто»: наступного разу «Нові з минулого перегляду» покаже тільки свіже.
    if kind == "all" and since <= (sub.last_viewed_at or utcnow()):
        async with repo.Session() as s:
            row = await s.get(Subscription, sub.id)
            row.last_viewed_at = utcnow()
            await s.commit()
    data = {
        "sub_id": sub.id,
        "sub_name": sub.name,
        "period": period,
        "kind": kind,
        "sort": sort,
        "ids": [r.id for r in res.rows],
        "notes": {str(k): v for k, v in res.notes.items()},
        "pos": 0,
        "since": since.isoformat(),
    }
    await state.update_data(res=data)
    return data


def summary_view(d: dict) -> tuple[str, InlineKeyboardMarkup]:
    n = len(d["ids"])
    sid, period, kind = d["sub_id"], d["period"], d["kind"]
    head = (
        f"🔎 <b>{escape(d['sub_name'])}</b>\n"
        f"📅 {search.PERIODS[period][0]} · {search.KINDS[kind]}\n"
    )
    kinds = [
        B(text=("✅ " if kind == k else "") + lbl, callback_data=f"q:k:{k}")
        for k, lbl in (("all", "Усі"), ("cheap", "🔥 Нижче ринку"), ("drop", "📉 Знизили ціну"), ("repost", "🔁 Повторні"))
    ]
    kinds_rows = [kinds[:2], kinds[2:]]
    back = [B(text="⬅️ Інший період", callback_data=f"q:s:{sid}")]
    if not n:
        text = head + "\n😔 Нічого не знайдено.\n\nСпробуйте довший період або розширте фільтр (ціна, район)."
        if kind == "cheap":
            text += "\n\n«Нижче ринку» з'являється, коли в базі набирається хоча б 5 схожих оголошень для порівняння."
        if kind == "repost":
            text += ("\n\n«Повторні» — об'єкти, які власник уже виставляв щонайменше тиждень тому "
                     "(видалив і виставив знову). Бот бачить лише ті, що потрапили в його базу.")
        return text, InlineKeyboardMarkup(inline_keyboard=[*kinds_rows, back])
    text = head + f"\nЗнайдено: <b>{n}</b>\nСортування: {search.SORTS[d['sort']]}"
    kb = [
        [B(text=f"🖼 Показати картками (по {CARDS_BATCH})", callback_data="q:c")],
        [B(text="📋 Показати списком", callback_data="q:l:0"),
         B(text="📥 Excel", callback_data="q:x")],
        [B(text="↕️ " + search.SORTS[d["sort"]], callback_data="q:o")],
        *kinds_rows,
        back,
    ]
    return text, InlineKeyboardMarkup(inline_keyboard=kb)


async def _rows(ids: list[int]) -> list[ListingRow]:
    if not ids:
        return []
    async with repo.Session() as s:
        found = {r.id: r for r in (await s.execute(select(ListingRow).where(ListingRow.id.in_(ids)))).scalars()}
    return [found[i] for i in ids if i in found]


async def _edit(cb: CallbackQuery, text: str, kb: InlineKeyboardMarkup | None) -> None:
    try:
        await cb.message.edit_text(text, reply_markup=kb, link_preview_options=NO_PREVIEW)
    except Exception:  # noqa: BLE001 — повідомлення не змінилось або застаріле
        await cb.message.answer(text, reply_markup=kb, link_preview_options=NO_PREVIEW)


@router.callback_query(F.data.startswith("q:"))
async def on_search(cb: CallbackQuery, state: FSMContext) -> None:
    parts = cb.data.split(":")
    action = parts[1]
    uid = cb.from_user.id

    if action == "f":
        text, kb = await choose_filter_view(uid)
        await _edit(cb, text, kb)
        return await cb.answer()

    if action == "s":
        sub = await _sub(uid, int(parts[2]))
        if not sub:
            return await cb.answer("Фільтр не знайдено", show_alert=True)
        await cb.answer("Рахую…")
        text, kb = await period_view(uid, sub)
        return await _edit(cb, text, kb)

    if action == "r":
        sub = await _sub(uid, int(parts[2]))
        if not sub:
            return await cb.answer("Фільтр не знайдено", show_alert=True)
        await cb.answer("Шукаю…")
        d = await _run(state, uid, sub, parts[3], parts[4], "new")
        text, kb = summary_view(d)
        return await _edit(cb, text, kb)

    d = (await state.get_data()).get("res")
    if not d:
        return await cb.answer("Результати застаріли — запустіть пошук ще раз 🔎", show_alert=True)

    if action in ("o", "k"):  # змінити сортування або вид (усі / нижче ринку / знизили ціну)
        sub = await _sub(uid, d["sub_id"])
        if not sub:
            return await cb.answer("Фільтр не знайдено", show_alert=True)
        sort, kind = d["sort"], d["kind"]
        if action == "o":
            order = list(search.SORTS)
            sort = order[(order.index(sort) + 1) % len(order)]
        else:
            kind = parts[2]
        await cb.answer("Шукаю…")
        d = await _run(state, uid, sub, d["period"], kind, sort, datetime.fromisoformat(d["since"]))
        text, kb = summary_view(d)
        return await _edit(cb, text, kb)

    if action == "c":  # наступна порція карток
        await cb.answer()
        async with repo.Session() as s:
            user = await s.get(User, uid)
        start = d["pos"]
        batch = await _rows(d["ids"][start : start + CARDS_BATCH])
        for row in batch:
            await send_listing(cb.bot, user, row, note=d["notes"].get(str(row.id)), show_sub=False)
        d["pos"] = start + len(batch)
        await state.update_data(res=d)
        left = len(d["ids"]) - d["pos"]
        kb = [[B(text=f"⬇️ Ще {min(CARDS_BATCH, left)} (залишилось {left})", callback_data="q:c")]] if left else []
        kb.append([B(text="📋 Списком", callback_data="q:l:0"), B(text="⬅️ До результатів", callback_data="q:b")])
        await cb.message.answer(
            f"Показано {d['pos']} з {len(d['ids'])}." + ("" if left else " Це все ✅"),
            reply_markup=InlineKeyboardMarkup(inline_keyboard=kb),
        )
        return

    if action == "l":  # список сторінками
        page = int(parts[2])
        async with repo.Session() as s:
            user = await s.get(User, uid)
        ids = d["ids"]
        rows = await _rows(ids[page * LIST_PAGE : (page + 1) * LIST_PAGE])
        tz = ZoneInfo("Europe/Kyiv")
        lines = [f"📋 <b>{escape(d['sub_name'])}</b> — {len(ids)} оголошень, стор. {page + 1}/{(len(ids) - 1) // LIST_PAGE + 1}\n"]
        for i, r in enumerate(rows, start=page * LIST_PAGE + 1):
            dt = search.effective_date(r).replace(tzinfo=ZoneInfo("UTC")).astimezone(tz).strftime("%d.%m")
            line = f"{i}. " + short_line(repo.listing_from_row(r), user.setting("currency"))[2:] + f" · {dt}"
            if note := d["notes"].get(str(r.id)):
                line += f"\n    {escape(note)}"
            lines.append(line)
        nav = []
        if page > 0:
            nav.append(B(text="◀️", callback_data=f"q:l:{page - 1}"))
        if (page + 1) * LIST_PAGE < len(ids):
            nav.append(B(text="▶️", callback_data=f"q:l:{page + 1}"))
        kb = [nav] if nav else []
        kb.append([B(text="📥 Excel", callback_data="q:x"), B(text="⬅️ До результатів", callback_data="q:b")])
        await _edit(cb, "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=kb))
        return await cb.answer()

    if action == "x":  # Excel (CSV)
        await cb.answer("Готую файл…")
        rows = await _rows(d["ids"])
        notes = {int(k): v for k, v in d["notes"].items()}
        stamp = utcnow().strftime("%Y-%m-%d")
        name = f"{d['sub_name'][:40]} {search.PERIODS[d['period']][0].lstrip('🆕 ')} {stamp}.csv"
        name = "".join(ch for ch in name if ch not in '\\/:*?"<>|')
        await cb.message.answer_document(
            BufferedInputFile(to_csv(rows, notes), filename=name),
            caption=f"📥 {len(rows)} оголошень. Файл відкривається в Excel або Google Таблицях.",
        )
        return

    if action == "b":
        text, kb = summary_view(d)
        await _edit(cb, text, kb)
        return await cb.answer()

    await cb.answer()
