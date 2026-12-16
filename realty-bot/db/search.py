"""Пошук оголошень у базі за фільтром і періодом (режим «за запитом»)."""
from __future__ import annotations

import statistics
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import func, select

from core.filters import Filters, fmt_num, match
from db import repo
from db.models import BlockedSeller, Hidden, ListingRow, PriceHistory, utcnow

# Період: код -> (підпис, тривалість)
PERIODS: dict[str, tuple[str, timedelta | None]] = {
    "new": ("🆕 Нові з минулого перегляду", None),
    "d1": ("За добу", timedelta(days=1)),
    "d3": ("За 3 дні", timedelta(days=3)),
    "d7": ("За тиждень", timedelta(days=7)),
    "d30": ("За місяць", timedelta(days=30)),
}
KINDS = {
    "all": "усі",
    "cheap": "🔥 нижче ринку",
    "drop": "📉 знизили ціну",
    "repost": "🔁 повторні публікації",
}
SORTS = {
    "new": "🕐 спочатку нові",
    "price": "💵 спочатку дешевші",
    "ppm2": "💲 найнижча ціна за м²",
    "area": "📐 спочатку більші",
}
CHEAP_THRESHOLD = 0.15  # на скільки нижче медіани, щоб вважати «вигідним»
CHEAP_MAX = 0.50  # ще дешевше — майже завжди помилка в ціні, розстрочка, частка чи «ціна за м²» замість повної
MIN_GROUP = 5  # мінімум оголошень для надійної медіани


def effective_date(row: ListingRow) -> datetime:
    return row.published_at or row.first_seen_at


def unit_price(row: ListingRow) -> float | None:
    """Ціна за м² (для ділянок — за сотку)."""
    if not row.price_usd or row.price_usd < 1000:
        return None
    if row.property_type == "land":
        land = (row.data or {}).get("land_area")
        return row.price_usd / land if land else None
    if row.area_total and row.area_total > 8:
        return row.price_usd / row.area_total
    return None


KYIV = ZoneInfo("Europe/Kyiv")


def repost_note(row: ListingRow) -> str | None:
    """«🔁 Повторна публікація: вперше 12.11.2026 (35 дн. тому) за 85 000 $ → зараз −7%»."""
    if not row.repost_of_id:
        return None
    first = row.first_published_at or effective_date(row)
    days = max(0, (utcnow() - first).days)
    nth = f" (виставлено {row.repost_count + 1}-й раз)" if (row.repost_count or 1) > 1 else ""
    note = (
        f"🔁 Повторна публікація{nth}: вперше {first.replace(tzinfo=ZoneInfo('UTC')).astimezone(KYIV):%d.%m.%Y} "
        f"({days} дн. на ринку)"
    )
    if row.first_price_usd:
        note += f" за {fmt_num(round(row.first_price_usd))} $"
        if row.price_usd and abs(row.price_usd - row.first_price_usd) / row.first_price_usd >= 0.01:
            pct = round((row.price_usd / row.first_price_usd - 1) * 100)
            note += f" → зараз {'+' if pct > 0 else '−'}{abs(pct)}%"
    return note


def _add_note(res: "SearchResult", row: ListingRow, note: str | None) -> None:
    if note:
        res.notes[row.id] = (res.notes[row.id] + "\n" + note) if row.id in res.notes else note


@dataclass
class SearchResult:
    rows: list[ListingRow] = field(default_factory=list)
    notes: dict[int, str] = field(default_factory=dict)  # listing_id -> пояснення (знижка, падіння ціни)


async def _candidates(user_id: int, filters: Filters, since: datetime) -> list[ListingRow]:
    async with repo.Session() as s:
        date_col = func.coalesce(ListingRow.published_at, ListingRow.first_seen_at)
        rows = (
            await s.execute(
                select(ListingRow).where(date_col >= since).order_by(date_col.desc()).limit(20000)
            )
        ).scalars().all()
        hidden = set((await s.execute(select(Hidden.listing_id).where(Hidden.user_id == user_id))).scalars())
        blocked = set(
            (await s.execute(select(BlockedSeller.seller_hash).where(BlockedSeller.user_id == user_id))).scalars()
        )
    out, clusters = [], set()
    for row in rows:
        if row.id in hidden or (row.seller_hash and row.seller_hash in blocked):
            continue
        if filters.hide_reposts and row.repost_of_id:
            continue
        if not match(repo.listing_from_row(row), filters, row.owner_level)[0]:
            continue
        if row.cluster_id:  # те саме оголошення з іншого сайту — показуємо один раз
            if row.cluster_id in clusters:
                continue
            clusters.add(row.cluster_id)
        out.append(row)
    return out


async def market_medians(days: int = 60) -> dict[tuple, tuple[float, int]]:
    """Медіана ціни за м² (сотку) по групах: тип+місто+район+кімнати, з укрупненням."""
    since = utcnow() - timedelta(days=days)
    async with repo.Session() as s:
        rows = (await s.execute(select(ListingRow).where(ListingRow.first_seen_at >= since))).scalars().all()
    groups: dict[tuple, list[float]] = {}
    for r in rows:
        up = unit_price(r)
        if up is None or r.owner_level == "red":
            continue
        rooms = min(r.rooms or 0, 4)
        for key in (
            (r.property_type, r.city, r.district, rooms),
            (r.property_type, r.city, r.district),
            (r.property_type, r.city),
        ):
            groups.setdefault(key, []).append(up)
    return {k: (statistics.median(v), len(v)) for k, v in groups.items() if len(v) >= MIN_GROUP}


