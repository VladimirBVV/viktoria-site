"""Головне меню, налаштування, обране, статистика, дії з оголошеннями."""
from __future__ import annotations

from datetime import timedelta

from aiogram import F, Router
from aiogram.filters import Command, CommandStart, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    Message,
    ReplyKeyboardMarkup,
)
from sqlalchemy import func, select

from bot.buttons import BTN_FAV, BTN_FIND, BTN_HELP, BTN_NEW, BTN_SETTINGS, BTN_STATS, BTN_SUBS, MENU_BUTTONS
from bot.handlers.editor import start_editor
from bot.handlers.subs import show_list
from bot.sender import NO_PREVIEW, listing_keyboard
from core.filters import Filters, fmt_num
from core.formatting import escape, short_line
from core.listing import SOURCES
from core.parse_input import parse_quiet, parse_times
from data.locations import KYIV_DISTRICTS
from db import repo, search
from db.models import (
    BlockedSeller,
    Favorite,
    Hidden,
    ListingRow,
    Notification,
    Subscription,
    User,
    utcnow,
)

router = Router(name="menu")
B = InlineKeyboardButton


MAIN_KB = ReplyKeyboardMarkup(
    keyboard=[
        [KeyboardButton(text=BTN_FIND)],
        [KeyboardButton(text=BTN_SUBS), KeyboardButton(text=BTN_FAV)],
        [KeyboardButton(text=BTN_STATS), KeyboardButton(text=BTN_SETTINGS)],
        [KeyboardButton(text=BTN_HELP)],
    ],
    resize_keyboard=True,
)

HELP = (
    "🏠 <b>Нерухомість від власників — коротка інструкція</b>\n\n"
    "<b>Що робить бот</b>\n"
    "Щодня збирає оголошення про продаж нерухомості <b>від власників</b> з <b>DOM.RIA</b>, <b>OLX</b> і <b>LUN</b> "
    "(разом з оголошеннями <b>Rieltor.ua</b>) "
    "й відсіює агентства. Сам нічого не надсилає — показує оголошення, коли ви попросите.\n\n"
    "<b>1. Створіть фільтр</b>\n"
    "«➕ Новий фільтр» → вкажіть, що шукаєте:\n"
    "• <b>де</b>: район Києва, мікрорайон, метро, ЖК, вулиця, місто чи район області;\n"
    "• <b>що</b>: квартира, будинок, ділянка, комерція; новобудова чи вторинка;\n"
    "• <b>параметри</b>: кімнати, ціна, ціна за м², площа, поверх;\n"
    "• <b>слова</b>: що має бути в оголошенні (напр. «єОселя») і з якими не показувати.\n"
    "Натисніть «💾 Зберегти». Фільтрів може бути кілька — усі в «📋 Мої фільтри».\n\n"
    "<b>2. Шукайте</b>\n"
    "«🔎 Знайти оголошення» → фільтр → період:\n"
    "• <b>Нові з минулого перегляду</b> — лише те, чого ви ще не бачили;\n"
    "• <b>За добу / 3 дні / тиждень / місяць</b>.\n"
    "Корисні добірки:\n"
    "🔥 <b>Нижче ринку</b> — ціна за м² помітно нижча, ніж у схожих квартир у районі;\n"
    "📉 <b>Знизили ціну</b> — власник уже поступався, ймовірно готовий торгуватися;\n"
    "🔁 <b>Повторні публікації</b> — об'єкт зняли й виставили знову: довго не продається.\n\n"
    "<b>3. Переглядайте результати</b>\n"
    "• картками з фото (по 5) · 📋 списком (по 10) · 📥 Excel — таблиця з посиланнями для клієнтів;\n"
    "• ↕️ сортування: нові, дешевші, ціна за м², площа.\n\n"
    "<b>4. Як читати оголошення</b>\n"
    "🟢 власник · 🟡 сумнівно (ймовірних агентів бот не показує).\n"
    "Під оголошенням: ⭐ в обране · 🙈 приховати · 🔗 відкрити на сайті · 🗺 на карті · "
    "🚫 більше не показувати цього продавця.\n"
    "Телефон продавця — на сайті, кнопка 🔗.\n\n"
    "<b>Інші кнопки</b>\n"
    "⭐ <b>Обране</b> — збережені оголошення;\n"
    "📊 <b>Статистика</b> — скільки нових за день / тиждень / місяць і середня ціна за м² по районах;\n"
    "⚙️ <b>Налаштування</b> — за бажанням автоматичні сповіщення (одразу або добіркою в заданий час).\n\n"
    "💡 <b>Порада:</b> щоранку «🔎 Знайти оголошення» → «Нові з минулого перегляду» — "
    "бачите лише свіже й нічого не пропускаєте."
)


