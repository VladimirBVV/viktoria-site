from pathlib import Path

from core.listing import source_label
from sources.lun import extract_realties, page_slug, parse_realty

HTML = (Path(__file__).parent / "fixtures" / "flatfy_page.html").read_text(encoding="utf-8")


def test_extract_handles_js_undefined():
    items, total = extract_realties(HTML)
    assert total == 50 and len(items) == 3


def test_parse_rieltor_and_lun_skip_olx():
    items, _ = extract_realties(HTML)
    rieltor, lun, olx = (parse_realty(i, "flat") for i in items)
    assert olx is None  # OLX бот збирає напряму

    assert rieltor.source == "lun" and "rieltor.ua" in rieltor.url
    assert source_label(rieltor.source, rieltor.url) == "Rieltor.ua (через LUN)"
    assert rieltor.price_usd == 600000 and rieltor.area_total == 140 and rieltor.rooms == 2
    assert rieltor.city == "Київ" and rieltor.district == "Печерський"
    assert rieltor.residential_complex == "ЖК TRIIINITY"
    assert rieltor.photos[0].startswith("https://market-images.lunstatic.net/lun-ua/720/720/images/offers/")
    assert rieltor.lat and 50 < rieltor.lat < 51 and 30 < rieltor.lon < 31
    assert rieltor.published_at is not None and rieltor.seller_type == "private"

    assert source_label(lun.source, lun.url) == "LUN"
    assert lun.district == "Дарницький" and lun.microdistrict == "Позняки"
    assert lun.metro and lun.street.startswith("Зарічна")


def test_page_slug():
    assert page_slug("квартир", "Софіївська Борщагівка") == "продаж-квартир-без-посередників-софіївська-борщагівка"


def test_old_filters_get_new_sources():
    from core.filters import Filters

    old = Filters.from_dict({"sources": ["domria", "olx", "rieltor"]})
    assert "lun" in old.sources
    picked = Filters.from_dict({"sources": ["olx"]})  # людина свідомо обрала лише OLX
    assert picked.sources == ["olx"]


async def test_stops_on_cloudflare():
    import pytest

    from sources.base import SourceBlocked
    from sources.lun import LunSource

    class Src(LunSource):
        calls = 0

        async def get(self, url, **kw):
            Src.calls += 1
            raise SourceBlocked("lun: сторінка захисту Cloudflare")

    async def known(_):
        return False

    with pytest.raises(SourceBlocked):
        await Src(towns=["Ірпінь", "Буча"]).fetch_new(known)
    assert Src.calls == 1  # одразу зупиняємось, а не стукаємо в усі сторінки
