"""Effective-dated rate registry for network and levy rates."""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Any

from ..models import RateRecord

DATA_DIR = Path(__file__).parent / "data"
NETWORK_RATE_FILES = "network_rates_*.json"


class MissingTariffError(LookupError):
    """Raised when no rate covers the requested date."""


class RateRegistry:
    """Versioned collection of effective-dated rates."""

    def __init__(
        self,
        rates: list[RateRecord],
        tariff_version: str,
        *,
        versions: list[tuple[date, date | None, str]] | None = None,
    ) -> None:
        self._rates = rates
        self.tariff_version = tariff_version
        self._versions = versions or []

    def version_for(self, when: date) -> str:
        """Return the tariff table version that applies on a date."""
        for start, end, version in self._versions:
            if when >= start and (end is None or when <= end):
                return version
        return "none"

    def covers(self, rate_type: str, when: date) -> bool:
        """Return True if any rate of this type applies on the date."""
        return any(r.rate_type == rate_type and r.covers(when) for r in self._rates)

    def find(
        self,
        rate_type: str,
        when: date,
        *,
        customer_category: str | None = None,
        network_block: int | None = None,
    ) -> RateRecord:
        """Find the unique matching rate or raise MissingTariffError."""
        matches: list[RateRecord] = []
        for rate in self._rates:
            if rate.rate_type != rate_type:
                continue
            if not rate.covers(when):
                continue
            if (
                customer_category is not None
                and rate.customer_category is not None
                and rate.customer_category != customer_category
            ):
                continue
            if (
                network_block is not None
                and rate.network_block is not None
                and rate.network_block != network_block
            ):
                continue
            matches.append(rate)
        if not matches:
            raise MissingTariffError(
                f"No {rate_type} rate for {when} "
                f"(category={customer_category}, block={network_block})"
            )
        # Prefer the most specific match (with category/block), then the newest.
        matches.sort(
            key=lambda r: (
                0 if r.customer_category is not None else 1,
                0 if r.network_block is not None else 1,
                -r.effective_from.toordinal(),
            )
        )
        return matches[0]

    def try_find(
        self,
        rate_type: str,
        when: date,
        *,
        customer_category: str | None = None,
        network_block: int | None = None,
    ) -> RateRecord | None:
        try:
            return self.find(
                rate_type,
                when,
                customer_category=customer_category,
                network_block=network_block,
            )
        except MissingTariffError:
            return None


def _record(
    payload: dict[str, Any],
    *,
    rate_id: str,
    rate_type: str,
    value: str,
    unit: str,
    effective_from: date,
    effective_until: date | None,
    customer_category: str | None = None,
    network_block: int | None = None,
    notes: str | None = None,
) -> RateRecord:
    return RateRecord(
        rate_id=rate_id,
        rate_type=rate_type,
        value=Decimal(value),
        unit=unit,
        effective_from=effective_from,
        effective_until=effective_until,
        customer_category=customer_category,
        network_block=network_block,
        source_url=payload.get("source_url"),
        source_date=(
            date.fromisoformat(payload["source_date"])
            if payload.get("source_date")
            else None
        ),
        notes=notes,
    )


def _build_from_network_json(payload: dict[str, Any]) -> list[RateRecord]:
    """Build rate records from one bundled tariff table (one regulatory act)."""
    version = payload["tariff_version"]
    start = date.fromisoformat(payload["effective_from"])
    end = date.fromisoformat(payload["effective_until"])
    rates: list[RateRecord] = []

    for category, blocks in payload.get("combined", {}).items():
        for block_s, values in blocks.items():
            block = int(block_s)
            rates.append(
                _record(
                    payload,
                    rate_id=f"net_energy_{category}_b{block}_{version}",
                    rate_type="network_energy",
                    value=values["energy"],
                    unit="EUR/kWh",
                    effective_from=start,
                    effective_until=end,
                    customer_category=str(category),
                    network_block=block,
                )
            )
            rates.append(
                _record(
                    payload,
                    rate_id=f"net_power_{category}_b{block}_{version}",
                    rate_type="network_power",
                    value=values["power"],
                    unit="EUR/kW/month",
                    effective_from=start,
                    effective_until=end,
                    customer_category=str(category),
                    network_block=block,
                )
            )

    without = payload.get("without_15min", {}).get("nn")
    if without:
        for key, rate_type, unit in (
            ("energy_et", "network_energy_et", "EUR/kWh"),
            ("energy_vt", "network_energy_vt", "EUR/kWh"),
            ("energy_mt", "network_energy_mt", "EUR/kWh"),
            ("power", "network_power_flat", "EUR/kW/month"),
        ):
            rates.append(
                _record(
                    payload,
                    rate_id=f"{rate_type}_nn_{version}",
                    rate_type=rate_type,
                    value=without[key],
                    unit=unit,
                    effective_from=start,
                    effective_until=end,
                    customer_category="0",
                )
            )

    # Transitional reduced power rates, each valid for an explicit date range.
    for period in payload.get("reduced_power_periods", []):
        p_start = date.fromisoformat(period["effective_from"])
        p_end = date.fromisoformat(period["effective_until"])
        tag = f"{p_start.isoformat()}_{p_end.isoformat()}"
        notes = period.get("notes")
        for category, blocks in period.get("combined", {}).items():
            for block_s, value in blocks.items():
                rates.append(
                    _record(
                        payload,
                        rate_id=f"net_power_reduced_{category}_b{block_s}_{tag}",
                        rate_type="network_power_reduced",
                        value=value,
                        unit="EUR/kW/month",
                        effective_from=p_start,
                        effective_until=p_end,
                        customer_category=str(category),
                        network_block=int(block_s),
                        notes=notes,
                    )
                )
        flat = period.get("without_15min", {}).get("nn")
        if flat:
            rates.append(
                _record(
                    payload,
                    rate_id=f"net_power_flat_reduced_nn_{tag}",
                    rate_type="network_power_flat_reduced",
                    value=flat,
                    unit="EUR/kW/month",
                    effective_from=p_start,
                    effective_until=p_end,
                    customer_category="0",
                    notes=notes,
                )
            )
    return rates


def build_registry(payloads: list[dict[str, Any]]) -> RateRegistry:
    """Combine several bundled tariff tables into one registry."""
    rates: list[RateRecord] = []
    versions: list[tuple[date, date | None, str]] = []
    for payload in sorted(payloads, key=lambda p: p["effective_from"]):
        rates.extend(_build_from_network_json(payload))
        versions.append(
            (
                date.fromisoformat(payload["effective_from"]),
                date.fromisoformat(payload["effective_until"]),
                payload["tariff_version"],
            )
        )
    label = "+".join(v for _, _, v in versions) or "none"
    return RateRegistry(rates, tariff_version=label, versions=versions)


@lru_cache(maxsize=1)
def get_default_registry() -> RateRegistry:
    """Load every bundled network tariff table (one file per regulatory act)."""
    payloads = []
    for path in sorted(DATA_DIR.glob(NETWORK_RATE_FILES)):
        with path.open(encoding="utf-8") as handle:
            payloads.append(json.load(handle))
    return build_registry(payloads)
