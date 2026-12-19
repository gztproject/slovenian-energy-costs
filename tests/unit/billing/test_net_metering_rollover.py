"""Net-metering openings belong to one settlement year."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal

from custom_components.slovenian_energy_costs.billing.net_metering import (
    apply_opening_from_config,
    create_year_state,
)
from custom_components.slovenian_energy_costs.const import MODEL_NET_METERING
from custom_components.slovenian_energy_costs.models import (
    IntegrationStorage,
    MonthlyPeriodState,
    NetMeteringState,
    SiteConfig,
)


def _config(balance: str | None = "500", opening_date: date | None = None):
    return SiteConfig(
        site_name="Donor",
        site_role="producer",
        billing_models=[MODEL_NET_METERING],
        net_metering_opening_balance=Decimal(balance) if balance else None,
        net_metering_opening_date=opening_date,
    )


def test_dated_opening_is_not_carried_into_the_next_year() -> None:
    config = _config(opening_date=date(2026, 6, 1))
    state = create_year_state(2027, config, rolled_over=True)
    assert state.opening_balance_kwh == Decimal("0")
    assert state.opening_date == date(2027, 1, 1)
    assert state.opening_source == "rollover"
    assert state.history_complete is True

    apply_opening_from_config(state, config)  # runs on every boundary
    assert state.opening_balance_kwh == Decimal("0")
    assert state.history_complete is True


def test_undated_opening_stays_with_the_year_it_was_entered_for() -> None:
    config = _config(opening_date=None)
    first = create_year_state(2026, config)
    assert first.opening_balance_kwh == Decimal("500")
    assert first.opening_source == "config"

    second = create_year_state(2027, config, rolled_over=True)
    apply_opening_from_config(second, config)
    assert second.opening_balance_kwh == Decimal("0")
    assert second.opening_source == "rollover"


def test_opening_dated_in_the_new_year_still_applies() -> None:
    config = _config(balance="120", opening_date=date(2027, 3, 1))
    state = create_year_state(
        2027, _config(opening_date=date(2026, 6, 1)), rolled_over=True
    )
    state.observed_export_kwh = Decimal("30")
    apply_opening_from_config(state, config)
    assert state.opening_balance_kwh == Decimal("120")
    assert state.opening_date == date(2027, 3, 1)
    assert state.opening_source == "config"
    assert state.observed_export_kwh == Decimal("30")


def test_opening_from_another_year_is_ignored_without_a_rollover() -> None:
    # Started fresh in 2027 (for example after a year offline) with a 2026 opening.
    state = create_year_state(2027, _config(opening_date=date(2026, 6, 1)))
    assert state.opening_balance_kwh is None
    assert state.opening_source == "none"
    assert state.history_complete is False


def test_clearing_the_configured_opening_removes_it() -> None:
    state = create_year_state(2026, _config(opening_date=date(2026, 1, 1)))
    assert state.history_complete is True
    apply_opening_from_config(state, _config(balance=None))
    assert state.opening_balance_kwh is None
    assert state.opening_source == "none"
    assert state.history_complete is False


def test_balance_includes_the_opening() -> None:
    state = NetMeteringState(
        year=2026,
        opening_balance_kwh=Decimal("500"),
        observed_export_kwh=Decimal("40"),
        shared_deducted_kwh=Decimal("5"),
        observed_import_kwh=Decimal("10"),
    )
    assert state.balance_kwh == Decimal("525")


def test_states_saved_before_b6_load_with_their_opening_source() -> None:
    with_opening = NetMeteringState.from_dict(
        {"year": 2026, "opening_balance_kwh": "500", "opening_date": "2026-06-01"}
    )
    without = NetMeteringState.from_dict({"year": 2026})
    assert with_opening.opening_source == "config"
    assert without.opening_source == "none"
    assert with_opening.cycle_started_at is None


def test_storage_round_trip_keeps_previous_year_and_cycle_starts() -> None:
    start = datetime(2027, 1, 1, tzinfo=UTC)
    data = IntegrationStorage(
        monthly=MonthlyPeriodState(year=2027, month=1, cycle_started_at=start),
        net_metering=NetMeteringState(year=2027, cycle_started_at=start),
        net_metering_previous=NetMeteringState(
            year=2026, observed_export_kwh=Decimal("12.5")
        ),
        monetary_reset_at=start,
    )
    loaded = IntegrationStorage.from_dict(data.to_dict())
    assert loaded.monthly is not None and loaded.monthly.cycle_started_at == start
    assert loaded.net_metering is not None
    assert loaded.net_metering.cycle_started_at == start
    assert loaded.net_metering_previous is not None
    assert loaded.net_metering_previous.observed_export_kwh == Decimal("12.5")
    assert loaded.monetary_reset_at == start
