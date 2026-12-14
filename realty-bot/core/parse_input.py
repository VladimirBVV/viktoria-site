"""Розбір того, що користувач вводить текстом."""
from __future__ import annotations

import re

_NUM = r"(\d[\d\s ]*(?:[.,]\d+)?)\s*(к|k|тис\.?|тисяч|млн|m)?"


def _to_num(num: str, mult: str | None) -> float:
    v = float(num.replace(" ", "").replace(" ", "").replace(",", "."))
    m = (mult or "").lower().rstrip(".")
    if m in ("к", "k", "тис", "тисяч"):
        v *= 1000
    elif m in ("млн", "m"):
        v *= 1_000_000
    return v


def parse_range(text: str) -> tuple[float | None, float | None]:
    """'50000-80000', '50к–80к', 'від 50 000', 'до 80к', '80000' (= до 80000).
    Повертає (min, max). Кидає ValueError, якщо чисел немає."""
    t = text.strip().lower().replace("—", "-").replace("–", "-")
    nums = [(_to_num(n, m)) for n, m in re.findall(_NUM, t)]
    if not nums:
        raise ValueError("не знайдено чисел")
    if len(nums) >= 2:
        lo, hi = nums[0], nums[1]
        return (min(lo, hi), max(lo, hi))
    v = nums[0]
    if re.search(r"\b(від|от|from)\b|^>|\+$", t):
        return v, None
    return None, v


def parse_list(text: str) -> list[str]:
    items = re.split(r"[,;\n]+", text)
    return [i.strip() for i in items if i.strip()]


def parse_times(text: str) -> list[str]:
    out = []
    for h, m in re.findall(r"(\d{1,2})(?::|\.)?(\d{2})?", text):
        hh, mm = int(h), int(m or 0)
        if 0 <= hh < 24 and 0 <= mm < 60:
            out.append(f"{hh:02d}:{mm:02d}")
    if not out:
        raise ValueError("не знайдено часу")
    return sorted(set(out))


def parse_quiet(text: str) -> tuple[str, str] | None:
    t = text.strip().lower()
    if t in ("ні", "нет", "off", "вимкнути", "-", "0"):
        return None
    times = []
    for h, m in re.findall(r"(\d{1,2})(?::|\.)?(\d{2})?", t):
        times.append(f"{int(h):02d}:{int(m or 0):02d}")
    if len(times) != 2:
        raise ValueError("потрібно два значення часу")
    return times[0], times[1]
