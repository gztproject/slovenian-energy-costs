"""Year-end behaviour: 2027 rates, missing future rates, stored monthly state."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from custom_components.slovenian_energy_costs.billing.engine import (
    NOTE_NETWORK_RATE_MISSING,
    BillingEngine,
    is_bookable,
)
from custom_components.slovenian_energy_costs.models import (
    ComputationQuality,
    MonthlyPeriodState,
    SettlementInterval,
    SiteConfig,
)

TZ = ZoneInfo("Europe/Ljubljana")
UTC = ZoneInfo("UTC")


def _interval(start: datetime, kwh: str = "1", **kwargs) -> SettlementInterval:
    return SettlementInterval(
        interval_id=start.isoformat(),
        interval_start=start,
        interval_end=start,
        physical_import_kwh=Decimal(kwh),
        supplier_billable_kwh=Decimal(kwh),
        **kwargs,
    )


def test_first_interval_of_2027_uses_2027_rates(site_config: SiteConfig) -> None:
    engine = BillingEngine(site_config)
    # 1 Jan 2027 00:00 local (holiday, high season) -> block 4 = 0.01626
    result = engine.calculate_interval(_interval(datetime(2027, 1, 1, 0, 0, tzinfo=TZ)))
    assert result.quality == ComputationQuality.ACTUAL
    assert result.network_block == 4
    assert result.network_energy_cost == Decimal("0.01626")
    assert result.tariff_version == "TP2027-UL2392-26"


def test_utc_interval_start_uses_local_date_for_rates(site_config: SiteConfig) -> None:
    engine = BillingEngine(site_config)
    # 23:00 UTC on 31 Dec 2026 is 00:00 on 1 Jan 2027 in Ljubljana.
    result = engine.calculate_interval(
        _interval(datetime(2026, 12, 31, 23, 0, tzinfo=UTC))
    )
    assert result.tariff_version == "TP2027-UL2392-26"
    assert result.network_energy_cost == Decimal("0.01626")


def test_missing_future_rates_degrade_and_still_book(site_config: SiteConfig) -> None:
    engine = BillingEngine(site_config)
    start = datetime(2028, 1, 5, 10, 0, tzinfo=TZ)
    result = engine.calculate_interval(_interval(start))
    assert result.quality == ComputationQuality.INCOMPLETE
    assert NOTE_NETWORK_RATE_MISSING in result.notes
    assert result.network_energy_cost == 0
    assert result.supplier_energy_cost == Decimal("0.10000")
    assert result.vat > 0
    assert is_bookable(result)


def test_skipped_settlement_is_not_bookable(site_config: SiteConfig) -> None:
    engine = BillingEngine(site_config)
    result = engine.calculate_interval(
        _interval(
            datetime(2027, 6, 1, 10, 0, tzinfo=TZ), settlement_accumulated=False
        )
    )
    assert not is_bookable(result)


def test_monthly_invoice_is_sum_of_components() -> None:
    month = MonthlyPeriodState(year=2027, month=1)
    month.supplier_energy_cost = Decimal("10")
    month.network_energy_cost = Decimal("5")
    month.network_power_cost = Decimal("12")
    month.other_charges = Decimal("3")  # levies + fixed fee
    month.vat = Decimal("6.6")
    month.recompute_invoice()
    assert month.estimated_invoice == Decimal("36.6")


def test_stored_double_counted_invoice_is_repaired_on_load() -> None:
    stored = {
        "year": 2026,
        "month": 12,
        "supplier_energy_cost": "10",
        "network_energy_cost": "5",
        "network_power_cost": "12",
        "other_charges": "5",  # includes the 2 EUR fixed fee once
        "vat": "7.04",
        "estimated_invoice": "41.04",  # old bug: fixed fee added a second time
        "power_charged": True,
    }
    month = MonthlyPeriodState.from_dict(stored)
    assert month.estimated_invoice == Decimal("39.04")
    assert month.fixed_charged is True  # pre-b5 states charged it with power