def market_for(row: ListingRow, medians: dict) -> tuple[float, int, str] | None:
    rooms = min(row.rooms or 0, 4)
    for key, label in (
        ((row.property_type, row.city, row.district, rooms), "серед схожих у районі"),
        ((row.property_type, row.city, row.district), "по району"),
        ((row.property_type, row.city), "по місту"),
    ):
        if key in medians:
            med, n = medians[key]
            return med, n, label
    return None


def cheap_note(row: ListingRow, medians: dict) -> tuple[float, str] | None:
    up = unit_price(row)
    m = market_for(row, medians)
    if up is None or not m:
        return None
    med, n, label = m
    discount = 1 - up / med
    unit = "сотку" if row.property_type == "land" else "м²"
    return discount, (
        f"🔥 На {round(discount * 100)}% дешевше за медіану {label}: "
        f"{fmt_num(round(up))} vs {fmt_num(round(med))} $/{unit} (з {n} оголошень)"
    )


async def price_drops(listing_ids: list[int], since: datetime) -> dict[int, float]:
    """listing_id -> попередня (вища) ціна, якщо ціну знижували після since."""
    if not listing_ids:
        return {}
    async with repo.Session() as s:
        hist = (
            await s.execute(
                select(PriceHistory)
                .where(PriceHistory.listing_id.in_(listing_ids))
                .order_by(PriceHistory.listing_id, PriceHistory.at)
            )
        ).scalars().all()
    by_id: dict[int, list[PriceHistory]] = {}
    for h in hist:
        by_id.setdefault(h.listing_id, []).append(h)
    out = {}
    for lid, items in by_id.items():
        if len(items) < 2:
            continue
        last = items[-1]
        before = [h.price_usd for h in items[:-1]]
        if last.at >= since and max(before) > last.price_usd * 1.005:
            out[lid] = max(before)
    return out


def sort_rows(rows: list[ListingRow], sort: str) -> list[ListingRow]:
    if sort == "price":
        return sorted(rows, key=lambda r: (r.price_usd is None, r.price_usd or 0))
    if sort == "ppm2":
        return sorted(rows, key=lambda r: (unit_price(r) is None, unit_price(r) or 0))
    if sort == "area":
        return sorted(rows, key=lambda r: (r.area_total is None, -(r.area_total or 0)))
    return sorted(rows, key=effective_date, reverse=True)


def period_since(period: str, last_viewed: datetime | None) -> datetime:
    now = utcnow()
    if period == "new":
        return last_viewed or now - timedelta(days=1)
    return now - PERIODS[period][1]


async def search(
    user_id: int,
    filters: Filters,
    period: str,
    kind: str = "all",
    sort: str = "new",
    last_viewed: datetime | None = None,
    since: datetime | None = None,
) -> SearchResult:
    since = since or period_since(period, last_viewed)
    res = SearchResult()
    if kind == "drop":
        # Зниження ціни — серед оголошень за останні 90 днів, ціну яких знизили за період.
        rows = await _candidates(user_id, filters, utcnow() - timedelta(days=90))
        drops = await price_drops([r.id for r in rows], since)
        res.rows = [r for r in rows if r.id in drops]
        for r in res.rows:
            pct = round((1 - (r.price_usd or 0) / drops[r.id]) * 100)
            res.notes[r.id] = f"📉 Ціну знижено на {pct}%: було {fmt_num(round(drops[r.id]))} $"
    else:
        res.rows = await _candidates(user_id, filters, since)
        if kind == "cheap":
            medians = await market_medians()
            cheap = []
            for r in res.rows:
                c = cheap_note(r, medians)
                if c and CHEAP_THRESHOLD <= c[0] <= CHEAP_MAX:
                    cheap.append((c[0], r))
                    res.notes[r.id] = c[1]
            res.rows = [r for _, r in sorted(cheap, key=lambda x: -x[0])]
        elif kind == "repost":
            res.rows = [r for r in res.rows if r.repost_of_id]
    for r in res.rows:
        _add_note(res, r, repost_note(r))
    if kind == "cheap" and sort == "new":  # для «нижче ринку» за замовчуванням — найвигідніші першими
        return res
    res.rows = sort_rows(res.rows, sort)
    return res


async def period_counts(user_id: int, filters: Filters, last_viewed: datetime | None) -> dict[str, int]:
    """Скільки оголошень у кожному періоді — щоб показати цифри на кнопках."""
    now = utcnow()
    since_new = period_since("new", last_viewed)
    oldest = min(now - timedelta(days=30), since_new)
    rows = await _candidates(user_id, filters, oldest)
    counts = {}
    for code in PERIODS:
        since = period_since(code, last_viewed)
        counts[code] = sum(1 for r in rows if effective_date(r) >= since)
    return counts