class SettingsInput(StatesGroup):
    digest = State()
    quiet = State()


@router.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext) -> None:
    await state.clear()
    await message.answer(
        f"Вітаю, {message.from_user.first_name}! 👋\n\n" + HELP, reply_markup=MAIN_KB
    )


@router.message(Command("help"))
@router.message(F.text == BTN_HELP)
async def cmd_help(message: Message) -> None:
    await message.answer(HELP, reply_markup=MAIN_KB)


@router.message(Command("new"))
@router.message(F.text == BTN_NEW)
async def cmd_new(message: Message, state: FSMContext) -> None:
    await start_editor(message, state)


@router.message(Command("subs"))
@router.message(F.text == BTN_SUBS)
async def cmd_subs(message: Message, state: FSMContext) -> None:
    await state.clear()
    await show_list(message)


@router.message(Command("pause"))
async def cmd_pause(message: Message) -> None:
    await _set_paused(message.from_user.id, True)
    await message.answer("⏸ Сповіщення призупинено. Щоб відновити — /resume")


@router.message(Command("resume"))
async def cmd_resume(message: Message) -> None:
    await _set_paused(message.from_user.id, False)
    await message.answer("▶️ Сповіщення відновлено.")


async def _set_paused(uid: int, paused: bool) -> None:
    async with repo.Session() as s:
        u = await s.get(User, uid)
        u.paused = paused
        if paused:
            # Те, що накопичилось у черзі, не надсилаємо після відновлення.
            for n in (
                await s.execute(select(Notification).where(Notification.user_id == uid, Notification.sent_at.is_(None)))
            ).scalars():
                n.skipped = True
                n.sent_at = utcnow()
        await s.commit()


# ---------- налаштування ----------

MODES = {
    "manual": "🔘 Лише за запитом",
    "instant": "⚡ Надсилати одразу",
    "digest": "🗞 Дайджест за розкладом",
}


def settings_view(u: User) -> tuple[str, InlineKeyboardMarkup]:
    mode_code = u.setting("mode")
    mode = MODES.get(mode_code, MODES["manual"])
    times = ", ".join(u.setting("digest_times") or []) or "—"
    qf, qt = u.setting("quiet_from"), u.setting("quiet_to")
    quiet = f"{qf}–{qt}" if qf and qt else "вимкнено"
    cur = {"usd": "$", "uah": "грн", "both": "$ + грн"}[u.setting("currency")]
    ph = {"none": "без фото", "one": "одне фото", "album": "альбом до 5"}[u.setting("photos")]
    pd = "✅" if u.setting("price_drops") else "❌"
    lines = ["⚙️ <b>Налаштування</b>\n", f"Режим: <b>{mode}</b>"]
    if mode_code == "manual":
        lines.append("Оголошення показуються лише після натискання «🔎 Знайти оголошення». "
                     "Бот у фоні збирає базу, але сам нічого не надсилає.")
    else:
        if mode_code == "digest":
            lines.append(f"Час дайджесту: <b>{times}</b>")
        lines += [
            f"Тихі години: <b>{quiet}</b> (сповіщення накопичуються й приходять після)",
            f"Сповіщати про зниження ціни: <b>{pd}</b>",
            f"Статус: <b>{'⏸ на паузі' if u.paused else '🟢 активний'}</b>",
        ]
    lines.append(f"Валюта: <b>{cur}</b> · Фото: <b>{ph}</b>")
    text = "\n".join(lines)
    kb = [[B(text=f"Режим: {mode} (змінити)", callback_data="st:mode")]]
    if mode_code == "digest":
        kb.append([B(text=f"🕘 Час дайджесту: {times}", callback_data="st:digest")])
    if mode_code != "manual":
        kb.append([B(text=f"🌙 Тихі години: {quiet}", callback_data="st:quiet")])
        kb.append([B(text=f"📉 Зниження цін {pd}", callback_data="st:pd")])
        kb.append([B(text="▶️ Відновити сповіщення" if u.paused else "⏸ Призупинити все", callback_data="st:pause")])
    kb.append([B(text=f"💱 Валюта: {cur}", callback_data="st:cur"), B(text=f"📷 {ph}", callback_data="st:ph")])
    return text, InlineKeyboardMarkup(inline_keyboard=kb)


@router.message(Command("settings"))
@router.message(F.text == BTN_SETTINGS)
async def cmd_settings(message: Message, state: FSMContext) -> None:
    await state.clear()
    async with repo.Session() as s:
        u = await s.get(User, message.from_user.id)
    text, kb = settings_view(u)
    await message.answer(text, reply_markup=kb)


