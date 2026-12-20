"""Відправка сповіщень: миттєво, дайджестом, з урахуванням тихих годин."""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from aiogram import Bot
from aiogram.exceptions import TelegramForbiddenError, TelegramRetryAfter
from aiogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InputMediaPhoto,
    LinkPreviewOptions,
)
from sqlalchemy import select

from core.formatting import card, short_line
from core.listing import SOURCES, source_label
from db import repo
from db.search import repost_note
from db.models import Hidden, ListingRow, Notification, Subscription, User, utcnow

log = logging.getLogger(__name__)
B = InlineKeyboardButton
NO_PREVIEW = LinkPreviewOptions(is_disabled=True)

TZ = ZoneInfo("Europe/Kyiv")


def set_timezone(name: str) -> None:
    global TZ
    TZ = ZoneInfo(name)


def listing_keyboard(row: ListingRow, is_fav: bool = False) -> InlineKeyboardMarkup:
    d = row.data
    kb = [
        [B(text="⭐ В обраному" if is_fav else "⭐ В обране", callback_data=f"l:f:{row.id}"),
         B(text="🙈 Приховати", callback_data=f"l:h:{row.id}")],
        [B(text="🔗 Відкрити", url=row.url)],
    ]
    if d.get("lat") and d.get("lon"):
        kb[1].append(B(text="🗺 На карті", url=f"https://www.google.com/maps?q={d['lat']},{d['lon']}"))
    if row.seller_hash:
        kb.append([B(text="🚫 Блокувати продавця", callback_data=f"l:b:{row.id}")])
    return InlineKeyboardMarkup(inline_keyboard=kb)


async def send_listing(
    bot: Bot,
    user: User,
    row: ListingRow,
    sub_name: str | None = None,
    price_drop_from: float | None = None,
    reply_to: int | None = None,
    note: str | None = None,
    show_sub: bool = True,
) -> int | None:
    """Надсилає картку оголошення. Повертає message_id повідомлення з кнопками."""
    listing = repo.listing_from_row(row)
    rnote = repost_note(row)
    if rnote and (not note or rnote not in note):
        note = f"{note}\n{rnote}" if note else rnote
    async with repo.Session() as s:
        siblings = await repo.cluster_siblings(s, row)
    others = [(source_label(x.source, x.url), x.url) for x in siblings]
    currency = user.setting("currency")
    photos_mode = user.setting("photos")
    kb = listing_keyboard(row)
    for attempt in range(3):
        try:
            if photos_mode == "album" and len(listing.photos) > 1:
                text = card(listing, row.owner_level, sub_name if show_sub else None, others, currency, 1024, price_drop_from, note)
                media = [InputMediaPhoto(media=p) for p in listing.photos[:5]]
                media[0].caption = text
                media[0].parse_mode = "HTML"
                await bot.send_media_group(user.id, media)
                m = await bot.send_message(user.id, "⬆️ Дії з оголошенням:", reply_markup=kb)
            elif photos_mode in ("one", "album") and listing.photos:
                text = card(listing, row.owner_level, sub_name if show_sub else None, others, currency, 1024, price_drop_from, note)
                m = await bot.send_photo(user.id, listing.photos[0], caption=text, reply_markup=kb,
                                         reply_to_message_id=reply_to)
            else:
                text = card(listing, row.owner_level, sub_name if show_sub else None, others, currency, 4096, price_drop_from, note)
                m = await bot.send_message(user.id, text, reply_markup=kb, link_preview_options=NO_PREVIEW,
                                           reply_to_message_id=reply_to)
            return m.message_id
        except TelegramRetryAfter as e:
            await asyncio.sleep(e.retry_after + 1)
        except TelegramForbiddenError:
            log.info("Користувач %s заблокував бота", user.id)
            return None
        except Exception as e:  # noqa: BLE001 — напр. Telegram не зміг завантажити фото
            if photos_mode != "none":
                log.warning("Фото не надіслано (%s), надсилаю текстом", e)
                photos_mode = "none"
                continue
            raise
    return None


def _parse_hm(s: str | None) -> time | None:
    if not s:
        return None
    h, m = s.split(":")
    return time(int(h), int(m))


def in_quiet_hours(user: User, now: datetime) -> bool:
    start, end = _parse_hm(user.setting("quiet_from")), _parse_hm(user.setting("quiet_to"))
    if not start or not end or start == end:
        return False
    t = now.time()
    return start <= t < end if start < end else (t >= start or t < end)


def digest_due(user: User, now: datetime) -> bool:
    """Чи настав час дайджесту, який ще не надсилався."""
    last = user.last_digest_at.replace(tzinfo=ZoneInfo("UTC")).astimezone(TZ) if user.last_digest_at else None
    for hm in user.setting("digest_times") or []:
        slot = datetime.combine(now.date(), _parse_hm(hm), TZ)
        if slot > now:
            slot -= timedelta(days=1)
        if now - slot < timedelta(hours=12) and (last is None or last < slot):
            return True
    return False


