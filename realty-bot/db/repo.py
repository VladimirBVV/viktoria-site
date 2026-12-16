"""Операції з базою: збереження оголошень, дедуплікація, черга сповіщень."""
from __future__ import annotations

import hashlib
import logging
import re
from dataclasses import asdict
from datetime import datetime, timedelta, timezone

from sqlalchemy import and_, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from core import owner
from core.filters import Filters, match
from core.listing import Listing, norm
from db.models import (
    Base,
    BlockedSeller,
    Favorite,
    Hidden,
    ListingRow,
    Notification,
    PriceHistory,
    SourceState,
    Subscription,
    User,
    utcnow,
)

log = logging.getLogger(__name__)

engine = None
Session: async_sessionmaker[AsyncSession] | None = None


async def init_db(url: str) -> None:
    global engine, Session
    engine = create_async_engine(url, future=True)
    Session = async_sessionmaker(engine, expire_on_commit=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        if url.startswith("sqlite"):
            await conn.run_sync(_sqlite_add_missing_columns)


def _sqlite_add_missing_columns(conn) -> None:
    """Мінімальна міграція: додає нові колонки до вже існуючих таблиць SQLite."""
    for table in Base.metadata.sorted_tables:
        existing = {row[1] for row in conn.execute(text(f"PRAGMA table_info({table.name})"))}
        for col in table.columns:
            if col.name not in existing:
                ddl = col.type.compile(dialect=conn.dialect)
                conn.execute(text(f"ALTER TABLE {table.name} ADD COLUMN {col.name} {ddl}"))
                log.info("Міграція: додано колонку %s.%s", table.name, col.name)


def to_utc_naive(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


# ---------- серіалізація ----------

def listing_to_dict(l: Listing) -> dict:
    d = asdict(l)
    d.pop("seller_id", None)  # сирий ID продавця не зберігаємо
    if l.published_at:
        d["published_at"] = l.published_at.isoformat()
    return d


def listing_from_row(row: ListingRow) -> Listing:
    d = dict(row.data)
    if d.get("published_at"):
        try:
            d["published_at"] = datetime.fromisoformat(d["published_at"])
        except ValueError:
            d["published_at"] = None
    return Listing(**{k: v for k, v in d.items() if k in Listing.__dataclass_fields__})


def seller_hash(source: str, seller_id: str | None) -> str | None:
    if not seller_id:
        return None
    return hashlib.sha256(f"{source}:{seller_id}".encode()).hexdigest()[:32]


# ---------- збереження та дедуплікація ----------

async def known_ids(s: AsyncSession, source: str, ids: list[str]) -> set[str]:
    if not ids:
        return set()
    res = await s.execute(
        select(ListingRow.external_id).where(ListingRow.source == source, ListingRow.external_id.in_(ids))
    )
    return set(res.scalars())


async def is_known(source: str, external_id: str) -> bool:
    async with Session() as s:
        return bool(await known_ids(s, source, [external_id]))


async def find_duplicate(s: AsyncSession, l: Listing) -> ListingRow | None:
    """Те саме оголошення на іншому сайті: схожі тип, місто, кімнати, площа (±2%) і ціна (±3%)."""
    if not l.price_usd or not l.area_total:
        return None
    since = utcnow() - timedelta(days=21)
    q = select(ListingRow).where(
        ListingRow.source != l.source,
        ListingRow.property_type == l.property_type,
        ListingRow.first_seen_at >= since,
        ListingRow.city == l.city,
        ListingRow.area_total.between(l.area_total * 0.98 - 0.5, l.area_total * 1.02 + 0.5),
        ListingRow.price_usd.between(l.price_usd * 0.97, l.price_usd * 1.03),
    )
    if l.rooms is not None:
        q = q.where(ListingRow.rooms == l.rooms)
    for row in (await s.execute(q.limit(5))).scalars():
        if l.district and row.district and l.district != row.district:
            continue
        return row
    return None


REPOST_MIN_GAP_DAYS = 7  # менший інтервал — це дубль, а не повторна публікація
REPOST_LOOKBACK_DAYS = 400  # на OLX трапляються оголошення, що «висять» понад рік


_WORD = re.compile(r"[a-zа-яіїєґ']{4,}|\d{2,}[а-яa-z]?")


def text_tokens(title: str | None, description: str | None) -> set[str]:
    return set(_WORD.findall(norm(f"{title or ''} {description or ''}")))


def text_similarity(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


REPOST_TEXT_SIMILARITY = 0.3  # частка спільних слів в описі (власники зазвичай переносять свій текст)


def _price_plausible(new: float | None, old: float | None) -> bool:
    """При повторній публікації ціну частіше знижують; різниця понад −25%/+10% — інший об'єкт."""
    if not new or not old:
        return True
    return old * 0.75 <= new <= old * 1.10


def _same_distinctive_price(a: float | None, b: float | None) -> bool:
    """Однакова «некругла» ціна (напр. 2 087 310 грн — OLX перераховує долари власника за своїм курсом).
    Круглі ціни (80 000 $) не враховуються: у типових будинках різні квартири часто коштують однаково."""
    if not a or not b or abs(a - b) > 0.005 * max(a, b):
        return False
    return round(a) % 1000 != 0


async def find_repost(s: AsyncSession, l: Listing, published: datetime) -> ListingRow | None:
    """Попередня публікація того самого об'єкта (видалили й виставили знову або продублювали).

    Попереднє оголошення має бути опубліковане щонайменше на 7 днів раніше, з тим самим типом, містом,
    районом, кімнатами і площею, правдоподібною ціною (−25%…+10%), і додатково:
    • той самий продавець, або
    • схожий текст оголошення (≥30% спільних слів) або та сама «некругла» ціна, плюс для квартир — той самий
      поверх/поверховість, для будинків/ділянок — та сама площа ділянки.
    Лише збіг площі й поверху не рахується: у типових будинках таких квартир багато.
    """
    if not l.area_total and not l.land_area:
        return None
    sh = seller_hash(l.source, l.seller_id)
    q = select(ListingRow).where(
        ListingRow.property_type == l.property_type,
        ListingRow.city == l.city,
        func.coalesce(ListingRow.published_at, ListingRow.first_seen_at) <= published - timedelta(days=REPOST_MIN_GAP_DAYS),
        func.coalesce(ListingRow.published_at, ListingRow.first_seen_at) >= published - timedelta(days=REPOST_LOOKBACK_DAYS),
    )
    if l.area_total:
        q = q.where(ListingRow.area_total.between(l.area_total * 0.97 - 0.3, l.area_total * 1.03 + 0.3))
    if l.rooms is not None:
        q = q.where((ListingRow.rooms == l.rooms) | ListingRow.rooms.is_(None))
    candidates = (
        # Найближча попередня публікація — так будується ланцюжок v1 → v2 → v3.
        await s.execute(q.order_by(func.coalesce(ListingRow.published_at, ListingRow.first_seen_at).desc()).limit(50))
    ).scalars().all()

    def close(a, b, tol):
        return a is not None and b is not None and abs(a - b) <= max(tol * max(a, b), 0.3)

    tokens = text_tokens(l.title, l.description)
    for row in candidates:
        d = row.data or {}
        if l.district and row.district and l.district != row.district:
            continue
        if not _price_plausible(l.price_usd, row.price_usd):
            continue
        if l.street and d.get("street") and norm(l.street) != norm(d["street"]):
            continue
        if sh and row.seller_hash == sh:
            if not l.area_total or close(l.area_total, row.area_total, 0.03):
                return row
            continue
        same_price = _same_distinctive_price(l.price_original or l.price_usd, d.get("price_original") or row.price_usd)
        if not same_price and text_similarity(tokens, text_tokens(d.get("title"), d.get("description"))) < REPOST_TEXT_SIMILARITY:
            continue
        if l.property_type in ("flat", "room", "commercial"):
            if (
                close(l.area_total, row.area_total, 0.015)
                and l.floor is not None and l.floor == d.get("floor")
                and (l.floors_total is None or d.get("floors_total") is None or l.floors_total == d.get("floors_total"))
            ):
                return row
        elif l.property_type in ("house", "land"):
            same_land = close(l.land_area, d.get("land_area"), 0.02)
            same_area = l.area_total is None or close(l.area_total, row.area_total, 0.02)
            if same_land and same_area:
                return row
    return None


async def ingest(source: str, listings: list[Listing], seller_threshold: int = 3) -> tuple[list[int], list[tuple[int, float]], bool]:
    """Зберігає оголошення. Повертає (id нових, [(id, стара ціна)] зі зниженою ціною, чи це був перший запуск)."""
    new_ids: list[int] = []
    drops: list[tuple[int, float]] = []
    async with Session() as s:
        state = await s.get(SourceState, source)
        if state is None:
            state = SourceState(source=source)
            s.add(state)
        bootstrap = not state.bootstrapped
        existing = {
            r.external_id: r
            for r in (
                await s.execute(
                    select(ListingRow).where(
                        ListingRow.source == source,
                        ListingRow.external_id.in_([l.external_id for l in listings]),
                    )
                )
            ).scalars()
        }
        now = utcnow()
        # Від старших до новіших: тоді при першому заповненні бази повтори теж розпізнаються.
        listings = sorted(listings, key=lambda x: to_utc_naive(x.published_at) or now)
        for l in listings:
            row = existing.get(l.external_id)
            if row:
                row.last_seen_at = now
                if l.price_usd and row.price_usd and l.price_usd < row.price_usd * 0.99:
                    drops.append((row.id, row.price_usd))
                    s.add(PriceHistory(listing_id=row.id, price_usd=l.price_usd))
                    row.price_usd = l.price_usd
                    data = dict(row.data)
                    data.update(price_usd=l.price_usd, price_uah=l.price_uah, price_original=l.price_original)
                    row.data = data
                continue
            sh = seller_hash(source, l.seller_id)
            seller_ads = 0
            if sh:
                seller_ads = 1 + (
                    await s.scalar(
                        select(func.count()).where(
                            ListingRow.seller_hash == sh,
                            ListingRow.last_seen_at >= now - timedelta(days=60),
                        )
                    )
                    or 0
                )
            level, reasons = owner.score(l, seller_ads, seller_threshold)
            row = ListingRow(
                source=source,
                external_id=l.external_id,
                url=l.url,
                data=listing_to_dict(l),
                property_type=l.property_type,
                city=l.city,
                district=l.district,
                rooms=l.rooms,
                area_total=l.area_total,
                price_usd=l.price_usd,
                seller_hash=sh,
                owner_level=level,
                owner_reasons=reasons,
                first_seen_at=now,
                last_seen_at=now,
                # дата з сайту не може бути «в майбутньому» відносно моменту, коли ми її побачили
                published_at=min(to_utc_naive(l.published_at) or now, now),
            )
            repost = await find_repost(s, l, row.published_at)
            dup = None if repost else await find_duplicate(s, l)
            if repost:
                row.repost_of_id = repost.id
                row.repost_count = (repost.repost_count or 0) + 1
                row.first_published_at = repost.first_published_at or repost.published_at or repost.first_seen_at
                row.first_price_usd = repost.first_price_usd or repost.price_usd
            s.add(row)
            await s.flush()
            if dup:
                cluster = dup.cluster_id or dup.id
                dup.cluster_id = cluster
                row.cluster_id = cluster
            if l.price_usd:
                s.add(PriceHistory(listing_id=row.id, price_usd=l.price_usd))
            new_ids.append(row.id)
        state.bootstrapped = True
        await s.commit()
    return new_ids, drops, bootstrap


# ---------- черга сповіщень ----------

async def enqueue_new(listing_ids: list[int]) -> int:
    """Перевіряє нові оголошення на відповідність підпискам і ставить сповіщення в чергу."""
    if not listing_ids:
        return 0
    count = 0
    async with Session() as s:
        subs = (
            await s.execute(
                select(Subscription, User)
                .join(User, User.id == Subscription.user_id)
                .where(Subscription.active.is_(True), User.paused.is_(False))
            )
        ).all()
        if not subs:
            return 0
        blocked: dict[int, set[str]] = {}
        for b in (await s.execute(select(BlockedSeller))).scalars():
            blocked.setdefault(b.user_id, set()).add(b.seller_hash)
        rows = (await s.execute(select(ListingRow).where(ListingRow.id.in_(listing_ids)))).scalars().all()
        for row in rows:
            l = listing_from_row(row)
            matched_users: set[int] = set()
            for sub, user in subs:
                if user.id in matched_users or user.setting("mode") == "manual":
                    continue
                if row.seller_hash and row.seller_hash in blocked.get(user.id, ()):
                    continue
                f = Filters.from_dict(sub.filters)
                if f.hide_reposts and row.repost_of_id:
                    continue
                ok, _ = match(l, f, row.owner_level)
                if not ok:
                    continue
                matched_users.add(user.id)
                s.add(Notification(user_id=user.id, listing_id=row.id, subscription_id=sub.id, kind="new"))
                count += 1
        await s.commit()
    return count


async def enqueue_price_drops(drops: list[tuple[int, float]]) -> int:
    count = 0
    if not drops:
        return 0
    async with Session() as s:
        for listing_id, old_price in drops:
            row = await s.get(ListingRow, listing_id)
            if not row or not row.price_usd:
                continue
            users = set(
                (
                    await s.execute(
                        select(Notification.user_id).where(
                            Notification.listing_id == listing_id,
                            Notification.kind == "new",
                            Notification.sent_at.is_not(None),
                            Notification.skipped.is_(False),
                        )
                    )
                ).scalars()
            ) | set((await s.execute(select(Favorite.user_id).where(Favorite.listing_id == listing_id))).scalars())
            hidden = set((await s.execute(select(Hidden.user_id).where(Hidden.listing_id == listing_id))).scalars())
            for uid in users - hidden:
                user = await s.get(User, uid)
                if not user or user.paused or user.setting("mode") == "manual" or not user.setting("price_drops"):
                    continue
                exists = await s.scalar(
                    select(Notification.id).where(
                        Notification.user_id == uid,
                        Notification.listing_id == listing_id,
                        Notification.kind == "price_drop",
                        Notification.price_key == int(row.price_usd),
                    )
                )
                if exists:
                    continue
                s.add(
                    Notification(
                        user_id=uid,
                        listing_id=listing_id,
                        kind="price_drop",
                        price_key=int(row.price_usd),
                        old_price=old_price,
                    )
                )
                count += 1
        await s.commit()
    return count


async def recent_matches(filters: Filters, days: int = 3, limit: int = 10) -> list[ListingRow]:
    """Останні оголошення з бази, що підходять під фільтр (для «Показати останні збіги»)."""
    async with Session() as s:
        rows = (
            await s.execute(
                select(ListingRow)
                .where(ListingRow.first_seen_at >= utcnow() - timedelta(days=days))
                .order_by(ListingRow.first_seen_at.desc())
                .limit(3000)
            )
        ).scalars()
        out = []
        for row in rows:
            if match(listing_from_row(row), filters, row.owner_level)[0]:
                out.append(row)
                if len(out) >= limit:
                    break
        return out


async def cluster_siblings(s: AsyncSession, row: ListingRow) -> list[ListingRow]:
    if not row.cluster_id:
        return []
    return list(
        (
            await s.execute(
                select(ListingRow).where(and_(ListingRow.cluster_id == row.cluster_id, ListingRow.id != row.id))
            )
        ).scalars()
    )
