"""Фільтри підписки та перевірка оголошення на відповідність."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field, fields

from core.listing import (
    SOURCES,
    Listing,
    canonical_metro,
    canonical_town,
    detect_microdistricts_in_text,
    norm,
)
from data.locations import MICRODISTRICTS


# Усі джерела, які існували до додавання LUN.
LEGACY_ALL_SOURCES = {"domria", "olx", "rieltor"}


@dataclass
class Filters:
    # Локація: якщо всі списки порожні і прапорці вимкнені — будь-яка локація.
    kyiv_all: bool = False
    oblast_all: bool = False
    kyiv_districts: list[str] = field(default_factory=list)
    microdistricts: list[str] = field(default_factory=list)
    metro: list[str] = field(default_factory=list)
    complexes: list[str] = field(default_factory=list)  # ЖК (вільний текст)
    towns: list[str] = field(default_factory=list)
    oblast_raions: list[str] = field(default_factory=list)
    streets: list[str] = field(default_factory=list)

    property_types: list[str] = field(default_factory=lambda: ["flat"])
    market: str = "any"  # any / new / secondary
    rooms: list[int] = field(default_factory=list)  # 4 = 4+
    price_min: float | None = None  # USD
    price_max: float | None = None
    ppm2_min: float | None = None  # USD за м²
    ppm2_max: float | None = None
    area_min: float | None = None
    area_max: float | None = None
    land_min: float | None = None  # сотки
    land_max: float | None = None
    floor_min: int | None = None
    floor_max: int | None = None
    not_first_floor: bool = False
    not_last_floor: bool = False
    keywords: list[str] = field(default_factory=list)
    stopwords: list[str] = field(default_factory=list)
    sources: list[str] = field(default_factory=lambda: list(SOURCES))
    photos_only: bool = False
    include_yellow: bool = True
    hide_reposts: bool = False  # не показувати повторні публікації

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict | None) -> "Filters":
        d = dict(d or {})
        names = {f.name for f in fields(cls)}
        # Фільтри, збережені до появи нових сайтів: якщо людина не вимикала жодного джерела,
        # вмикаємо і нові (інакше, наприклад, LUN тихо не потрапляв би в старі фільтри).
        if "sources" in d and LEGACY_ALL_SOURCES <= set(d["sources"] or []):
            d["sources"] = list(dict.fromkeys(list(d["sources"]) + list(SOURCES)))
        return cls(**{k: v for k, v in d.items() if k in names})

    @property
    def has_location(self) -> bool:
        return any([
            self.kyiv_all, self.oblast_all, self.kyiv_districts, self.microdistricts,
            self.metro, self.complexes, self.towns, self.oblast_raions, self.streets,
        ])


def _in_range(v: float | None, lo: float | None, hi: float | None) -> bool:
    """Невідоме значення не відсіює оголошення, якщо його неможливо перевірити."""
    if v is None:
        return True
    if lo is not None and v < lo:
        return False
    if hi is not None and v > hi:
        return False
    return True


def match_location(l: Listing, f: Filters) -> bool:
    if not f.has_location:
        return True
    text = l.text
    if f.kyiv_all and l.is_kyiv:
        return True
    if f.oblast_all and not l.is_kyiv:
        return True
    if l.is_kyiv:
        if l.district and l.district in f.kyiv_districts:
            return True
        if f.microdistricts:
            micros = {l.microdistrict} if l.microdistrict else set()
            micros |= detect_microdistricts_in_text(l.title + " " + (l.street or ""))
            if micros & set(f.microdistricts):
                return True
            # мікрорайон не визначено, але район збігається з районом обраного мікрорайону
            # — не підходить: точніше пропустити, ніж надіслати зайве.
        if f.metro and l.metro and canonical_metro(l.metro) in f.metro:
            return True
    else:
        town = canonical_town(l.city)
        if town and town in f.towns:
            return True
        if l.town_raion and l.town_raion in f.oblast_raions:
            return True
    if f.complexes:
        zhk = norm(l.residential_complex or "")
        for c in f.complexes:
            c = norm(c).replace("жк ", "").strip()
            if c and (c in zhk or f"жк {c}" in text or f"жк{c}" in text):
                return True
    if f.streets:
        street = norm(l.street or "")
        for s in f.streets:
            s = norm(s)
            if s and (s in street or s in text):
                return True
    return False


def match(l: Listing, f: Filters, owner_level: str = "green") -> tuple[bool, str]:
    """Повертає (підходить, причина відмови)."""
    if l.source not in f.sources:
        return False, "джерело"
    if owner_level == "red" or (owner_level == "yellow" and not f.include_yellow):
        return False, "агент"
    if f.property_types and l.property_type not in f.property_types:
        return False, "тип"
    if not match_location(l, f):
        return False, "локація"
    if f.market != "any" and l.market and l.market != f.market:
        return False, "ринок"
    if f.rooms and l.rooms is not None and l.property_type in ("flat", "house", "room"):
        r = min(l.rooms, 4)
        if r not in f.rooms:
            return False, "кімнати"
    if not _in_range(l.price_usd, f.price_min, f.price_max):
        return False, "ціна"
    if not _in_range(l.price_per_m2, f.ppm2_min, f.ppm2_max):
        return False, "ціна за м²"
    if not _in_range(l.area_total, f.area_min, f.area_max):
        return False, "площа"
    if not _in_range(l.land_area, f.land_min, f.land_max):
        return False, "ділянка"
    if l.property_type == "flat":
        if not _in_range(l.floor, f.floor_min, f.floor_max):
            return False, "поверх"
        if f.not_first_floor and l.floor == 1:
            return False, "перший поверх"
        if f.not_last_floor and l.floor and l.floors_total and l.floor >= l.floors_total:
            return False, "останній поверх"
    text = l.text
    if f.keywords and not any(norm(k) in text for k in f.keywords):
        return False, "ключові слова"
    if f.stopwords and any(norm(k) in text for k in f.stopwords):
        return False, "стоп-слова"
    if f.photos_only and not l.photos:
        return False, "без фото"
    return True, ""


def describe(f: Filters) -> str:
    """Короткий людський опис фільтрів (для меню)."""
    from core.listing import PROPERTY_TYPES, SOURCES

    loc: list[str] = []
    if f.kyiv_all:
        loc.append("весь Київ")
    if f.oblast_all:
        loc.append("вся область")
    if f.kyiv_districts:
        loc.append("р-ни: " + ", ".join(d.replace("ський", ".").replace("цький", "ц.") for d in f.kyiv_districts))
    if f.microdistricts:
        loc.append("мкр: " + ", ".join(f.microdistricts))
    if f.metro:
        loc.append("метро: " + ", ".join(f.metro))
    if f.complexes:
        loc.append("ЖК: " + ", ".join(f.complexes))
    if f.towns:
        loc.append(", ".join(f.towns))
    if f.oblast_raions:
        loc.append("р-ни обл.: " + ", ".join(f.oblast_raions))
    if f.streets:
        loc.append("вул.: " + ", ".join(f.streets))

    def rng(lo, hi, unit=""):
        if lo is None and hi is None:
            return "будь-яка"
        if lo is None:
            return f"до {fmt_num(hi)}{unit}"
        if hi is None:
            return f"від {fmt_num(lo)}{unit}"
        return f"{fmt_num(lo)}–{fmt_num(hi)}{unit}"

    market = {"any": "будь-який", "new": "новобудова", "secondary": "вторинка"}[f.market]
    rooms = ", ".join("4+" if r == 4 else str(r) for r in sorted(f.rooms)) or "будь-яка"
    floor = rng(f.floor_min, f.floor_max)
    extra = []
    if f.not_first_floor:
        extra.append("не перший")
    if f.not_last_floor:
        extra.append("не останній")
    if extra:
        floor += " (" + ", ".join(extra) + ")"
    lines = [
        "🏠 Тип: " + (", ".join(PROPERTY_TYPES[t] for t in f.property_types) or "будь-який"),
        "📍 Локація: " + ("; ".join(loc) or "будь-яка (Київ + область)"),
        "🚪 Кімнат: " + rooms,
        "🏗 Ринок: " + market,
        "💵 Ціна: " + rng(f.price_min, f.price_max, " $"),
        "💲 Ціна за м²: " + rng(f.ppm2_min, f.ppm2_max, " $"),
        "📐 Площа: " + rng(f.area_min, f.area_max, " м²"),
        "🏢 Поверх: " + floor,
        "🌳 Ділянка: " + rng(f.land_min, f.land_max, " сот."),
        "🔑 Ключові слова: " + (", ".join(f.keywords) or "—"),
        "⛔ Стоп-слова: " + (", ".join(f.stopwords) or "—"),
        "🌐 Джерела: " + ", ".join(SOURCES[s] for s in f.sources),
        "📷 Лише з фото: " + ("так" if f.photos_only else "ні"),
        "🟡 Сумнівні оголошення: " + ("показувати" if f.include_yellow else "ні"),
        "🔁 Повторні публікації: " + ("приховувати" if f.hide_reposts else "показувати з позначкою"),
    ]
    return "\n".join(lines)


def fmt_num(v: float | None) -> str:
    if v is None:
        return "—"
    if float(v).is_integer():
        return f"{int(v):,}".replace(",", " ")
    return f"{v:,.1f}".replace(",", " ")


def microdistrict_district(name: str) -> str | None:
    return MICRODISTRICTS.get(name, (None,))[0]
