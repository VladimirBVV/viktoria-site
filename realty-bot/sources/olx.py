"""OLX: сторінки пошуку з фільтром «Приватна особа», дані беруться з вбудованого
JSON (window.__PRERENDERED_STATE__), а не з HTML-розмітки."""
from __future__ import annotations

import json
import logging
import re
from datetime import datetime
from typing import Awaitable, Callable

from core.listing import Listing, canonical_town, resolve_kyiv_location, to_float, to_int
from core.rates import rates
from sources.base import Source

log = logging.getLogger(__name__)

BASE = "https://www.olx.ua/uk/nedvizhimost/"
# (property_type, шлях категорії, регіони) — 'ko' = Київська обл. разом із Києвом,
# 'kiev' окремо додаємо для квартир, бо там найбільший потік оголошень.
CATEGORIES: list[tuple[str, str, list[str]]] = [
    ("flat", "kvartiry/prodazha-kvartir", ["kiev", "ko"]),
    ("house", "doma/prodazha-domov", ["ko"]),
    ("land", "zemlya/prodazha-zemli", ["ko"]),
    ("commercial", "kommercheskaya-nedvizhimost/prodazha-kommercheskoy-nedvizhimosti", ["ko"]),
    ("room", "komnaty/prodazha-komnat", ["ko"]),
    ("garage", "garazhy-parkovki/prodazha-garazhey-parkovok", ["ko"]),
]

_STATE_RE = re.compile(r"window\.__PRERENDERED_STATE__\s*=\s*(\".*?\");\s*\n", re.S)

ROOMS_MAP = {
    "odnokomnatnye": 1,
    "dvuhkomnatnye": 2,
    "trehkomnatnye": 3,
    "chetyrehkomnatnye": 4,
    "pyatikomnatnye": 5,
    "shestikomnatnye": 6,
}


class OlxSource(Source):
    name = "olx"
    min_delay = 3.0

    def __init__(self, pages: int = 2, backfill_pages: int = 10, **kw):
        super().__init__(**kw)
        self.pages = pages
        self.backfill_pages = backfill_pages

    def search_url(self, path: str, region: str, page: int = 1) -> str:
        url = f"{BASE}{path}/{region}/?search%5Bprivate_business%5D=private&search%5Border%5D=created_at:desc"
        if page > 1:
            url += f"&page={page}"
        return url

    async def fetch_new(self, is_known: Callable[[str], Awaitable[bool]], deep: bool = False) -> list[Listing]:
        seen: dict[str, Listing] = {}
        ok_pages, last_error = 0, None
        for ptype, path, regions in CATEGORIES:
            for region in regions:
                for page in range(1, (self.backfill_pages if deep else self.pages) + 1):
                    try:
                        r = await self.get(self.search_url(path, region, page))
                        ads = extract_ads(r.text)
                    except Exception as e:  # noqa: BLE001
                        log.warning("olx: %s/%s стор.%d: %s", path, region, page, e)
                        last_error = e
                        break
                    ok_pages += 1
                    for ad in ads:
                        try:
                            l = parse_ad(ad, ptype)
                        except Exception as e:  # noqa: BLE001
                            log.debug("olx: не вдалося розібрати %s: %s", ad.get("id"), e)
                            continue
                        seen.setdefault(l.external_id, l)
                    # Не гортаємо далі, якщо на сторінці немає нічого нового (крім реклами).
                    fresh = [a for a in ads if not a.get("isPromoted")]
                    if not deep and fresh and all([await is_known(str(a["id"])) for a in fresh]):
                        break
        if not ok_pages and last_error is not None:
            raise RuntimeError(f"жодна сторінка OLX не завантажилась: {last_error}")
        self.seen_count = len(seen)
        # Повертаємо всі (і відомі теж): для відомих оновлюється ціна → сповіщення про зниження.
        return list(seen.values())


def extract_ads(html: str) -> list[dict]:
    m = _STATE_RE.search(html)
    if not m:
        raise ValueError("на сторінці OLX не знайдено __PRERENDERED_STATE__ — можливо, змінилась структура")
    state = json.loads(json.loads(m.group(1)))
    return state["listing"]["listing"]["ads"]


def _param(ad: dict, key: str):
    for p in ad.get("params") or []:
        if p.get("key") == key:
            return p.get("normalizedValue"), p.get("value")
    return None, None


def parse_ad(ad: dict, ptype: str) -> Listing:
    price = (ad.get("price") or {}).get("regularPrice") or {}
    amount = to_float(price.get("value"))
    currency = price.get("currencyCode")
    loc = ad.get("location") or {}
    city = loc.get("cityName")

    rooms_norm, rooms_val = _param(ad, "number_of_rooms_string")
    rooms = ROOMS_MAP.get(rooms_norm) if rooms_norm else None
    if rooms is None:
        rooms = to_int(_param(ad, "number_of_rooms")[0] or rooms_val)

    market_norm, _ = _param(ad, "apartments_object_type")
    market = {"primary_market": "new", "secondary_market": "secondary"}.get(market_norm or "")

    land_norm, land_val = _param(ad, "land_area")
    if ptype == "land" and land_norm is None:
        land_norm, land_val = _param(ad, "total_area")
    land = to_float(land_norm)
    if land is not None and land_val and "га" in str(land_val):
        land *= 100

    user = ad.get("user") or {}
    business = bool(ad.get("isBusiness")) or bool(user.get("company_name"))

    published = None
    if ad.get("createdTime"):
        try:
            published = datetime.fromisoformat(ad["createdTime"])
        except ValueError:
            pass

    mp = ad.get("map") or {}
    listing = Listing(
        source="olx",
        external_id=str(ad["id"]),
        url=ad.get("url") or "",
        title=ad.get("title") or "",
        description=re.sub(r"<br\s*/?>", "\n", ad.get("description") or ""),
        price_usd=rates.to_usd(amount, currency),
        price_uah=rates.to_uah(amount, currency),
        price_original=amount,
        currency_original=currency,
        area_total=to_float(_param(ad, "total_area")[0]) if ptype != "land" else None,
        area_kitchen=to_float(_param(ad, "kitchen_area")[0]),
        land_area=land,
        rooms=rooms,
        floor=to_int(_param(ad, "floor")[0]),
        floors_total=to_int(_param(ad, "total_floors")[0]),
        property_type=ptype,
        market=market,
        city=city if city in ("Київ", "Киев") else canonical_town(city),
        residential_complex=_param(ad, "zkh")[0],
        lat=to_float(mp.get("lat")),
        lon=to_float(mp.get("lon")),
        photos=list((ad.get("photos") or [])[:10]),
        seller_type="business" if business else "private",
        seller_id=str(user["id"]) if user.get("id") else None,
        published_at=published,
    )
    resolve_kyiv_location(listing, loc.get("districtName"))
    return listing
