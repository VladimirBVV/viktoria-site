"""Текст сповіщень (HTML-розмітка Telegram)."""
from __future__ import annotations

from datetime import datetime, timezone
from html import escape as _escape


def escape(s: str) -> str:
    return _escape(s, quote=False)

from core.filters import fmt_num
from core.listing import PROPERTY_TYPES, SOURCES, Listing, source_label
from core.owner import EMOJI
from core.rates import rates


def money(usd: float | None, currency: str = "usd") -> str:
    if usd is None:
        return "ціна не вказана"
    uah = rates.to_uah(usd, "USD")
    u = f"{fmt_num(round(usd))} $"
    h = f"{fmt_num(round(uah, -2))} грн"
    return {"usd": u, "uah": h}.get(currency, f"{u} ({h})")


def ago(dt: datetime | None) -> str:
    if not dt:
        return ""
    now = datetime.now(dt.tzinfo or timezone.utc) if dt.tzinfo else datetime.now()
    mins = int((now - dt).total_seconds() // 60)
    if mins < 1:
        return "щойно"
    if mins < 60:
        return f"{mins} хв тому"
    if mins < 24 * 60:
        return f"{mins // 60} год тому"
    return dt.strftime("%d.%m.%Y")


def headline(l: Listing, currency: str = "usd") -> str:
    kind = PROPERTY_TYPES.get(l.property_type, "Об'єкт").lower()
    parts = []
    if l.rooms and l.property_type in ("flat", "house"):
        parts.append(f"{l.rooms}-кімн. {kind}")
    else:
        parts.append(kind.capitalize())
    if l.area_total:
        parts[-1] += f", {fmt_num(l.area_total)} м²"
    if l.land_area:
        parts[-1] += f", ділянка {fmt_num(l.land_area)} сот."
    price = money(l.price_usd, currency)
    if l.price_per_m2 and l.property_type != "land":
        price += f" · {fmt_num(round(l.price_per_m2))} $/м²"
    return f"{parts[0][0].upper() + parts[0][1:]} — {price}"


def location_line(l: Listing) -> str:
    bits = []
    if l.is_kyiv:
        bits.append("Київ")
        if l.district:
            bits.append(f"{l.district} р-н")
        if l.microdistrict:
            bits.append(l.microdistrict)
    elif l.city:
        bits.append(l.city)
        if l.town_raion:
            bits.append(f"{l.town_raion} р-н обл.")
    if l.street:
        bits.append(l.street)
    line = ", ".join(bits) or "локація не вказана"
    if l.metro:
        line += f" · м. {l.metro}"
    return line


def details_line(l: Listing) -> str:
    bits = []
    if l.residential_complex:
        zhk = l.residential_complex
        bits.append(zhk if zhk.lower().startswith("жк") else f"ЖК «{zhk}»")
    if l.floor:
        bits.append(f"поверх {l.floor}/{l.floors_total}" if l.floors_total else f"поверх {l.floor}")
    if l.market:
        bits.append({"new": "новобудова", "secondary": "вторинка"}[l.market])
    if l.area_kitchen:
        bits.append(f"кухня {fmt_num(l.area_kitchen)} м²")
    return " · ".join(bits)


def card(
    l: Listing,
    owner_level: str,
    sub_name: str | None = None,
    other_urls: list[tuple[str, str]] | None = None,
    currency: str = "usd",
    max_len: int = 1024,
    price_drop_from: float | None = None,
    note: str | None = None,
) -> str:
    lines = []
    if price_drop_from:
        lines.append(f"📉 <b>Ціна знижена:</b> {money(price_drop_from, currency)} → {money(l.price_usd, currency)}")
    lines.append(f"🏠 <b>{escape(headline(l, currency))}</b>")
    lines.append(f"📍 {escape(location_line(l))}")
    if d := details_line(l):
        lines.append(f"🏢 {escape(d)}")
    status = EMOJI.get(owner_level, "")
    if l.published_at:
        status += f" · 📅 {ago(l.published_at)}"
    lines.append(status)
    if note:
        lines.append(escape(note))
    links = [(source_label(l.source, l.url), l.url)] + (other_urls or [])
    link_line = "🔗 " + " | ".join(f'<a href="{_escape(u)}">{escape(n)}</a>' for n, u in links)
    footer = [link_line]
    if sub_name:
        footer.append(f"🔎 Фільтр: «{escape(sub_name)}»")
    desc = " ".join((l.description or "").split())
    if desc and not price_drop_from:
        used = len("\n".join(lines + footer)) + 10
        room = max(0, min(220, max_len - used))
        if room > 40:
            short = desc[:room].rsplit(" ", 1)[0] + ("…" if len(desc) > room else "")
            lines.append(f"📝 {escape(short)}")
    return "\n".join(lines + footer)


def short_line(l: Listing, currency: str = "usd") -> str:
    """Один рядок для дайджесту / списку обраного."""
    return f'• <a href="{_escape(l.url)}">{escape(headline(l, currency))}</a> — {escape(location_line(l))}'
