"""Курси валют НБУ (кешуються на 6 годин)."""
from __future__ import annotations

import logging
import time

import httpx

log = logging.getLogger(__name__)

NBU_URL = "https://bank.gov.ua/NBUStatService/v1/statdirectory/exchange?json"


class Rates:
    def __init__(self, usd: float = 41.5, eur: float = 45.0):
        self.uah_per = {"UAH": 1.0, "USD": usd, "EUR": eur}
        self._updated = 0.0

    async def refresh(self, client: httpx.AsyncClient | None = None, force: bool = False) -> None:
        if not force and time.time() - self._updated < 6 * 3600:
            return
        own = client is None
        client = client or httpx.AsyncClient(timeout=15)
        try:
            r = await client.get(NBU_URL)
            r.raise_for_status()
            for row in r.json():
                if row.get("cc") in ("USD", "EUR"):
                    self.uah_per[row["cc"]] = float(row["rate"])
            self._updated = time.time()
            log.info("Курси НБУ: USD=%.2f EUR=%.2f", self.uah_per["USD"], self.uah_per["EUR"])
        except Exception as e:  # noqa: BLE001
            log.warning("Не вдалося оновити курси НБУ: %s", e)
        finally:
            if own:
                await client.aclose()

    def to_usd(self, amount: float | None, currency: str | None) -> float | None:
        if amount is None:
            return None
        cur = (currency or "USD").upper().replace("$", "USD").replace("ГРН", "UAH").replace("€", "EUR")
        if cur == "USD":
            return float(amount)
        return float(amount) * self.uah_per.get(cur, 1.0) / self.uah_per["USD"]

    def to_uah(self, amount: float | None, currency: str | None) -> float | None:
        usd = self.to_usd(amount, currency)
        return usd * self.uah_per["USD"] if usd is not None else None


rates = Rates()
