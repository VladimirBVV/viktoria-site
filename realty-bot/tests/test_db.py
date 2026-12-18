import pytest
from sqlalchemy import select

from core.filters import Filters
from core.listing import Listing
from db import repo
from db.models import Notification, SourceState, Subscription, User


@pytest.fixture
async def db(tmp_path):
    await repo.init_db(f"sqlite+aiosqlite:///{tmp_path}/t.db")
    async with repo.Session() as s:
        s.add(User(id=1, name="t", settings={"mode": "instant"}))
        s.add(Subscription(id=1, user_id=1, name="Оболонь", filters=Filters(kyiv_districts=["Оболонський"]).to_dict()))
        await s.commit()
    yield
    await repo.engine.dispose()


def mk(source, eid, **kw):
    d = dict(source=source, external_id=eid, url=f"https://{source}/{eid}", city="Київ", district="Оболонський",
             rooms=2, area_total=55, price_usd=80000, property_type="flat", seller_id="s1")
    d.update(kw)
    return Listing(**d)


async def test_bootstrap_then_notify_and_dedup(db):
    new, drops, boot = await repo.ingest("olx", [mk("olx", "1")])
    assert boot and len(new) == 1  # перший запуск — лише запам'ятовуємо
    new, drops, boot = await repo.ingest("olx", [mk("olx", "1"), mk("olx", "2", district="Печерський")])
    assert not boot and len(new) == 1
    assert await repo.enqueue_new(new) == 0  # Печерський не підходить

    async with repo.Session() as s:
        s.add(SourceState(source="domria", bootstrapped=True))
        await s.commit()
    new, _, _ = await repo.ingest("domria", [mk("domria", "9", price_usd=81000, area_total=55.5, seller_id="x")])
    assert await repo.enqueue_new(new) == 1
    async with repo.Session() as s:
        rows = {r.external_id: r for r in (await s.execute(select(repo.ListingRow))).scalars()}
    assert rows["9"].cluster_id and rows["9"].cluster_id == rows["1"].cluster_id  # той самий об'єкт на двох сайтах


async def test_price_drop(db):
    await repo.ingest("olx", [mk("olx", "1")])
    new, _, _ = await repo.ingest("olx", [mk("olx", "5")])
    await repo.enqueue_new(new)
    async with repo.Session() as s:
        n = (await s.execute(select(Notification))).scalar_one()
        n.sent_at = repo.utcnow()
        await s.commit()
    _, drops, _ = await repo.ingest("olx", [mk("olx", "5", price_usd=75000)])
    assert drops and drops[0][1] == 80000
    assert await repo.enqueue_price_drops(drops) == 1
    assert await repo.enqueue_price_drops(drops) == 0  # без дублів


async def test_seller_with_many_ads_is_flagged(db):
    await repo.ingest("olx", [mk("olx", str(i), seller_id="agent", district=None) for i in range(1)])
    await repo.ingest("olx", [mk("olx", str(i), seller_id="agent") for i in range(10, 16)])
    async with repo.Session() as s:
        levels = [r.owner_level for r in (await s.execute(select(repo.ListingRow).order_by(repo.ListingRow.id))).scalars()]
    assert levels[0] == "green" and levels[-1] in ("yellow", "red")


async def test_manual_mode_queues_nothing(db):
    async with repo.Session() as s:
        u = await s.get(User, 1)
        u.settings = {"mode": "manual"}
        await s.commit()
    await repo.ingest("olx", [mk("olx", "1")])
    new, _, _ = await repo.ingest("olx", [mk("olx", "2")])
    assert await repo.enqueue_new(new) == 0


async def test_no_new_listings_is_not_empty_source(db, monkeypatch):
    """Вночі DOM.RIA може не мати нових оголошень — це не привід для тривоги «0 оголошень»."""
    import scheduler
    from config import Config
    from sources.domria import DomRiaSource

    async def no_refresh():
        return None

    monkeypatch.setattr(scheduler.rates, "refresh", no_refresh)

    class Src(DomRiaSource):
        def __init__(self, ids, fail=False):
            super().__init__()
            self.ids, self.fail = ids, fail

        async def search_ids(self, cat, page=0, limit=None):
            if self.fail:
                raise ValueError("boom")
            return self.ids

    await repo.ingest("domria", [mk("domria", "7")])
    async with repo.Session() as s:
        (await s.get(SourceState, "domria")).bootstrapped = True
        await s.commit()
    monkeypatch.setenv("BOT_TOKEN", "1:x")
    cfg = Config.load()

    for _ in range(4):
        await scheduler.run_source(Src(["7"]), cfg)  # сайт показує лише вже відоме
    async with repo.Session() as s:
        st = await s.get(SourceState, "domria")
        assert st.empty_runs == 0 and st.last_error is None

    await scheduler.run_source(Src([], fail=True), cfg)  # усі пошуки впали → це помилка, а не «0»
    async with repo.Session() as s:
        st = await s.get(SourceState, "domria")
        assert st.last_error and "DOM.RIA" in st.last_error
