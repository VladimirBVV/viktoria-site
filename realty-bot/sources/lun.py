"""LUN / Flatfy (flatfy.ua) — розділ «без посередників».

Flatfy — агрегатор від ЛУН. На сторінках «продаж-…-без-посередників-<місто>» він показує оголошення
власників з власної бази LUN, з Rieltor.ua (який блокує прямі запити) та з OLX.
OLX і DOM.RIA бот і так збирає напряму, тому звідси беремо лише LUN і Rieltor.ua.

Дані лежать у window.INITIAL_STATE (JS-об'єкт, майже JSON). Сортування на сторінці — «за релевантністю»,
нові оголошення трапляються на будь-якій сторінці, тож щоразу гортаємо всі сторінки (по 24 оголошення).
robots.txt Flatfy дозволяє лише параметр ?page=, тому інших параметрів не використовуємо.
"""
from __future__ import annotations

import json
import logging
import math
import re
from datetime import datetime
from typing import Awaitable, Callable
from urllib.parse import quote

import httpx

from core.listing import (
    Listing,
    canonical_district,
    canonical_metro,
    canonical_microdistrict,
    canonical_town,
    resolve_kyiv_location,
    to_float,
    to_int,
)
from core.rates import rates
from data.locations import POPULAR_TOWNS
from sources.base import Source, SourceBlocked

log = logging.getLogger(__name__)

BASE = "https://flatfy.ua/uk/"
PHOTO = "https://market-images.lunstatic.net/lun-ua/720/720/images/{}.jpg"
PER_PAGE = 24
# (тип об'єкта, слово в адресі сторінки)
SECTIONS = [("flat", "квартир"), ("house", "будинків")]
# Сайти, які бот і так збирає напряму, — пропускаємо, щоб не дублювати.
SKIP_SITES = {"olx.ua", "dom.ria.com", "dom.ria.ua"}
KYIV = "Київ"

_STATE_RE = re.compile(r"window\.INITIAL_STATE\s*=\s*")
_UNDEF_RE = re.compile(r"([\[,:]\s*)undefined(?=\s*[,\]}])")
_RIELTOR_ID = re.compile(r"rieltor\.ua/.*?/view/(\d+)")


def page_slug(section_word: str, place: str) -> str:
    return f"продаж-{section_word}-без-посередників-" + place.lower().replace(" ", "-").replace("'", "")


def extract_state(html: str) -> dict:
    m = _STATE_RE.search(html)
    if not m:
        raise ValueError("на сторінці Flatfy не знайдено INITIAL_STATE — можливо, змінилась структура")
    # Це JS, а не JSON: трапляється undefined.
    tail = _UNDEF_RE.sub(r"\1null", html[m.end():])
    return json.JSONDecoder().raw_decode(tail)[0]


def extract_realties(html: str) -> tuple[list[dict], int]:
    """(оголошення на сторінці, усього оголошень за пошуком)."""
    st = extract_state(html)
    rs = ((st.get("search") or {}).get("realties")) or {}
    return list(rs.get("list") or []), int(rs.get("totalCount") or 0)


def _geo(r: dict) -> dict[str, str]:
    out: dict[str, str] = {}
    for g in r.get("geo_entities") or []:
        t, name = g.get("type"), g.get("name")
        if t and name and t not in out:
            out[t] = name
    return out