def _cycle(values: list[str], cur: str) -> str:
    return values[(values.index(cur) + 1) % len(values)] if cur in values else values[0]


@router.callback_query(F.data.startswith("st:"))
async def on_settings(cb: CallbackQuery, state: FSMContext) -> None:
    action = cb.data.split(":")[1]
    if action == "digest":
        await state.set_state(SettingsInput.digest)
        await cb.message.answer("🕘 Введіть час дайджесту через кому, наприклад: <code>09:00, 14:00, 19:00</code>")
        return await cb.answer()
    if action == "quiet":
        await state.set_state(SettingsInput.quiet)
        await cb.message.answer(
            "🌙 Введіть тихі години, наприклад: <code>22:00-08:00</code>.\nЩоб вимкнути — напишіть <code>ні</code>."
        )
        return await cb.answer()
    if action == "pause":
        async with repo.Session() as s:
            paused = (await s.get(User, cb.from_user.id)).paused
        await _set_paused(cb.from_user.id, not paused)
    else:
        async with repo.Session() as s:
            u = await s.get(User, cb.from_user.id)
            st = dict(u.settings or {})
            if action == "mode":
                st["mode"] = _cycle(list(MODES), u.setting("mode"))
            elif action == "cur":
                st["currency"] = _cycle(["usd", "uah", "both"], u.setting("currency"))
            elif action == "ph":
                st["photos"] = _cycle(["one", "album", "none"], u.setting("photos"))
            elif action == "pd":
                st["price_drops"] = not u.setting("price_drops")
            u.settings = st
            await s.commit()
    async with repo.Session() as s:
        u = await s.get(User, cb.from_user.id)
    text, kb = settings_view(u)
    try:
        await cb.message.edit_text(text, reply_markup=kb)
    except Exception:  # noqa: BLE001
        pass
    await cb.answer("Збережено")


@router.message(StateFilter(SettingsInput.digest, SettingsInput.quiet), F.text, ~F.text.in_(MENU_BUTTONS))
async def on_settings_input(message: Message, state: FSMContext) -> None:
    cur = await state.get_state()
    async with repo.Session() as s:
        u = await s.get(User, message.from_user.id)
        st = dict(u.settings or {})
        try:
            if cur == SettingsInput.digest.state:
                st["digest_times"] = parse_times(message.text)
            else:
                q = parse_quiet(message.text)
                st["quiet_from"], st["quiet_to"] = q if q else (None, None)
        except ValueError:
            await message.answer("Не вдалося розпізнати час 🙈 Спробуйте ще раз, наприклад <code>22:00-08:00</code>")
            return
        u.settings = st
        await s.commit()
    await state.clear()
    text, kb = settings_view(u)
    await message.answer("✅ Збережено\n\n" + text, reply_markup=kb)


# ---------- дії з оголошенням ----------

@router.callback_query(F.data.startswith("l:"))
async def on_listing(cb: CallbackQuery) -> None:
    _, action, lid = cb.data.split(":")
    lid = int(lid)
    uid = cb.from_user.id
    async with repo.Session() as s:
        row = await s.get(ListingRow, lid)
        if not row:
            return await cb.answer("Оголошення вже немає в базі", show_alert=True)
        if action == "f":
            fav = await s.get(Favorite, (uid, lid))
            if fav:
                await s.delete(fav)
                msg = "Прибрано з обраного"
            else:
                s.add(Favorite(user_id=uid, listing_id=lid))
                msg = "⭐ Додано в обране"
            await s.commit()
            try:
                await cb.message.edit_reply_markup(reply_markup=listing_keyboard(row, is_fav=not fav))
            except Exception:  # noqa: BLE001
                pass
            return await cb.answer(msg)
        if action == "h":
            if not await s.get(Hidden, (uid, lid)):
                s.add(Hidden(user_id=uid, listing_id=lid))
                await s.commit()
            try:
                await cb.message.delete()
            except Exception:  # noqa: BLE001 — старі повідомлення (>48 год) видалити не можна
                await cb.message.edit_reply_markup(reply_markup=None)
            return await cb.answer("🙈 Приховано")
        if action == "b" and row.seller_hash:
            if not await s.get(BlockedSeller, (uid, row.seller_hash)):
                s.add(BlockedSeller(user_id=uid, seller_hash=row.seller_hash))
                await s.commit()
            return await cb.answer("🚫 Більше не надсилатиму оголошення цього продавця", show_alert=True)
    await cb.answer()


# ---------- обране ----------

FAV_PAGE = 8


