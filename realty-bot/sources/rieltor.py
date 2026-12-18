"""Rieltor.ua: сторінки пошуку з фільтром «від власника» (?f-owners=1).

⚠️ Сайт захищений Cloudflare. З деяких серверів (дата-центрів) він повертає
сторінку перевірки замість оголошень — тоді адаптер піднімає SourceBlocked,
а бот показує це в /status. Обхід захисту бот не робить.

Розбір сторінки — евристичний (картки знаходяться за посиланнями виду
/flats-sale/view/<id>/), тому після першого запуску на вашому сервері
перевірте /status і, за потреби, підправте селектори у parse_search_page().
"""
from __future__ import annotations

import logging
import re
from typing import Awaitable, Callable

from selectolax.lexbor import LexborHTMLParser as HTMLParser, LexborNode as Node

from core.listing import Listing, canonical_town, resolve_kyiv_location, to_float, to_int
from core.rates import rates
from sources.base import Source

log = logging.getLogger(__name__)

BASE = "https://rieltor.ua"
# (property_type, сегмент URL, міста). Київ — без префікса міста.
CITY_SLUGS = {
    "": "Київ",
    # слаги перевірені за sitemap/cities.xml сайту
    "irpen": "Ірпінь",
    "brovary": "Бровари",
    "borispol": "Бориспіль",
    "sofievskaja-borschagovka": "Софіївська Борщагівка",
    "petropavlovskaja-borschagovka": "Петропавлівська Борщагівка",
    "bojarka": "Боярка",
    "vyshgorod": "Вишгород",
    "gostomel": "Гостомель",
    "vorzel": "Ворзель",
    "krjukovschina": "Крюківщина",
    "obuhov": "Обухів",
    "ukrainka": "Українка",
    "vasilkov": "Васильків",
    "fastov": "Фастів",
    "belaja-tserkov": "Біла Церква",
}
CATEGORIES: list[tuple[str, str]] = [
    ("flat", "flats-sale"),
    ("house", "houses-sale"),
    ("land", "areas-sale"),
    ("commercial", "commercials-sale"),
]

_VIEW_RE = re.compile(r"(?:/([a-z-]+))?/(flats|houses|areas|commercials)-sale/view/(\d+)/?")
_PRICE_RE = re.compile(r"(?<!\d)(\d{1,3}(?:[ \u00a0]\d{3})+|\d{4,})\s*(\$|usd|грн|uah|€|eur)", re.I)
_AREA_RE = re.compile(r"(\d+(?:[.,]\d+)?)\s*(?:/\s*\d+(?:[.,]\d+)?\s*)*м²")
_ROOMS_RE = re.compile(r"(\d+)\s*(?:-?\s*кімн|-?\s*комн|к\.)", re.I)
_FLOOR_RE = re.compile(r"(\d+)\s*(?:/|з|из)\s*(\d+)\s*(?:поверх|этаж|пов)", re.I)
_LAND_RE = re.compile(r"(\d+(?:[.,]\d+)?)\s*сот", re.I)
_TYPE_BY_SEG = {"flats": "flat", "houses": "house", "areas": "land", "commercials": "commercial"}


class RieltorSource(Source):
    name = "rieltor"
    min_delay = 4.0

    def search_url(self, city_slug: str, segment: str) -> str:
        prefix = f"/{city_slug}" if city_slug else ""
        return f"{BASE}{prefix}/{segment}/?f-owners=1"

    async def fetch_new(self, is_known: Callable[[str], Awaitable[bool]], deep: bool = False) -> list[Listing]:
        out: dict[str, Listing] = {}
        for ptype, segment in CATEGORIES:
            for slug, city in CITY_SLUGS.items():
                if ptype in ("commercial", "land") and slug not in ("",):
                    # для комерції та ділянок достатньо загального пошуку по Києву
                    continue
                r = await self.get(self.search_url(slug, segment))
                for l in parse_search_page(r.text, default_city=city):
                    out.setdefault(l.external_id, l)
        self.seen_count = len(out)
        return list(out.values())


def _card_for(a: Node) -> Node:
    """Піднімаємось від посилання до найменшого предка, що схожий на картку оголошення."""
    node = a
    for _ in range(8):
        parent = node.parent
        if parent is None:
            break
        node = parent
        text = node.text(separator=" ", strip=True)
        if _PRICE_RE.search(text) and len(text) > 40:
            return node
    return a


def parse_search_page(html: str, default_city: str = "Київ") -> list[Listing]:
    tree = HTMLParser(html)
    out: dict[str, Listing] = {}
    for a in tree.css("a[href]"):
        href = a.attributes.get("href") or ""
        m = _VIEW_RE.search(href)
        if not m or m.group(3) in out:
            continue
        city_slug, seg, rid = m.group(1), m.group(2), m.group(3)
        if city_slug in ("ru", None):
            city_slug = ""
        card = _card_for(a)
        text = card.text(separator=" ", strip=True)
        title = (a.text(strip=True) or "").strip() or text[:80]
        ptype = _TYPE_BY_SEG[seg]

        price_usd = None
        if pm := _PRICE_RE.search(text):
            amount = to_float(pm.group(1))
            cur = {"$": "USD", "usd": "USD", "грн": "UAH", "uah": "UAH", "€": "EUR", "eur": "EUR"}[pm.group(2).lower()]
            price_usd = rates.to_usd(amount, cur)
        area = to_float(am.group(1)) if (am := _AREA_RE.search(text)) else None
        rooms = to_int(rm.group(1)) if (rm := _ROOMS_RE.search(text)) else None
        floor = floors = None
        if fm := _FLOOR_RE.search(text):
            floor, floors = to_int(fm.group(1)), to_int(fm.group(2))
        land = to_float(lm.group(1)) if (lm := _LAND_RE.search(text)) else None
        img = card.css_first("img")
        photo = (img.attributes.get("data-src") or img.attributes.get("src")) if img else None

        city = CITY_SLUGS.get(city_slug or "", None) or (canonical_town(city_slug) if city_slug else default_city)
        l = Listing(
            source="rieltor",
            external_id=rid,
            url=BASE + href if href.startswith("/") else href,
            title=title,
            description=text[:600],
            price_usd=price_usd,
            price_uah=rates.to_uah(price_usd, "USD"),
            area_total=area if ptype != "land" else None,
            land_area=land,
            rooms=rooms,
            floor=floor,
            floors_total=floors,
            property_type=ptype,
            city=city,
            photos=[photo] if photo and photo.startswith("http") else [],
            seller_type="private",  # пошук з фільтром f-owners=1
            owner_hints=["фільтр «від власника» на сайті"],
        )
        resolve_kyiv_location(l, None)
        out[rid] = l
    return list(out.values())
