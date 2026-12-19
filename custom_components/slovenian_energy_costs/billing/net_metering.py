"""Annual net-metering donor accounting."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from ..models import NetMeteringState, SettlementInterval, SiteConfig


@dataclass(frozen=True, slots=True)
class NetMeteringUpdate:
    """Result of applying one interval to the net-metering account."""

    eligible_export_delta: Decimal
    shared_deduction: Decimal
    import_delta: Decimal
    export_delta: Decimal
    balance: Decimal
    history_complete: bool
    reserve_status: str


def apply_interval_to_net_metering(
    state: NetMeteringState,
    interval: SettlementInterval,
    *,
    config: SiteConfig,
) -> tuple[NetMeteringState, NetMeteringUpdate]:
    """Update annual net-metering state for a donor site.

    Donor deduction uses full allocated shared energy, not only used shared.
    """
    export_delta = interval.physical_export_kwh
    import_delta = interval.physical_import_kwh

    if config.donor_export_already_deducted:
        # Export sensor already excludes administratively shared energy
        shared_deduction = Decimal("0")
        eligible_delta = export_delta
    else:
        shared_deduction = interval.shared_allocated_kwh
        eligible_delta = export_delta - shared_deduction

    state.observed_export_kwh += export_delta
    state.observed_import_kwh += import_delta
    state.shared_deducted_kwh += shared_deduction

    balance = state.balance_kwh

    if state.history_complete:
        status = "complete"
    elif state.opening_balance_kwh is not None and state.opening_date is not None:
        status = "opening_balance_known"
    else:
        status = "incomplete_history"

    update = NetMeteringUpdate(
        eligible_export_delta=eligible_delta,
        shared_deduction=shared_deduction,
        import_delta=import_delta,
        export_delta=export_delta,
        balance=balance,
        history_complete=state.history_complete,
        reserve_status=status,
    )
    return state, update


def _history_complete_for_year(
    year: int,
    *,
    opening: Decimal | None,
    opening_date: date | None,
    recording_started: date | None = None,
) -> bool:
    if opening is not None and opening_date is not None:
        return opening_date <= date(year, 1, 1)
    if recording_started is not None and recording_started <= date(year, 1, 1):
        return True
    return False


def _config_opening_for_year(
    config: SiteConfig, year: int
) -> tuple[Decimal, date | None] | None:
    """The configured opening, if it belongs to ``year``.

    An opening is a balance for one settlement year. A dated opening belongs
    to the year of its date. An undated one belongs to the first year it is
    applied to; a year started by a rollover never takes it.
    """
    balance = config.net_metering_opening_balance
    if balance is None:
        return None
    opening_date = config.net_metering_opening_date
    if opening_date is not None and opening_date.year != year:
        return None
    return balance, opening_date


def _apply_config_opening(
    state: NetMeteringState,
    opening: tuple[Decimal, date | None],
    *,
    recording_started: date | None,
) -> None:
    state.opening_balance_kwh, state.opening_date = opening
    state.opening_source = "config"
    state.history_complete = _history_complete_for_year(
        state.year,
        opening=state.opening_balance_kwh,
        opening_date=state.opening_date,
        recording_started=recording_started,
    )


def create_year_state(
    year: int,
    config: SiteConfig,
    *,
    recording_started: date | None = None,
    rolled_over: bool = False,
) -> NetMeteringState:
    """Create net-metering state for a calendar year.

    ``rolled_over`` means the integration was tracking the previous year when
    this one started, so the new year is observed from 1 January with a zero
    opening, unless the configuration has a dated opening for this year.
    """
    state = NetMeteringState(year=year)
    opening = _config_opening_for_year(config, year)
    if opening is not None and (opening[1] is not None or not rolled_over):
        _apply_config_opening(state, opening, recording_started=recording_started)
    elif rolled_over:
        state.opening_balance_kwh = Decimal("0")
        state.opening_date = date(year, 1, 1)
        state.opening_source = "rollover"
        state.history_complete = True
    else:
        state.history_complete = _history_complete_for_year(
            year,
            opening=None,
            opening_date=None,
            recording_started=recording_started,
        )
    return state


def apply_opening_from_config(
    state: NetMeteringState,
    config: SiteConfig,
    *,
    recording_started: date | None = None,
) -> NetMeteringState:
    """Update opening fields on an existing year state; keep observed totals.

    Only an opening that belongs to the state's year is applied. If the
    configured opening was cleared or moved to another year, an opening that
    came from the configuration is removed again.
    """
    opening = _config_opening_for_year(config, state.year)
    if opening is not None:
        if opening[1] is None and state.opening_source == "rollover":
            return state  # an undated opening belongs to an earlier year
        _apply_config_opening(state, opening, recording_started=recording_started)
    elif state.opening_source == "config":
        state.opening_balance_kwh = None
        state.opening_date = None
        state.opening_source = "none"
        state.history_complete = _history_complete_for_year(
            state.year,
            opening=None,
            opening_date=None,
            recording_started=recording_started,
        )
    return state


def projected_year_end_balance(
    state: NetMeteringState,
    *,
    as_of: date,
) -> Decimal | None:
    """Simple linear projection — clearly a forecast, may return None."""
    if as_of.year != state.year:
        return None
    day_of_year = as_of.timetuple().tm_yday
    if day_of_year <= 0:
        return None
    # Observed net so far
    observed_net = state.eligible_export_kwh - state.observed_import_kwh
    opening = state.opening_balance_kwh or Decimal("0")
    current = opening + observed_net
    # Linear extrapolation to day 365/366
    import calendar

    days_in_year = 366 if calendar.isleap(as_of.year) else 365
    if not state.history_complete and state.opening_date:
        # Only project from observed period; still a forecast
        pass
    scale = Decimal(days_in_year) / Decimal(day_of_year)
    return current * scale