async def favorites_view(uid: int, page: int = 0) -> tuple[str, InlineKeyboardMarkup | None]:
    async with repo.Session() as s:
        total = await s.scalar(select(func.count()).select_from(Favorite).where(Favorite.user_id == uid))
        rows = (
            await s.execute(
                select(ListingRow)
                .join(Favorite, Favorite.listing_id == ListingRow.id)
                .where(Favorite.user_id == uid)
                .order_by(Favorite.created_at.desc())
                .offset(page * FAV_PAGE)
                .limit(FAV_PAGE)
            )
        ).scalars().all()
        u = await s.get(User, uid)
    if not total:
        return "⭐ В обраному поки порожньо. Натискайте «⭐ В обране» під оголошеннями.", None
    lines = [f"⭐ <b>Обране</b> ({total}):\n"]
    kb, row = [], []
    for i, r in enumerate(rows, start=page * FAV_PAGE + 1):
        lines.append(f"{i}. " + short_line(repo.listing_from_row(r), u.setting("currency"))[2:])
        row.append(B(text=f"❌ {i}", callback_data=f"fv:r:{r.id}:{page}"))
        if len(row) == 4:
            kb.append(row)
            row = []
    if row:
        kb.append(row)
    nav = []
    if page > 0:
        nav.append(B(text="◀️", callback_data=f"fv:p:{page - 1}"))
    if (page + 1) * FAV_PAGE < total:
        nav.append(B(text="▶️", callback_data=f"fv:p:{page + 1}"))
    if nav:
        kb.append(nav)
    return "\n".join(lines) + "\n\nНатисніть ❌ N, щоб прибрати з обраного.", InlineKeyboardMarkup(inline_keyboard=kb)


@router.message(Command("fav"))
@router.message(F.text == BTN_FAV)
async def cmd_fav(message: Message, state: FSMContext) -> None:
    await state.clear()
    text, kb = await favorites_view(message.from_user.id)
    await message.answer(text, reply_markup=kb, link_preview_options=NO_PREVIEW)


@router.callback_query(F.data.startswith("fv:"))
async def on_fav(cb: CallbackQuery) -> None:
    parts = cb.data.split(":")
    page = int(parts[-1])
    if parts[1] == "r":
        async with repo.Session() as s:
            fav = await s.get(Favorite, (cb.from_user.id, int(parts[2])))
            if fav:
                await s.delete(fav)
                await s.commit()
    text, kb = await favorites_view(cb.from_user.id, page)
    try:
        await cb.message.edit_text(text, reply_markup=kb, link_preview_options=NO_PREVIEW)
    except Exception:  # noqa: BLE001
        pass
    await cb.answer()


# ---------- статистика ----------

@router.message(Command("stats"))
@router.message(F.text == BTN_STATS)
async def cmd_stats(message: Message, state: FSMContext) -> None:
    await state.clear()
    uid = message.from_user.id
    now = utcnow()
    lines = ["📊 <b>Статистика</b>\n", "<b>Ваші фільтри</b> (оголошень за добу / тиждень / місяць):"]
    async with repo.Session() as s:
        subs = (await s.execute(select(Subscription).where(Subscription.user_id == uid))).scalars().all()
    for sub in subs:
        c = await search.period_counts(uid, Filters.from_dict(sub.filters), sub.last_viewed_at)
        lines.append(f"• {escape(sub.name)}: {c['d1']} / {c['d7']} / {c['d30']}")
    if not subs:
        lines.append("• фільтрів ще немає")
    async with repo.Session() as s:
        lines.append("\n<b>Нових оголошень від власників у базі</b> (за добу):")
        for src, n in (
            await s.execute(
                select(ListingRow.source, func.count())
                .where(ListingRow.first_seen_at >= now - timedelta(days=1))
                .group_by(ListingRow.source)
            )
        ).all():
            lines.append(f"• {SOURCES.get(src, src)}: {n}")

        lines.append("\n<b>Середня ціна квартир за м² по районах Києва</b> (30 днів):")
        rows = (
            await s.execute(
                select(ListingRow.district, func.avg(ListingRow.price_usd / ListingRow.area_total), func.count())
                .where(
                    ListingRow.property_type == "flat",
                    ListingRow.district.in_(KYIV_DISTRICTS),
                    ListingRow.area_total > 10,
                    ListingRow.price_usd > 5000,
                    ListingRow.first_seen_at >= now - timedelta(days=30),
                )
                .group_by(ListingRow.district)
                .order_by(func.avg(ListingRow.price_usd / ListingRow.area_total).desc())
            )
        ).all()
        for district, avg, n in rows:
            lines.append(f"• {district}: {fmt_num(round(avg))} $/м² ({n} ог.)")
        if not rows:
            lines.append("• даних поки замало")
    await message.answer("\n".join(lines))
