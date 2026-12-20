"""Нормалізована модель оголошення та розпізнавання локації."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime

from data.locations import (
    DISTRICT_STEMS,
    KYIV_NAMES,
    METRO_STATIONS,
    MICRODISTRICTS,
    TOWN_ALIASES,
    TOWN_TO_RAION,
)

PROPERTY_TYPES: dict[str, str] = {
    "flat": "Квартира",
    "house": "Будинок",
    "land": "Ділянка",
    "commercial": "Комерційна",
    "room": "Кімната",
    "garage": "Гараж / паркомісце",
}

SOURCES: dict[str, str] = {"domria": "DOM.RIA", "olx": "OLX", "lun": "LUN", "rieltor": "Rieltor.ua"}


def source_label(source: str, url: str | None = None) -> str:
    """Підпис джерела в картці. LUN показує й оголошення з Rieltor.ua — підписуємо їх за сайтом-оригіналом."""
    if source == "lun" and url and "rieltor.ua" in url:
        return "Rieltor.ua (через LUN)"
    return SOURCES.get(source, source)


@dataclass
class Listing:
    source: str
    external_id: str
    url: str
    title: str = ""
    description: str = ""
    price_usd: float | None = None
    price_uah: float | None = None
    price_original: float | None = None
    currency_original: str | None = None
    area_total: float | None = None
    area_kitchen: float | None = None
    land_area: float | None = None  # сотки
    rooms: int | None = None
    floor: int | None = None
    floors_total: int | None = None
    property_type: str = "flat"
    market: str | None = None  # new / secondary
    city: str | None = None
    district: str | None = None  # адміністративний район Києва
    microdistrict: str | None = None
    metro: str | None = None
    street: str | None = None
    residential_complex: str | None = None
    lat: float | None = None
    lon: float | None = None
    photos: list[str] = field(default_factory=list)
    seller_type: str = "unknown"  # private / business / unknown
    seller_id: str | None = None  # сирий ID продавця на сайті (у БД зберігається лише хеш)
    owner_hints: list[str] = field(default_factory=list)  # позитивні сигнали від сайту
    published_at: datetime | None = None

    @property
    def is_kyiv(self) -> bool:
        return norm(self.city or "") in KYIV_NAMES

    @property
    def price_per_m2(self) -> float | None:
        if self.price_usd and self.area_total:
            return self.price_usd / self.area_total
        return None

    @property
    def text(self) -> str:
        return norm(" ".join(filter(None, [self.title, self.description, self.street or ""])))

    @property
    def town_raion(self) -> str | None:
        return TOWN_TO_RAION.get(canonical_town(self.city or "") or "")


_APOS = re.compile(r"[’ʼ`ʹ′‘]")
_WS = re.compile(r"\s+")


def norm(s: str) -> str:
    s = _APOS.sub("'", s or "").lower().replace("ё", "е")
    s = re.sub(r"[«»\"“”„]", "", s)
    return _WS.sub(" ", s).strip()


def canonical_district(raw: str | None) -> str | None:
    """'Оболонь' / 'Оболонский р-н' / 'Оболонський' -> 'Оболонський'."""
    if not raw:
        return None
    n = norm(raw)
    for stem, name in DISTRICT_STEMS.items():
        if n.startswith(stem):
            return name
    return None


def canonical_microdistrict(raw: str | None) -> str | None:
    if not raw:
        return None
    n = norm(raw) + " "
    for name, (_, syns) in MICRODISTRICTS.items():
        if norm(name) + " " == n or any(n.startswith(s) for s in syns):
            return name
    return None


def detect_microdistricts_in_text(text: str) -> set[str]:
    t = " " + norm(text) + " "
    return {name for name, (_, syns) in MICRODISTRICTS.items() if any(s in t for s in syns)}


def canonical_town(raw: str | None) -> str | None:
    if not raw:
        return None
    n = norm(raw)
    if n in TOWN_ALIASES:
        return TOWN_ALIASES[n]
    for town in TOWN_TO_RAION:
        if norm(town) == n:
            return town
    return raw.strip()


def _metro_key(s: str) -> str:
    s = norm(s)
    s = re.sub(r"\(.*?\)", "", s)
    s = s.replace("«", "").replace("»", "")
    return re.sub(r"[^a-zа-яіїєґ']", "", s)


_METRO_INDEX = {_metro_key(s): s for s in METRO_STATIONS}


def canonical_metro(raw: str | None) -> str | None:
    if not raw:
        return None
    k = _metro_key(raw)
    if k in _METRO_INDEX:
        return _METRO_INDEX[k]
    for key, name in _METRO_INDEX.items():
        if k.startswith(key) or key.startswith(k) and len(k) > 4:
            return name
    return None


def resolve_kyiv_location(listing: Listing, raw_district: str | None) -> None:
    """Заповнює district / microdistrict з сирої назви району або тексту."""
    if not listing.is_kyiv:
        return
    district = canonical_district(raw_district)
    micro = canonical_microdistrict(raw_district)
    if micro and not district:
        district = MICRODISTRICTS[micro][0]
    if not micro:
        found = detect_microdistricts_in_text(listing.title + " " + (listing.street or ""))
        if len(found) == 1:
            micro = found.pop()
    if not district and micro:
        district = MICRODISTRICTS[micro][0]
    listing.district = listing.district or district
    listing.microdistrict = listing.microdistrict or micro


def to_float(v) -> float | None:
    if v is None or v == "":
        return None
    if isinstance(v, (int, float)):
        return float(v)
    m = re.search(r"\d+(?:[.,]\d+)?", str(v).replace(" ", "").replace(" ", ""))
    return float(m.group(0).replace(",", ".")) if m else None


def to_int(v) -> int | None:
    f = to_float(v)
    return int(f) if f is not None else None
