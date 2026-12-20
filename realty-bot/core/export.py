"""Вивантаження результатів пошуку у CSV, який відкривається в Excel / Google Таблицях."""
from __future__ import annotations

import csv
import io
from zoneinfo import ZoneInfo

from core.listing import PROPERTY_TYPES, SOURCES, source_label
from core.owner import EMOJI
from db.repo import listing_from_row
from db.search import effective_date, unit_price

COLUMNS = [
    "Дата публікації", "Сайт", "Тип", "Кімнат", "Площа, м²", "Ділянка, сот.", "Ціна, $",
    "Ціна за м² (сотку), $", "Місто", "Район", "Мікрорайон", "Вулиця", "Метро", "ЖК",
    "Поверх", "Поверховість", "Ринок", "Власник?", "Вперше на ринку", "Перша ціна, $", "Примітка", "Посилання",
]


def to_csv(rows, notes: dict[int, str] | None = None, tz: str = "Europe/Kyiv") -> bytes:
    notes = notes or {}
    zone = ZoneInfo(tz)
    buf = io.StringIO()
    # «;» — роздільник, який Excel з українськими налаштуваннями відкриває одразу по колонках.
    w = csv.writer(buf, delimiter=";")
    w.writerow(COLUMNS)
    for r in rows:
        l = listing_from_row(r)
        dt = effective_date(r).replace(tzinfo=ZoneInfo("UTC")).astimezone(zone)
        up = unit_price(r)
        w.writerow([
            dt.strftime("%d.%m.%Y %H:%M"),
            source_label(l.source, l.url),
            PROPERTY_TYPES.get(l.property_type, l.property_type),
            l.rooms or "",
            _num(l.area_total),
            _num(l.land_area),
            _num(round(l.price_usd)) if l.price_usd else "",
            _num(round(up)) if up else "",
            l.city or "",
            l.district or "",
            l.microdistrict or "",
            l.street or "",
            l.metro or "",
            l.residential_complex or "",
            l.floor or "",
            l.floors_total or "",
            {"new": "новобудова", "secondary": "вторинка"}.get(l.market or "", ""),
            EMOJI.get(r.owner_level, "")[2:],
            _first_seen(r, zone),
            _num(round(r.first_price_usd)) if r.repost_of_id and r.first_price_usd else "",
            " | ".join(n.lstrip("🔥📉🔁 ") for n in notes.get(r.id, "").split("\n") if n),
            l.url,
        ])
    # BOM, щоб Excel правильно показав кирилицю
    return buf.getvalue().encode("utf-8-sig")


def _first_seen(r, zone) -> str:
    if not r.repost_of_id or not r.first_published_at:
        return ""
    return r.first_published_at.replace(tzinfo=ZoneInfo("UTC")).astimezone(zone).strftime("%d.%m.%Y")


def _num(v) -> str:
    if v is None or v == "":
        return ""
    return str(v).replace(".", ",")  # десятковий роздільник для українського Excel