async def _pending(user_id: int) -> list[tuple[Notification, ListingRow, str | None]]:
    async with repo.Session() as s:
        rows = (
            await s.execute(
                select(Notification, ListingRow, Subscription.name)
                .join(ListingRow, ListingRow.id == Notification.listing_id)
                .outerjoin(Subscription, Subscription.id == Notification.subscription_id)
                .where(
                    Notification.user_id == user_id,
                    Notification.sent_at.is_(None),
                    Notification.skipped.is_(False),
                )
                .order_by(Notification.id)
            )
        ).all()
        return [tuple(r) for r in rows]


async def _mark(nid: int, message_id: int | None = None, skipped: bool = False) -> None:
    async with repo.Session() as s:
        n = await s.get(Notification, nid)
        n.sent_at = utcnow()
        n.message_id = message_id
        n.skipped = skipped
        await s.commit()


async def _duplicate_of(n: Notification, row: ListingRow) -> Notification | None:
    """Уже надіслане сповіщення про те саме оголошення з іншого сайту."""
    if n.kind != "new" or not row.cluster_id:
        return None
    async with repo.Session() as s:
        return await s.scalar(
            select(Notification)
            .join(ListingRow, ListingRow.id == Notification.listing_id)
            .where(
                Notification.user_id == n.user_id,
                Notification.kind == "new",
                Notification.sent_at.is_not(None),
                Notification.skipped.is_(False),
                ListingRow.cluster_id == row.cluster_id,
                ListingRow.id != row.id,
            )
            .limit(1)
        )


async def _is_hidden(user_id: int, listing_id: int) -> bool:
    async with repo.Session() as s:
        return await s.get(Hidden, (user_id, listing_id)) is not None


async def dispatch(bot: Bot, max_per_user: int = 15) -> None:
    """Викликається щохвилини планувальником."""
    now = datetime.now(TZ)
    async with repo.Session() as s:
        user_ids = set(
            (
                await s.execute(
                    select(Notification.user_id).where(
                        Notification.sent_at.is_(None), Notification.skipped.is_(False)
                    )
                )
            ).scalars()
        )
    for uid in user_ids:
        async with repo.Session() as s:
            user = await s.get(User, uid)
        if not user or user.paused or in_quiet_hours(user, now):
            continue
        if user.setting("mode") == "digest":
            if digest_due(user, now):
                await send_digest(bot, user)
            continue
        for n, row, sub_name in (await _pending(uid))[:max_per_user]:
            try:
                await _send_one(bot, user, n, row, sub_name)
            except Exception as e:  # noqa: BLE001
                log.exception("Помилка надсилання %s користувачу %s: %s", n.id, uid, e)
                await _mark(n.id, skipped=True)
            await asyncio.sleep(1.1)  # ліміт Telegram: ~1 повідомлення/с в один чат


async def _send_one(bot: Bot, user: User, n: Notification, row: ListingRow, sub_name: str | None) -> None:
    if await _is_hidden(user.id, row.id):
        return await _mark(n.id, skipped=True)
    dup = await _duplicate_of(n, row)
    if dup:
        src = source_label(row.source, row.url)
        try:
            await bot.send_message(
                user.id,
                f'ℹ️ Це оголошення також є на <a href="{row.url}">{src}</a>',
                reply_to_message_id=dup.message_id,
                link_preview_options=NO_PREVIEW,
            )
        except Exception:  # noqa: BLE001 — повідомлення могли видалити
            pass
        return await _mark(n.id, skipped=True)
    mid = await send_listing(bot, user, row, sub_name=sub_name, price_drop_from=n.old_price if n.kind == "price_drop" else None)
    await _mark(n.id, message_id=mid)


async def send_digest(bot: Bot, user: User) -> None:
    pending = await _pending(user.id)
    currency = user.setting("currency")
    groups: dict[str, list[str]] = {}
    for n, row, sub_name in pending:
        if await _is_hidden(user.id, row.id) or await _duplicate_of(n, row):
            await _mark(n.id, skipped=True)
            continue
        l = repo.listing_from_row(row)
        prefix = "📉 " if n.kind == "price_drop" else ""
        groups.setdefault(sub_name or "Зниження цін", []).append(prefix + short_line(l, currency))
        await _mark(n.id)
    async with repo.Session() as s:
        u = await s.get(User, user.id)
        u.last_digest_at = utcnow()
        await s.commit()
    if not groups:
        return
    total = sum(len(v) for v in groups.values())
    chunks, cur = [], f"🗞 <b>Дайджест: {total} нових оголошень</b>\n"
    for name, lines in groups.items():
        for piece in [f"\n🔔 <b>{name}</b>"] + lines:
            if len(cur) + len(piece) > 3800:
                chunks.append(cur)
                cur = ""
            cur += piece + "\n"
    chunks.append(cur)
    for c in chunks:
        await bot.send_message(user.id, c, link_preview_options=NO_PREVIEW)
        await asyncio.sleep(1.1)