def parse_realty(r: dict, ptype: str, default_city: str = KYIV) -> Listing | None:
    site = ((r.get("site") or {}).get("name") or "").lower()
    if site in SKIP_SITES:
        return None
    url = r.get("url_raw") or f"https://lun.ua/uk/realty/{r['id']}"
    # Id беремо LUN-івський: він стабільний для будь-якого сайту-джерела.
    eid = str(r["id"])

    geo = _geo(r)
    city = geo.get("city") or default_city
    city = KYIV if city in ("Київ", "Киев") else (canonical_town(city) or city)
    street = " ".join(filter(None, [geo.get("street"), geo.get("house") if geo.get("house") not in ("Будинок",) else None]))
    complex_ = geo.get("residential_complex")

    amount = to_float(r.get("price"))
    currency = r.get("currency") or "USD"
    published = None
    if r.get("insert_time"):
        try:
            published = datetime.fromisoformat(r["insert_time"])
        except ValueError:
            pass
    loc = r.get("location") or [None, None]
    photos = [PHOTO.format(i["image_id"]) for i in (r.get("images") or []) if i.get("image_id")][:10]
    business = bool(r.get("agency")) or r.get("is_owner") is False

    title_parts = [f"{r['room_count']}-кімн." if r.get("room_count") else "", "квартира" if ptype == "flat" else "будинок"]
    title = " ".join(filter(None, title_parts))
    if r.get("header"):
        title += ", " + r["header"]

    listing = Listing(
        source="lun",
        external_id=eid,
        url=url,
        title=title,
        description=r.get("text") or "",
        price_usd=rates.to_usd(amount, currency),
        price_uah=rates.to_uah(amount, currency),
        price_original=amount,
        currency_original=currency,
        area_total=to_float(r.get("area_total")),
        area_kitchen=to_float(r.get("area_kitchen")),
        rooms=to_int(r.get("room_count")),
        floor=to_int(r.get("floor")) if ptype == "flat" else None,
        floors_total=to_int(r.get("floor_count")),
        property_type=ptype,
        market=("new" if complex_ else None) if ptype == "flat" else None,
        city=city,
        metro=canonical_metro(geo.get("subway_station")) or geo.get("subway_station"),
        street=street or None,
        residential_complex=complex_,
        lat=to_float(loc[1]) if len(loc) > 1 else None,
        lon=to_float(loc[0]) if loc else None,
        photos=photos,
        seller_type="business" if business else "private",
        owner_hints=[] if business else ["LUN: позначено «власник»"],
        published_at=published,
    )
    if listing.is_kyiv:
        listing.microdistrict = canonical_microdistrict(geo.get("microdistrict"))
        listing.district = canonical_district(geo.get("district"))
        resolve_kyiv_location(listing, geo.get("district") or geo.get("microdistrict"))
    return listing


def source_site(url: str) -> str | None:
    """Звідки насправді оголошення: для підпису посилання в картці."""
    if _RIELTOR_ID.search(url or "") or "rieltor.ua" in (url or ""):
        return "Rieltor.ua"
    return None


class LunSource(Source):
    name = "lun"
    min_delay = 2.5

    def __init__(self, towns: list[str] | None = None, max_pages: int = 80, **kw):
        super().__init__(**kw)
        self.places = [KYIV] + list(POPULAR_TOWNS if towns is None else towns)
        self.max_pages = max_pages
        self._missing: set[str] = set()  # сторінки, яких на Flatfy немає (404) — більше не питаємо

    def url(self, slug: str, page: int) -> str:
        return BASE + quote(slug) + (f"?page={page}" if page > 1 else "")

    async def fetch_new(self, is_known: Callable[[str], Awaitable[bool]], deep: bool = False) -> list[Listing]:
        out: dict[str, Listing] = {}
        self.seen_count = 0
        ok_pages, last_error = 0, None
        for ptype, word in SECTIONS:
            for place in self.places:
                slug = page_slug(word, place)
                if slug in self._missing:
                    continue
                pages = 1
                page = 1
                while page <= pages:
                    try:
                        r = await self.get(self.url(slug, page))
                        items, total = extract_realties(r.text)
                    except SourceBlocked:
                        # Сайт показав захист Cloudflare — не продовжуємо: решта запитів теж буде заблокована,
                        # а наполегливість лише погіршить ситуацію.
                        raise
                    except httpx.HTTPStatusError as e:
                        if e.response is not None and e.response.status_code == 404:
                            if page == 1:
                                self._missing.add(slug)  # такої сторінки на Flatfy немає
                            break
                        log.warning("lun: %s стор.%d: %s", slug, page, e)
                        last_error = e
                        break
                    except Exception as e:  # noqa: BLE001
                        log.warning("lun: %s стор.%d: %s", slug, page, e)
                        last_error = e
                        break
                    ok_pages += 1
                    pages = min(self.max_pages, math.ceil(total / PER_PAGE)) if total else 1
                    self.seen_count += len(items)
                    for it in items:
                        try:
                            l = parse_realty(it, ptype, default_city=place)
                        except Exception as e:  # noqa: BLE001
                            log.debug("lun: не вдалося розібрати %s: %s", it.get("id"), e)
                            continue
                        if l:
                            out.setdefault(l.external_id, l)
                    if not items:
                        break
                    page += 1
        if not ok_pages and last_error is not None:
            raise RuntimeError(f"жодна сторінка Flatfy не завантажилась: {last_error}")
        log.info("lun: переглянуто %d сторінок, оголошень LUN/Rieltor: %d", ok_pages, len(out))
        return list(out.values())
