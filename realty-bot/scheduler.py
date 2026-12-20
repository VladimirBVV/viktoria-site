"""Періодичні задачі: перевірка сайтів, відправка сповіщень, контроль стану джерел."""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from aiogram import Bot
from apscheduler.schedulers.asyncio import AsyncIOScheduler

from bot.sender import dispatch
from config import Config
from core.listing import SOURCES
from core.rates import rates
from db import repo
from db.models import SourceState, utcnow
from sources.base import Source, SourceBlocked
from sources.domria import DomRiaSource
from sources.lun import LunSource
from sources.olx import OlxSource
from sources.rieltor import RieltorSource

log = logging.getLogger(__name__)


def build_sources(cfg: Config) -> list[tuple[Source, int]]:
    out: list[tuple[Source, int]] = []
    if cfg.domria_enabled:
        out.append((DomRiaSource(api_key=cfg.domria_api_key, backfill_days=cfg.backfill_days), cfg.domria_interval_min))
    if cfg.olx_enabled:
        out.append((OlxSource(pages=cfg.olx_pages, backfill_pages=cfg.olx_backfill_pages), cfg.olx_interval_min))
    if cfg.lun_enabled:
        out.append((LunSource(), cfg.lun_interval_min))
    if cfg.rieltor_enabled:
        out.append((RieltorSource(), cfg.rieltor_interval_min))
    return out


async def _update_state(source: str, **kw) -> None:
    async with repo.Session() as s:
        st = await s.get(SourceState, source) or SourceState(source=source)
        for k, v in kw.items():
            setattr(st, k, v)
        s.add(st)
        await s.commit()


async def run_source(src: Source, cfg: Config) -> None:
    started = utcnow()
    await _update_state(src.name, last_run_at=started)
    try:
        await rates.refresh()

        async def is_known(eid: str) -> bool:
            return await repo.is_known(src.name, eid)

        async with repo.Session() as s:
            st = await s.get(SourceState, src.name)
            deep = not (st and st.bootstrapped)
        if deep:
            log.info("%s: перший запуск — збираю історію (може тривати до години)", src.name)
        listings = await src.fetch_new(is_known, deep=deep)
        new_ids, drops, bootstrap = await repo.ingest(src.name, listings, cfg.seller_ads_threshold)
        queued = 0
        if not bootstrap:
            queued = await repo.enqueue_new(new_ids) + await repo.enqueue_price_drops(drops)
        async with repo.Session() as s:
            st = await s.get(SourceState, src.name)
            st.last_ok_at = utcnow()
            st.last_error = None
            st.last_count = len(listings)
            st.new_count = len(new_ids)
            # «Порожньо» — коли сайт не показав жодного оголошення взагалі, а не коли просто немає нових
            # (вночі нових на DOM.RIA може не бути годинами).
            seen = src.seen_count or len(listings)
            st.empty_runs = 0 if seen else st.empty_runs + 1
            if seen:
                st.alerted = False
            await s.commit()
        log.info(
            "%s: отримано %d, нових %d, знижень ціни %d, у черзі %d%s",
            src.name, len(listings), len(new_ids), len(drops), queued,
            " (перший запуск — без сповіщень)" if bootstrap else "",
        )
    except SourceBlocked as e:
        log.warning("%s заблоковано: %s", src.name, e)
        await _update_state(src.name, last_error=f"Сайт заблокував запит (Cloudflare): {e}")
    except Exception as e:  # noqa: BLE001
        log.exception("%s: помилка перевірки", src.name)
        await _update_state(src.name, last_error=f"{type(e).__name__}: {e}")


async def health_check(bot: Bot, cfg: Config, sources: list[str]) -> None:
    """Сповіщає адміністраторів, якщо джерело довго не працює або повертає 0 оголошень."""
    if not cfg.admin_ids:
        return
    now = utcnow()
    async with repo.Session() as s:
        for name in sources:
            st = await s.get(SourceState, name)
            if not st or st.alerted or not st.last_run_at:
                continue
            reason = None
            last_ok = st.last_ok_at or st.last_run_at
            if st.last_error and now - last_ok > timedelta(minutes=cfg.alert_after_min):
                reason = f"не працює вже {int((now - last_ok).total_seconds() // 60)} хв.\nПомилка: {st.last_error[:500]}"
            elif st.empty_runs >= 3:
                reason = "3 перевірки поспіль повернули 0 оголошень — можливо, змінилась структура сайту."
            if reason:
                st.alerted = True
                for admin in cfg.admin_ids:
                    try:
                        await bot.send_message(admin, f"⚠️ <b>{SOURCES.get(name, name)}</b>: {reason}")
                    except Exception:  # noqa: BLE001
                        log.warning("Не вдалося сповістити адміна %s", admin)
        await s.commit()


def setup_scheduler(bot: Bot, cfg: Config) -> tuple[AsyncIOScheduler, list[Source]]:
    sched = AsyncIOScheduler(timezone="UTC")
    sources = build_sources(cfg)
    now = datetime.now(timezone.utc)
    for i, (src, interval) in enumerate(sources):
        sched.add_job(
            run_source,
            "interval",
            minutes=interval,
            args=[src, cfg],
            id=f"source:{src.name}",
            next_run_time=now + timedelta(seconds=5 + 20 * i),  # розносимо старт у часі
            max_instances=1,
            coalesce=True,
            jitter=30,
        )
    sched.add_job(dispatch, "interval", seconds=30, args=[bot], id="dispatch", max_instances=1, coalesce=True)
    sched.add_job(
        health_check, "interval", minutes=5, args=[bot, cfg, [s.name for s, _ in sources]],
        id="health", max_instances=1, coalesce=True,
    )
    return sched, [s for s, _ in sources]
