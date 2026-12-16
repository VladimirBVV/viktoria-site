from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from core.export import to_csv
from core.filters import Filters
from core.listing import Listing
from db import repo, search
from db.models import Hidden, ListingRow, SourceState, User, utcnow

OBOLON = Filters(kyiv_districts=["Оболонський"])


@pytest.fixture
async def db(tmp_path):
    await repo.init_db(f"sqlite+aiosqlite:///{tmp_path}/s.db")
    async with repo.Session() as s:
        s.add(User(id=1, name="t"))
        await s.commit()
    yield
    await repo.engine.dispose()


def ago(days: float) -> datetime:
    return datetime.now(timezone.utc) - timedelta(days=days)


def mk(eid, days=0.1, price=80000, area=50, district="Оболонський", source="olx", **kw):
    return Listing(source=source, external_id=eid, url=f"https://x/{eid}", city="Київ", district=district,
                   rooms=2, area_total=area, price_usd=price, property_type="flat", seller_id=f"s{eid}",
                   published_at=ago(days), **kw)


async def test_periods_and_counts(db):
    await repo.ingest("olx", [mk("1", 0.5), mk("2", 2), mk("3", 5), mk("4", 20), mk("5", 0.5, district="Печерський")])
    c = await search.period_counts(1, OBOLON, None)
    assert (c["d1"], c["d3"], c["d7"], c["d30"]) == (1, 2, 3, 4)
    assert c["new"] == 1  # без попереднього перегляду — за добу
    res = await search.search(1, OBOLON, "d7")
    assert [r.external_id for r in res.rows] == ["1", "2", "3"]  # від нових до старих


async def test_new_since_last_view_and_hidden(db):
    await repo.ingest("olx", [mk("1", 3), mk("2", 0.01)])
    res = await search.search(1, OBOLON, "new", last_viewed=utcnow() - timedelta(hours=1))
    assert [r.external_id for r in res.rows] == ["2"]
    async with repo.Session() as s:
        lid = (await s.execute(select(ListingRow.id).where(ListingRow.external_id == "2"))).scalar_one()
        s.add(Hidden(user_id=1, listing_id=lid))
        await s.commit()
    assert (await search.search(1, OBOLON, "d7")).rows[0].external_id == "1"


async def test_sorting(db):
    await repo.ingest("olx", [mk("a", 1, price=90000, area=60), mk("b", 2, price=60000, area=40),
                              mk("c", 3, price=70000, area=70)])
    ids = lambda res: [r.external_id for r in res.rows]  # noqa: E731
    assert ids(await search.search(1, OBOLON, "d7", sort="price")) == ["b", "c", "a"]
    assert ids(await search.search(1, OBOLON, "d7", sort="ppm2")) == ["c", "a", "b"]
    assert ids(await search.search(1, OBOLON, "d7", sort="area")) == ["c", "a", "b"]


async def test_below_market(db):
    normal = [mk(str(i), 1, price=100000 + i * 1000, area=50) for i in range(6)]  # ~2000-2100 $/м²
    cheap = mk("deal", 1, price=70000, area=50)  # 1400 $/м² — на ~32% нижче
    typo = mk("typo", 1, price=5000, area=50)  # явна помилка в ціні — не показуємо як «вигідне»
    await repo.ingest("olx", normal + [cheap, typo])
    res = await search.search(1, OBOLON, "d7", kind="cheap")
    assert [r.external_id for r in res.rows] == ["deal"]
    assert "дешевше" in res.notes[res.rows[0].id]


async def test_price_drop_kind(db):
    await repo.ingest("olx", [mk("1", 3, price=100000), mk("2", 3, price=50000)])
    await repo.ingest("olx", [mk("1", 3, price=90000), mk("2", 3, price=50000)])
    res = await search.search(1, OBOLON, "d7", kind="drop")
    assert [r.external_id for r in res.rows] == ["1"]
    assert "10%" in res.notes[res.rows[0].id]


async def test_cross_site_duplicate_shown_once(db):
    await repo.ingest("olx", [mk("1", 1)])
    async with repo.Session() as s:
        s.add(SourceState(source="domria", bootstrapped=True))
        await s.commit()
    await repo.ingest("domria", [mk("9", 1, source="domria", price=80500)])
    assert len((await search.search(1, OBOLON, "d7")).rows) == 1


async def test_csv_export(db):
    await repo.ingest("olx", [mk("1", 1, residential_complex="ЖК Тест")])
    res = await search.search(1, OBOLON, "d7")
    data = to_csv(res.rows, {res.rows[0].id: "🔥 На 20% дешевше"})
    text = data.decode("utf-8-sig")
    assert text.splitlines()[0].startswith("Дата публікації;Сайт;Тип")
    assert "ЖК Тест" in text and "OLX" in text and "На 20% дешевше" in text and "https://x/1" in text


async def test_migration_adds_columns(tmp_path):
    import sqlite3
    path = tmp_path / "old.db"
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE subscriptions (id INTEGER PRIMARY KEY, user_id BIGINT, name VARCHAR, "
                "filters JSON, active BOOLEAN, created_at DATETIME)")
    con.commit()
    con.close()
    await repo.init_db(f"sqlite+aiosqlite:///{path}")
    await repo.engine.dispose()
    cols = {r[1] for r in sqlite3.connect(path).execute("PRAGMA table_info(subscriptions)")}
    assert "last_viewed_at" in cols
