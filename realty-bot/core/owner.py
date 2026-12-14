"""Евристика «власник чи ріелтор».

Результат: 'green' (власник), 'yellow' (сумнівно), 'red' (ймовірно агент).
"""
from __future__ import annotations

import re

from core.listing import Listing, norm

_AGENT_WORD = r"(?:комісі\w*|комисси\w*|посередник\w*|посредник\w*|ріелтор\w*|рієлтор\w*|риелтор\w*|агент\w*|агенц\w*)"

# Фрази з запереченням прибираємо до пошуку стоп-слів:
# «без комісії», «без комісій, рієлторів», «рієлторів прошу не турбувати», «комісія 0%»...
_NEGATED = [
    re.compile(r"(?:без|не|ні|нема|немає|без жодних|жодних)\s+" + _AGENT_WORD
               + r"(?:\s*(?:,|і|й|та|чи|або|/)\s*" + _AGENT_WORD + r")*"),
    re.compile(_AGENT_WORD + r"(?:\s*(?:,|і|й|та|/)\s*" + _AGENT_WORD + r")*"
               r"\s+(?:прошу\s+|просимо\s+|просьба\s+|будь ласка,?\s+)?не\s+\w+"),
    re.compile(r"комісі\w*\s*[:\-–—]?\s*0\s*%"),
    re.compile(r"(?:без|не)\s+(?:послуг|участі)\s+" + _AGENT_WORD),
]

AGENT_PATTERNS = [
    r"агентств\w*",
    r"агенці\w*",
    r"агенция",
    r"комісі\w*\s*[:\-–—]?\s*\d",  # «комісія 3%» (0% відсіюється вище)
    r"комісі\w*\s+(?:агенц|агентств|для\s+покупця|сплачує)",
    r"комиссия\s*\d",
    r"послуги\s+(?:агент|ріелтор|рієлтор|риелтор)\w*",
    r"(?:мій|наш|ваш)\s+(?:ріелтор|рієлтор|риелтор|агент)\w*",
    r"показ\s+у\s+будь[- ]який\s+час",
    r"від\s+забудовника",
    r"от\s+застройщика",
    r"ексклюзивн\w*\s+продаж",
    r"номер\s+об'?єкта",
    r"id\s*об'?єкта",
]
_AGENT_RE = [re.compile(p) for p in AGENT_PATTERNS]
# Абревіатура «АН "Назва"» — перевіряється з урахуванням регістру.
_AN_RE = re.compile(r"(?<![А-ЯІЇЄҐа-яіїєґ])АН\s+[«\"“]?[A-ZА-ЯІЇЄҐ]")

OWNER_PATTERNS = [
    r"від\s+власника",
    r"от\s+хозяина",
    r"от\s+собственника",
    r"власник",
    r"господар\b",
    r"без\s+посередник\w*",
    r"без\s+комісі\w*",
    r"без\s+ріелтор\w*",
    r"без\s+рієлтор\w*",
]
_OWNER_RE = [re.compile(p) for p in OWNER_PATTERNS]

LEVELS = ("green", "yellow", "red")
EMOJI = {"green": "🟢 Власник", "yellow": "🟡 Сумнівно", "red": "🔴 Ймовірно агент"}


def agent_text_hits(text: str) -> list[str]:
    t = norm(text)
    for rx in _NEGATED:
        t = rx.sub(" ", t)
    hits = [m.group(0) for rx in _AGENT_RE if (m := rx.search(t))]
    if m := _AN_RE.search(text or ""):
        hits.append(m.group(0))
    return hits


def owner_text_hits(text: str) -> list[str]:
    t = norm(text)
    return [m.group(0) for rx in _OWNER_RE if (m := rx.search(t))]


def score(listing: Listing, seller_active_ads: int = 0, threshold: int = 3) -> tuple[str, list[str]]:
    """Повертає (рівень, причини)."""
    reasons: list[str] = []
    if listing.seller_type == "business":
        return "red", ["продавець зареєстрований як бізнес/агенція"]

    points = 0
    hits = agent_text_hits(listing.title + " " + listing.description)
    if hits:
        points += 1 if len(hits) == 1 else 2
        reasons.append("у тексті: " + ", ".join(hits[:3]))
    if seller_active_ads >= threshold * 2:
        points += 2
        reasons.append(f"у продавця {seller_active_ads} оголошень")
    elif seller_active_ads >= threshold:
        points += 1
        reasons.append(f"у продавця {seller_active_ads} оголошень")

    positive = owner_text_hits(listing.title + " " + listing.description) + listing.owner_hints
    if positive and points:
        points -= 1
        reasons.append("є ознаки власника: " + ", ".join(positive[:2]))

    level = "green" if points <= 0 else "yellow" if points == 1 else "red"
    return level, reasons
