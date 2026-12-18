"""DOM.RIA: пошук через JSON-ендпоінт сайту + деталі оголошення.

Якщо задано DOMRIA_API_KEY, використовується офіційний API developers.ria.com
(ті самі параметри пошуку), інакше — публічні ендпоінти, які використовує сайт.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from typing import Awaitable, Callable

from core.listing import Listing, canonical_town, resolve_kyiv_location, to_float, to_int
from core.rates import rates
from sources.base import Source

log = logging.getLogger(__name__)

# (property_type, параметри категорії)
CATEGORIES: list[tuple[str, dict]] = [
    ("flat", {"category": 1, "realty_type": 2}),
    ("house", {"category": 4}),
    ("land", {"category": 24}),
    ("commercial", {"category": 13}),
    ("garage", {"category": 30}),
]

STATE_KYIV_OBLAST = 10  # включає і місто Київ
KYIV_TZ = ZoneInfo("Europe/Kyiv")  # сайт віддає час публікації за Києвом
PHOTO_BASE = "https://cdn.riastatic.com/photos/"


class DomRiaSource(Source):
    name = "domria"
    min_delay = 1.5

    def __init__(self, api_key: str | None = None, per_category: int = 40, backfill_days: int = 7,
                 backfill_max_pages: int = 15, **kw):
        super().__init__(**kw)
        self.api_key = api_key
        self.per_category = per_category
        self.backfill_days = backfill_days
        self.backfill_max_pages = backfill_max_pages

    def _search_url(self) -> str:
        if self.api_key:
            return "https://developers.ria.com/dom/search"
        return "https://dom.ria.com/node/searchEngine/v2/"

    def _detail_url(self, rid: str) -> str:
        if self.api_key:
            return f"https://developers.ria.com/dom/info/{rid}"
        return f"https://dom.ria.com/realty/data/{rid}"

    async def search_ids(self, cat_params: dict, page: int = 0, limit: int | None = None) -> list[str]:
        params = {
            **cat_params,
            "operation": 1,  # продаж
            "state_id": STATE_KYIV_OBLAST,
            "exclude_agencies": 1,  # лише від власників
            "sort": "created_at",
            "limit": limit or self.per_category,
            "page": page,
        }
        if self.api_key:
            # Офіційний API називає тип операції operation_type (публічний ендпоінт — operation).
            params.update(api_key=self.api_key, operation_type=1)
        r = await self.get(self._search_url(), params=params)
        data = r.json()
        return [str(i) for i in data.get("items", [])]

    async def fetch_detail(self, rid: str) -> dict:
        params = {"lang_id": 4}
        if self.api_key:
            params["api_key"] = self.api_key
        r = await self.get(self._detail_url(rid), params=params)
        return r.json()

    async def fetch_new(self, is_known: Callable[[str], Awaitable[bool]], deep: bool = False) -> list[Listing]:
        out: list[Listing] = []
        cutoff = datetime.now(KYIV_TZ) - timedelta(days=self.backfill_days)
        self.seen_count = 0
        ok_searches, last_error = 0, None
        for ptype, cat in CATEGORIES:
            pages = self.backfill_max_pages if deep else 1
            for page in range(pages):
                try:
                    ids = await self.search_ids(cat, page, 100 if deep else None)
                except Exception as e:  # noqa: BLE001
                    log.warning("domria: пошук %s (стор. %d) не вдався: %s", ptype, page, e)
                    last_error = e
                    break
                ok_searches += 1
                self.seen_count += len(ids)
                reached_cutoff = False
                for rid in ids:
                    if await is_known(rid):
                        continue
                    try:
                        l = parse_detail(await self.fetch_detail(rid), ptype)
                    except Exception as e:  # noqa: BLE001
                        log.warning("domria: деталі %s не вдалися: %s", rid, e)
                        continue
                    out.append(l)
                    if deep and l.published_at and l.published_at < cutoff:
                        reached_cutoff = True  # пошук відсортований від нових — далі лише старіші
                        break
                if not ids or reached_cutoff:
                    break
                if deep:
                    log.info("domria: історія %s — стор. %d, зібрано %d", ptype, page + 1, len(out))
        if not ok_searches and last_error is not None:
            raise RuntimeError(f"жоден пошук DOM.RIA не вдався: {last_error}")
        return out


def _photos(d: dict) -> list[str]:
    photos = d.get("photos") or {}
    items = sorted(photos.values(), key=lambda p: p.get("ordering", 0)) if isinstance(photos, dict) else []
    files = [p["file"] for p in items if p.get("file")]
    if d.get("main_photo") and d["main_photo"] not in files:
        files.insert(0, d["main_photo"])
    return [PHOTO_BASE + f.replace(".jpg", "fl.jpg") for f in files[:10]]


def parse_detail(d: dict, ptype: str = "flat") -> Listing:
    rid = str(d.get("realty_id"))
    price_arr = d.get("priceArr") or {}
    price_usd = to_float(price_arr.get("1"))
    price_uah = to_float(price_arr.get("3"))
    if price_usd is None and d.get("price"):
        price_usd = rates.to_usd(d["price"], d.get("currency_type"))
    if price_uah is None and price_usd is not None:
        price_uah = rates.to_uah(price_usd, "USD")

    city = d.get("city_name_uk") or d.get("city_name")
    street = " ".join(filter(None, [d.get("street_name_uk") or d.get("street_name"), d.get("building_number_str")]))
    tags = [t.get("tag_id", "") for t in d.get("tag_uk") or []]
    hints = ["тег «Від господаря»"] if "Без-риелтора" in tags else []
    business = bool(d.get("agency_id")) or bool(d.get("agencyVerified")) or bool(d.get("realtorVerified")) or bool(
        d.get("is_developer")
    )

    rtype = (d.get("realty_type_name_uk") or "").lower()
    if ptype == "flat" and "кімнат" in rtype:
        ptype = "room"

    land = to_float(d.get("plot_area") or d.get("land_area"))
    published = None
    if d.get("publishing_date"):
        try:
            published = datetime.fromisoformat(d["publishing_date"]).replace(tzinfo=KYIV_TZ)
        except ValueError:
            pass

    desc = d.get("description_uk") or d.get("description") or ""
    title_parts = [d.get("realty_type_name_uk") or "Нерухомість"]
    if d.get("rooms_count"):
        title_parts.insert(0, f"{d['rooms_count']}-кімн.")
    listing = Listing(
        source="domria",
        external_id=rid,
        url="https://dom.ria.com/uk/" + d["beautiful_url"] if d.get("beautiful_url") else f"https://dom.ria.com/uk/{rid}",
        title=" ".join(title_parts),
        description=desc,
        price_usd=price_usd,
        price_uah=price_uah,
        price_original=to_float(d.get("price")),
        currency_original=d.get("currency_type"),
        area_total=to_float(d.get("total_square_meters")),
        area_kitchen=to_float(d.get("kitchen_square_meters")),
        land_area=land,
        rooms=to_int(d.get("rooms_count")),
        floor=to_int(d.get("floor")),
        floors_total=to_int(d.get("floors_count")),
        property_type=ptype,
        market="new" if d.get("type") == "nb" else "secondary" if ptype == "flat" else None,
        city=canonical_town(city) if city and city not in ("Київ", "Киев") else city,
        metro=d.get("metro_station_name_uk") or d.get("metro_station_name"),
        street=street or None,
        residential_complex=d.get("user_newbuild_name_uk") or d.get("user_newbuild_name"),
        lat=to_float(d.get("latitude")),
        lon=to_float(d.get("longitude")),
        photos=_photos(d),
        seller_type="business" if business else "private",
        seller_id=str(d["user_id"]) if d.get("user_id") else None,
        owner_hints=hints,
        published_at=published,
    )
    if listing.residential_complex and listing.market is None and ptype == "flat":
        listing.market = "new"
    resolve_kyiv_location(listing, d.get("district_name_uk") or d.get("district_name"))
    return listing
