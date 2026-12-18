"""Базовий адаптер джерела: ввічливий HTTP-клієнт з обмеженням частоти і повторами."""
from __future__ import annotations

import asyncio
import logging
import random
import time
from abc import ABC, abstractmethod
from typing import Awaitable, Callable

import httpx

from core.listing import Listing

log = logging.getLogger(__name__)

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
)


class SourceBlocked(Exception):
    """Сайт повернув сторінку захисту (Cloudflare тощо)."""


class Source(ABC):
    name: str = "base"
    min_delay: float = 2.0  # секунд між запитами до одного домену
    # Скільки оголошень сайт показав за останню перевірку (і нових, і вже відомих).
    # За цим числом визначаємо, чи сайт справді «порожній», а не просто немає нових.
    seen_count: int = 0

    def __init__(self, client: httpx.AsyncClient | None = None):
        self.client = client or httpx.AsyncClient(
            timeout=30,
            follow_redirects=True,
            headers={
                "User-Agent": USER_AGENT,
                "Accept-Language": "uk-UA,uk;q=0.9",
            },
        )
        self._last_request = 0.0
        self._lock = asyncio.Lock()

    async def get(self, url: str, **kw) -> httpx.Response:
        """GET з паузою між запитами та експоненційними повторами."""
        delay = 2.0
        for attempt in range(4):
            async with self._lock:
                wait = self.min_delay + random.uniform(0, 1) - (time.monotonic() - self._last_request)
                if wait > 0:
                    await asyncio.sleep(wait)
                self._last_request = time.monotonic()
                try:
                    r = await self.client.get(url, **kw)
                except httpx.HTTPError as e:
                    err: Exception = e
                else:
                    if r.status_code == 403 and "Just a moment" in r.text[:2000]:
                        raise SourceBlocked(f"{self.name}: сторінка захисту Cloudflare")
                    if r.status_code < 500 and r.status_code != 429:
                        r.raise_for_status()
                        return r
                    err = httpx.HTTPStatusError(f"HTTP {r.status_code}", request=r.request, response=r)
            log.warning("%s: %s (спроба %d)", self.name, err, attempt + 1)
            await asyncio.sleep(delay)
            delay *= 2
        raise err

    @abstractmethod
    async def fetch_new(self, is_known: Callable[[str], Awaitable[bool]], deep: bool = False) -> list[Listing]:
        """Повертає свіжі оголошення. is_known(external_id) — чи є оголошення вже в базі
        (дозволяє не завантажувати деталі повторно). deep=True — перший запуск:
        підтягнути історію за кілька днів, щоб пошук «за тиждень» одразу мав дані."""

    async def close(self) -> None:
        await self.client.aclose()
