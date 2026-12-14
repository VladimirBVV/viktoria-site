from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from bot.sender import digest_due, in_quiet_hours
from core.filters import Filters, match
from core.listing import Listing, canonical_metro, resolve_kyiv_location
from core.owner import agent_text_hits, score
from core.parse_input import parse_list, parse_quiet, parse_range, parse_times
from db.models import User


def flat(**kw) -> Listing:
    base = dict(source="olx", external_id="1", url="u", title="Квартира", city="Київ", district="Оболонський",
                rooms=2, area_total=50, price_usd=70000, floor=3, floors_total=9, property_type="flat",
                photos=["p"])
    base.update(kw)
    return Listing(**base)


def test_location_matching():
    assert match(flat(), Filters(kyiv_districts=["Оболонський"]))[0]
    assert not match(flat(), Filters(kyiv_districts=["Печерський"]))[0]
    assert match(flat(), Filters(kyiv_all=True))[0]
    assert not match(flat(), Filters(oblast_all=True))[0]
    town = flat(city="Ірпінь", district=None)
    assert match(town, Filters(towns=["Ірпінь"]))[0]
    assert match(town, Filters(oblast_raions=["Бучанський"]))[0]
    assert match(town, Filters(oblast_all=True))[0]
    assert not match(town, Filters(kyiv_all=True))[0]
    zhk = flat(residential_complex="ЖК Нова Англія")
    assert match(zhk, Filters(complexes=["нова англія"]))[0]
    assert match(flat(title="Продам квартиру в ЖК Комфорт Таун"), Filters(complexes=["Комфорт Таун"]))[0]
    assert match(flat(metro="Героїв Дніпра"), Filters(metro=["Героїв Дніпра"]))[0]
    assert match(flat(microdistrict="Позняки"), Filters(microdistricts=["Позняки"]))[0]


def test_numeric_filters():
    f = Filters(price_max=80000, rooms=[2, 3], area_min=45, not_first_floor=True)
    assert match(flat(), f)[0]
    assert match(flat(price_usd=90000), f) == (False, "ціна")
    assert match(flat(rooms=1), f) == (False, "кімнати")
    assert match(flat(floor=1), f) == (False, "перший поверх")
    assert match(flat(rooms=5), Filters(rooms=[4]))[0]  # 4 = 4+
    assert match(flat(floor=9), Filters(not_last_floor=True)) == (False, "останній поверх")
    assert match(flat(price_usd=70000, area_total=50), Filters(ppm2_max=1000)) == (False, "ціна за м²")


def test_text_and_owner_filters():
    f = Filters(keywords=["єОселя"], stopwords=["переуступка"])
    assert match(flat(description="можлива єОселя"), f)[0]
    assert not match(flat(description="переуступка, єОселя"), f)[0]
    assert not match(flat(), Filters(), "red")[0]
    assert not match(flat(), Filters(include_yellow=False), "yellow")[0]
    assert match(flat(), Filters(), "yellow")[0]
    assert not match(flat(source="domria"), Filters(sources=["olx"]))[0]
    assert not match(flat(photos=[]), Filters(photos_only=True))[0]


def test_owner_score():
    assert score(flat(seller_type="business"))[0] == "red"
    assert score(flat(description="Без комісій, рієлторів. Власник"))[0] == "green"
    assert score(flat(description="Агентство нерухомості, комісія 3%"))[0] == "red"
    assert score(flat(), seller_active_ads=3)[0] == "yellow"
    assert score(flat(), seller_active_ads=7)[0] == "red"
    assert agent_text_hits("Рієлторам прошу не турбувати") == []


def test_kyiv_location_resolution():
    l = flat(district=None)
    resolve_kyiv_location(l, "Березняки")
    assert l.district == "Дніпровський" and l.microdistrict == "Березняки"
    l = flat(district=None)
    resolve_kyiv_location(l, "Оболонский")
    assert l.district == "Оболонський"
    assert canonical_metro("Площа Українських Героїв(Льва Толстого)") == "Площа Українських Героїв"


@pytest.mark.parametrize("text,expected", [
    ("50000-80000", (50000, 80000)),
    ("50к – 80к", (50000, 80000)),
    ("до 80 000", (None, 80000)),
    ("від 40000", (40000, None)),
    ("1,2 млн", (None, 1_200_000)),
])
def test_parse_range(text, expected):
    assert parse_range(text) == expected


def test_parse_misc():
    assert parse_list("Нова Англія, Комфорт Таун;Файна Таун") == ["Нова Англія", "Комфорт Таун", "Файна Таун"]
    assert parse_times("9:00, 14:00, 19") == ["09:00", "14:00", "19:00"]
    assert parse_quiet("22:00-08:00") == ("22:00", "08:00")
    assert parse_quiet("ні") is None
    with pytest.raises(ValueError):
        parse_range("багато")


def test_quiet_and_digest():
    tz = ZoneInfo("Europe/Kyiv")
    u = User(id=1, settings={"quiet_from": "22:00", "quiet_to": "08:00", "digest_times": ["09:00", "19:00"]})
    assert in_quiet_hours(u, datetime(2026, 1, 1, 23, 0, tzinfo=tz))
    assert in_quiet_hours(u, datetime(2026, 1, 1, 7, 59, tzinfo=tz))
    assert not in_quiet_hours(u, datetime(2026, 1, 1, 12, 0, tzinfo=tz))
    assert digest_due(u, datetime(2026, 1, 1, 9, 5, tzinfo=tz))
    u.last_digest_at = datetime(2026, 1, 1, 7, 6)  # 09:06 за Києвом у UTC
    assert not digest_due(u, datetime(2026, 1, 1, 9, 10, tzinfo=tz))
    assert digest_due(u, datetime(2026, 1, 1, 19, 1, tzinfo=tz))
