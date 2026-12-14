import json
from pathlib import Path

from sources.domria import parse_detail
from sources.olx import extract_ads, parse_ad
from sources.rieltor import parse_search_page

FX = Path(__file__).parent / "fixtures"


def test_olx_parse():
    ads = extract_ads((FX / "olx_page.html").read_text(encoding="utf-8"))
    assert len(ads) == 3
    l = parse_ad(ads[0], "flat")
    assert l.source == "olx" and l.external_id == "943448606"
    assert l.rooms == 2 and l.area_total == 66 and l.floor == 3 and l.floors_total == 21
    assert l.city == "Київ" and l.district == "Голосіївський"
    assert l.residential_complex == "Нова Англія"
    assert l.market == "secondary"
    assert l.seller_type == "private" and l.seller_id
    assert l.price_usd and l.price_usd > 1000
    assert l.photos and l.photos[0].startswith("https://")


def test_domria_parse():
    d = json.loads((FX / "ria_detail.json").read_text(encoding="utf-8"))
    l = parse_detail(d, "flat")
    assert l.external_id == "35246904"
    assert l.price_usd == 320000
    assert l.rooms == 2 and l.area_total == 73 and l.floor == 6
    assert l.city == "Київ" and l.district == "Голосіївський"
    assert l.metro and l.metro.startswith("Площа Українських Героїв")
    assert l.url.startswith("https://dom.ria.com/uk/realty-")
    assert l.photos[0].startswith("https://cdn.riastatic.com/photos/") and l.photos[0].endswith("fl.jpg")
    assert "тег «Від господаря»" in l.owner_hints
    assert l.published_at.tzinfo is not None


def test_rieltor_heuristic_parse():
    html = """
    <div class="catalog-card">
      <a href="/irpen/flats-sale/view/13310920/">2-кімн. квартира, вул. Центральна 5</a>
      <div>65 000 $</div><div>2 кімн. · 54 м² · 3/9 поверх</div>
      <img src="https://img.rieltor.ua/1.jpg">
    </div>
    <div class="catalog-card">
      <a href="/flats-sale/view/13310954/">Квартира на Оболоні</a>
      <div>3 100 000 грн</div><div>1 кімн. · 38 м²</div>
    </div>"""
    ls = {l.external_id: l for l in parse_search_page(html)}
    a, b = ls["13310920"], ls["13310954"]
    assert a.city == "Ірпінь" and a.price_usd == 65000 and a.area_total == 54 and a.rooms == 2
    assert a.floor == 3 and a.floors_total == 9 and a.photos
    assert b.city == "Київ" and b.price_usd and b.price_usd < 100000
    assert b.url == "https://rieltor.ua/flats-sale/view/13310954/"
