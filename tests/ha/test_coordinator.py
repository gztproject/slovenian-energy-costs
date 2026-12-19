"""Coordinator behaviour inside a real Home Assistant test instance.

Skipped unless Home Assistant and pytest-homeassistant-custom-component are
installed (they need a Python version supported by Home Assistant).
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest

pytest.importorskip("pytest_homeassistant_custom_component")

from homeassistant.core import HomeAssistant  # noqa: E402
from homeassistant.helpers import issue_registry as ir  # noqa: E402

from custom_components.slovenian_energy_costs.const import DOMAIN  # noqa: E402
from custom_components.slovenian_energy_costs.coordinator import (  # noqa: E402
    BillingCoordinator,
)
from custom_components.slovenian_energy_costs.models import SiteConfig  # noqa: E402
from custom_components.slovenian_energy_costs.storage import (  # noqa: E402
    BillingStore,
)

TZ = ZoneInfo("Europe/Ljubljana")
IMPORT = "sensor.grid_import"
PRICE = "sensor.spot_price"


def _config(**overrides) -> SiteConfig:
    base = {
        "site_name": "Test",
        "site_role": "consumer",
        "grid_import_entity": IMPORT,
        "supplier_et_price": Decimal("0.10"),
        "customer_category": "0",
        "agreed_power": {1: Decimal("4"), 2: Decimal("4"), 3: Decimal("4")},
        "excise_rate": Decimal("0.001"),
        "ove_spte_rate": Decimal("0.002"),
    }
    base.update(overrides)
    return SiteConfig(**base)


async def _start(hass: HomeAssistant, config: SiteConfig) -> BillingCoordinator:
    coordinator = BillingCoordinator(
        hass, "entry1", config, BillingStore(hass, "entry1")
    )
    await coordinator.async_setup()
    return coordinator


def _meter(hass: HomeAssistant, kwh: str) -> None:
    hass.states.async_set(IMPORT, kwh, {"unit_of_measurement": "kWh"})


async def test_books_across_new_year_with_each_years_rates(
    hass: HomeAssistant,
) -> None:
    _meter(hass, "100.0")
    coordinator = await _start(hass, _config())
    try:
        await coordinator.async_process_due_intervals(
            datetime(2026, 12, 31, 23, 45, 10, tzinfo=TZ)
        )
        _meter(hass, "100.5")
        await coordinator.async_process_due_intervals(
            datetime(2027, 1, 1, 0, 0, 10, tzinfo=TZ)
        )
        _meter(hass, "101.5")
        await coordinator.async_process_due_intervals(
            datetime(2027, 1, 1, 0, 15, 10, tzinfo=TZ)
        )
        counters = coordinator.data.counters
        # 31 Dec 23:45 workday high season 2026 -> block 3 (0.01717)
        # 1 Jan 2027 00:00 holiday high season 2027 -> block 4 (0.01626)
        assert counters.network_energy_cost_total == (
            Decimal("0.5") * Decimal("0.01717") + Decimal("1.0") * Decimal("0.01626")
        )
        assert coordinator.data.last_billing_result.tariff_version == (
            "TP2027-UL2392-26"
        )
    finally:
        await coordinator.async_unload()


async def test_failed_booking_keeps_energy_for_the_next_interval(
    hass: HomeAssistant,
) -> None:
    _meter(hass, "50.0")
    hass.states.async_set(PRICE, "unavailable")
    coordinator = await _start(
        hass, _config(supplier_mode="dynamic", dynamic_price_entity=PRICE)
    )
    try:
        await coordinator.async_process_due_intervals(
            datetime(2027, 3, 3, 10, 0, 10, tzinfo=TZ)
        )
        _meter(hass, "51.0")
        # Price unavailable: must not raise, and must not drop the 1 kWh.
        await coordinator.async_process_due_intervals(
            datetime(2027, 3, 3, 10, 15, 10, tzinfo=TZ)
        )
        assert coordinator.status == "booking_failed"
        assert coordinator.data.meter_baseline.import_total_kwh == Decimal("50.0")
        assert coordinator.data.counters.supplier_energy_cost_total == 0

        hass.states.async_set(PRICE, "0.2")
        _meter(hass, "52.0")
        await coordinator.async_process_due_intervals(
            datetime(2027, 3, 3, 10, 30, 10, tzinfo=TZ)
        )
        assert coordinator.status == "ready"
        assert coordinator.data.counters.supplier_energy_cost_total == Decimal("0.4")
    finally:
        await coordinator.async_unload()


async def test_fixed_monthly_fee_is_counted_once(hass: HomeAssistant) -> None:
    _meter(hass, "10.0")
    coordinator = await _start(hass, _config(fixed_monthly_supplier=Decimal("2")))
    try:
        reading = Decimal("10.0")
        for minute in (0, 15, 30, 45):
            reading += Decimal("1")
            _meter(hass, str(reading))
            await coordinator.async_process_due_intervals(
                datetime(2027, 3, 3, 10, minute, 10, tzinfo=TZ)
            )
        month = coordinator.data.monthly
        levies = Decimal("3") * Decimal("0.003")  # 3 booked intervals x 1 kWh
        assert month.other_charges == levies + Decimal("2")
        assert month.estimated_invoice == (
            month.supplier_energy_cost
            + month.network_energy_cost
            + month.network_power_cost
            + month.other_charges
            + month.vat
        )
    finally:
        await coordinator.async_unload()


async def test_missing_rates_raise_a_repair_issue(hass: HomeAssistant) -> None:
    _meter(hass, "10.0")
    coordinator = await _start(hass, _config())
    try:
        await coordinator.async_process_due_intervals(
            datetime(2028, 1, 5, 10, 0, 10, tzinfo=TZ)
        )
        _meter(hass, "11.0")
        await coordinator.async_process_due_intervals(
            datetime(2028, 1, 5, 10, 15, 10, tzinfo=TZ)
        )
        issue = ir.async_get(hass).async_get_issue(
            DOMAIN, "missing_network_tariff_entry1"
        )
        assert issue is not None
        assert issue.translation_placeholders == {"date": "2028-01-05"}
        # Supplier energy is still booked; only the network part is missing.
        assert coordinator.data.counters.supplier_energy_cost_total == Decimal("0.1")
        assert coordinator.data.billing_data_quality == "incomplete"
    finally:
        await coordinator.async_unload()


EXPORT = "sensor.grid_export"


def _export(hass: HomeAssistant, kwh: str) -> None:
    hass.states.async_set(EXPORT, kwh, {"unit_of_measurement": "kWh"})


def _last_reset(coordinator: BillingCoordinator, key: str):
    from custom_components.slovenian_energy_costs.sensor import SENSORS

    description = next(d for d in SENSORS if d.key == key)
    assert description.last_reset_fn is not None
    return description.last_reset_fn(coordinator)


async def test_year_end_books_the_last_interval_into_the_old_year(
    hass: HomeAssistant, freezer
) -> None:
    """The 23:45 interval stays in December and 2026; 2027 starts from zero."""
    from datetime import date

    from custom_components.slovenian_energy_costs.const import MODEL_NET_METERING

    freezer.move_to(datetime(2026, 12, 31, 23, 40, tzinfo=TZ))
    _meter(hass, "100.0")
    _export(hass, "200.0")
    config = _config(
        billing_models=[MODEL_NET_METERING],
        grid_export_entity=EXPORT,
        net_metering_opening_balance=Decimal("500"),
        net_metering_opening_date=date(2026, 6, 1),
    )
    coordinator = await _start(hass, config)
    try:
        assert coordinator.data.net_metering.opening_balance_kwh == Decimal("500")
        assert _last_reset(coordinator, "net_metering_balance") is None
        assert _last_reset(coordinator, "month_estimated_invoice") is None

        await coordinator.async_process_due_intervals(
            datetime(2026, 12, 31, 23, 45, 10, tzinfo=TZ)
        )
        _meter(hass, "101.0")
        _export(hass, "203.0")
        freezer.move_to(datetime(2027, 1, 1, 0, 0, 10, tzinfo=TZ))
        await coordinator.async_process_due_intervals(
            datetime(2027, 1, 1, 0, 0, 10, tzinfo=TZ)
        )

        previous = coordinator.data.net_metering_previous
        assert previous is not None and previous.year == 2026
        assert previous.observed_export_kwh == Decimal("3.0")
        assert previous.observed_import_kwh == Decimal("1.0")
        assert previous.balance_kwh == Decimal("502.0")

        current = coordinator.data.net_metering
        assert current.year == 2027
        assert current.opening_balance_kwh == Decimal("0")
        assert current.history_complete is True
        assert current.observed_export_kwh == Decimal("0")

        monthly = coordinator.data.monthly
        assert (monthly.year, monthly.month) == (2027, 1)
        assert monthly.supplier_energy_cost == Decimal("0")
        assert coordinator.data.counters.supplier_energy_cost_total == Decimal("0.1")

        year_start = datetime(2027, 1, 1, tzinfo=TZ)
        assert _last_reset(coordinator, "net_metering_balance") == year_start
        assert _last_reset(coordinator, "annual_export") == year_start
        assert _last_reset(coordinator, "month_estimated_invoice") == year_start
        assert _last_reset(coordinator, "invoice_cost_total") is None

        _meter(hass, "101.5")
        _export(hass, "204.0")
        await coordinator.async_process_due_intervals(
            datetime(2027, 1, 1, 0, 15, 10, tzinfo=TZ)
        )
        assert current.observed_export_kwh == Decimal("1.0")
        assert current.balance_kwh == Decimal("0.5")
        assert monthly.supplier_energy_cost == Decimal("0.05")
    finally:
        await coordinator.async_unload()


async def test_year_start_after_restart_does_not_reuse_the_old_opening(
    hass: HomeAssistant, freezer
) -> None:
    """HA was off over New Year: the stored 2026 year still rolls over cleanly."""
    from datetime import date

    from custom_components.slovenian_energy_costs.const import MODEL_NET_METERING

    config = _config(
        billing_models=[MODEL_NET_METERING],
        grid_export_entity=EXPORT,
        net_metering_opening_balance=Decimal("500"),
        net_metering_opening_date=date(2026, 6, 1),
    )
    _meter(hass, "100.0")
    _export(hass, "200.0")
    freezer.move_to(datetime(2026, 12, 30, 12, 0, tzinfo=TZ))
    coordinator = await _start(hass, config)
    await coordinator.store.async_save()
    await coordinator.async_unload()

    freezer.move_to(datetime(2027, 1, 2, 9, 0, tzinfo=TZ))
    restarted = await _start(hass, config)
    try:
        current = restarted.data.net_metering
        assert current.year == 2027
        assert current.opening_balance_kwh == Decimal("0")
        assert current.opening_source == "rollover"
        assert restarted.data.net_metering_previous.opening_balance_kwh == Decimal(
            "500"
        )
    finally:
        await restarted.async_unload()


async def test_monetary_reset_sets_last_reset(hass: HomeAssistant, freezer) -> None:
    freezer.move_to(datetime(2026, 12, 19, 12, 0, tzinfo=TZ))
    _meter(hass, "100.0")
    coordinator = await _start(hass, _config())
    try:
        assert _last_reset(coordinator, "invoice_cost_total") is None
        await coordinator.async_reset_monetary_counters()
        when = _last_reset(coordinator, "invoice_cost_total")
        assert when is not None
        assert when == _last_reset(coordinator, "month_estimated_invoice")
        assert when == _last_reset(coordinator, "grid_variable_cost_total")
    finally:
        await coordinator.async_unload()
