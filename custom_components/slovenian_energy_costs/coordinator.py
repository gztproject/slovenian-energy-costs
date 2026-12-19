"""Billing coordinator — interval processing and persistence."""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.event import (
    async_track_state_change_event,
    async_track_time_change,
)
from homeassistant.util import dt as dt_util

from .billing.engine import NOTE_NETWORK_RATE_MISSING, BillingEngine, is_bookable
from .billing.net_metering import (
    apply_interval_to_net_metering,
    apply_opening_from_config,
    create_year_state,
)
from .billing.network_power import calculate_monthly_network_power
from .billing.providers import (
    align_interval_end,
    compute_physical_interval,
    make_interval_id,
)
from .billing.vat import apply_vat
from .const import (
    MAX_STORED_ADJUSTMENTS,
    MODEL_NET_METERING,
    MODEL_SOUPORABA_DONOR,
    MONETARY_RESET_DAILY_LIMIT,
    SETTLEMENT_SOUPORABA,
    TIMEZONE,
)
from .models import (
    ComputationQuality,
    MeterBaseline,
    MonthlyPeriodState,
    SettlementInterval,
    SiteConfig,
)
from .repairs import async_update_missing_tariff_issue
from .storage import BillingStore
from .tariffs.calendar import to_local

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover
    from backports.zoneinfo import ZoneInfo  # type: ignore[no-redef]

TZ = ZoneInfo(TIMEZONE)
_LOGGER = logging.getLogger(__name__)


def _to_decimal(value: Any) -> Decimal | None:
    if value is None:
        return None
    text = str(value).strip().lower()
    if text in {"", "unknown", "unavailable", "none"}:
        return None
    try:
        return Decimal(text)
    except (InvalidOperation, ValueError):
        return None


def _entity_kwh(hass: HomeAssistant, entity_id: str | None) -> Decimal | None:
    if not entity_id:
        return None
    state = hass.states.get(entity_id)
    if state is None:
        return None
    value = _to_decimal(state.state)
    if value is None:
        return None
    unit = (state.attributes.get("unit_of_measurement") or "").strip()
    if unit == "Wh":
        return value / Decimal("1000")
    return value


class BillingCoordinator:
    """Orchestrates settlement providers, billing engine, and storage."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry_id: str,
        config: SiteConfig,
        store: BillingStore,
        *,
        souporaba_adapter: Any | None = None,
    ) -> None:
        self.hass = hass
        self.entry_id = entry_id
        self.config = config
        self.store = store
        self.engine = BillingEngine(config)
        self.souporaba_adapter = souporaba_adapter
        self._listeners: list[Callable[[], None]] = []
        self._unsubs: list[Callable[[], None]] = []
        self._current_prices: dict[str, Decimal | None] = {
            "supplier": None,
            "network": None,
            "levies": None,
            "variable": None,
        }
        self._last_status: str = "initializing"
        self._missing_tariff_on: date | None = None
        self.data = store.data

    @property
    def device_name(self) -> str:
        return self.config.site_name

    def add_update_listener(self, listener: Callable[[], None]) -> Callable[[], None]:
        self._listeners.append(listener)

        def _remove() -> None:
            if listener in self._listeners:
                self._listeners.remove(listener)

        return _remove

    def _notify(self) -> None:
        for listener in list(self._listeners):
            try:
                listener()
            except Exception:  # one broken entity must not stop the others
                _LOGGER.exception("Error updating a Slovenian Energy Costs entity")

    async def async_setup(self) -> None:
        await self.store.async_load()
        self.data = self.store.data
        self._ensure_monthly()
        self._ensure_net_metering()
        self._refresh_prices(dt_util.now())
        self._check_tariff_coverage(to_local(dt_util.now()).date())

        # Schedule interval boundary processing
        minutes = list(range(0, 60, self.config.interval_minutes))
        delay = self.config.processing_delay

        async def _on_boundary(now: datetime) -> None:
            # Fire after processing delay via call_later semantics using now
            await self.async_process_due_intervals(now)

        # Track at :00/:15/... plus delay using second-based tracker approximation:
        # listen every minute and process when (minute % interval)==0 and second>=delay
        self._unsubs.append(
            async_track_time_change(
                self.hass, self._handle_time_tick, second=delay
            )
        )

        entities = [
            e
            for e in (
                self.config.grid_import_entity,
                self.config.grid_export_entity,
                self.config.dynamic_price_entity,
                self.config.shared_energy_entity,
            )
            if e
        ]
        if self.config.souporaba_entities:
            entities.extend(self.config.souporaba_entities.values())

        if entities:
            self._unsubs.append(
                async_track_state_change_event(
                    self.hass, entities, self._handle_state_change
                )
            )

        if self.souporaba_adapter is not None:
            await self.souporaba_adapter.async_setup(self._on_souporaba_intervals)

        self._last_status = "ready"
        self._notify()
        _ = minutes
        _ = _on_boundary

    async def async_unload(self) -> None:
        for unsub in self._unsubs:
            unsub()
        self._unsubs.clear()
        if self.souporaba_adapter is not None:
            await self.souporaba_adapter.async_unload()

    @callback
    def _handle_time_tick(self, now: datetime) -> None:
        local = now.astimezone(TZ) if now.tzinfo else now.replace(tzinfo=TZ)
        if local.minute % self.config.interval_minutes != 0:
            return
        self.hass.async_create_task(self.async_process_due_intervals(local))

    @callback
    def _handle_state_change(self, _event: Any) -> None:
        self._refresh_prices(dt_util.now())
        self._notify()
        if self.souporaba_adapter is not None:
            self.hass.async_create_task(self.souporaba_adapter.async_poll())

    async def _on_souporaba_intervals(
        self, intervals: list[SettlementInterval]
    ) -> None:
        self._book_souporaba(intervals)
        await self.store.async_save()
        self._notify()

    def _book_souporaba(self, intervals: list[SettlementInterval]) -> None:
        for interval in intervals:
            if not self._book_interval(interval) and self.souporaba_adapter:
                # Let the adapter offer this interval again on the next poll.
                self.souporaba_adapter.release(interval.interval_id)

    async def async_process_due_intervals(
        self, now: datetime | None = None
    ) -> None:
        now = now or dt_util.now()
        self._refresh_prices(now)

        if self.config.settlement_source == SETTLEMENT_SOUPORABA:
            if self.souporaba_adapter is not None:
                intervals = await self.souporaba_adapter.get_completed_intervals()
                self._book_souporaba(intervals)
        else:
            self._process_physical(now)

        # Roll periods only after booking, so the interval that ends at
        # midnight still lands in the month and year it belongs to.
        today = to_local(now).date()
        self._ensure_monthly(today)
        self._ensure_net_metering(today)
        self._maybe_charge_monthly(today)
        self._check_tariff_coverage(today)
        await self.store.async_save()
        self._notify()

    def _process_physical(self, now: datetime) -> None:
        import_kwh = _entity_kwh(self.hass, self.config.grid_import_entity)
        if import_kwh is None:
            self._last_status = "source_unavailable"
            self.data.billing_data_quality = ComputationQuality.INCOMPLETE.value
            return

        export_kwh = _entity_kwh(self.hass, self.config.grid_export_entity)
        interval_end = align_interval_end(now, self.config.interval_minutes)

        if not self.data.baseline_initialized or self.data.meter_baseline is None:
            start = interval_end - timedelta(minutes=self.config.interval_minutes)
            self.data.meter_baseline = MeterBaseline(
                interval_id=make_interval_id(start),
                timestamp=interval_end,
                import_total_kwh=import_kwh,
                export_total_kwh=export_kwh,
            )
            self.data.baseline_initialized = True
            self._last_status = "baseline_initialized"
            return

        baseline = self.data.meter_baseline
        # Only process if we moved to a new boundary
        if baseline.timestamp >= interval_end:
            return

        interval, is_reset = compute_physical_interval(
            current_import_kwh=import_kwh,
            current_export_kwh=export_kwh,
            baseline=baseline,
            interval_end=interval_end,
            interval_minutes=self.config.interval_minutes,
        )

        start = interval_end - timedelta(minutes=self.config.interval_minutes)
        new_baseline = MeterBaseline(
            interval_id=make_interval_id(start),
            timestamp=interval_end,
            import_total_kwh=import_kwh,
            export_total_kwh=export_kwh,
        )

        if is_reset or interval is None:
            self.data.meter_baseline = new_baseline
            self._last_status = "source_counter_reset"
            self.data.billing_data_quality = ComputationQuality.INCOMPLETE.value
            return

        if not self._book_interval(interval):
            # Keep the old baseline so this energy is billed on the next
            # successful boundary instead of being dropped.
            self._last_status = "booking_failed"
            return

        self.data.meter_baseline = new_baseline
        self._last_status = "ready"

    def _book_interval(self, interval: SettlementInterval) -> bool:
        """Book one interval. Returns False if it could not be calculated."""
        if interval.interval_id in self.data.processed_interval_ids:
            return True

        # An interval belongs to the month and year it started in.
        interval_day = to_local(interval.interval_start).date()
        self._ensure_monthly(interval_day)
        self._ensure_net_metering(interval_day)

        dynamic = None
        if self.config.dynamic_price_entity:
            dynamic = _to_decimal(
                getattr(
                    self.hass.states.get(self.config.dynamic_price_entity),
                    "state",
                    None,
                )
            )

        try:
            result = self.engine.calculate_interval(interval, dynamic_price=dynamic)
        except Exception as err:  # noqa: BLE001 - keep the integration running
            _LOGGER.warning(
                "Could not price interval %s (%s); it will be retried",
                interval.interval_id,
                err,
            )
            self.data.billing_data_quality = ComputationQuality.INCOMPLETE.value
            return False

        if NOTE_NETWORK_RATE_MISSING in result.notes:
            self._missing_tariff_on = to_local(interval.interval_start).date()

        if is_bookable(result):
            self.data.counters.apply_interval(result)
            if self.data.monthly:
                self.data.monthly.supplier_energy_cost += result.supplier_energy_cost
                self.data.monthly.network_energy_cost += result.network_energy_cost
                self.data.monthly.vat += result.vat
                self.data.monthly.other_charges += result.applicable_levies
                self.data.monthly.recompute_invoice()

            models = set(self.config.billing_models)
            if self.data.net_metering is not None and models & {
                MODEL_NET_METERING,
                MODEL_SOUPORABA_DONOR,
            }:
                apply_interval_to_net_metering(
                    self.data.net_metering, interval, config=self.config
                )

        self.data.processed_interval_ids.append(interval.interval_id)
        self.data.last_processed_interval_id = interval.interval_id
        self.data.last_billing_result = result
        self.data.last_reconciliation_status = interval.reconciliation_status
        self.data.billing_data_quality = result.quality.value
        return True

    def _maybe_charge_monthly(self, today: date) -> None:
        """Charge agreed power and the fixed supplier fee once per month.

        Both are charged after the first booked interval of the month. They are
        tracked separately so missing power rates never block the fixed fee.
        """
        monthly = self.data.monthly
        if monthly is None or not self.data.last_processed_interval_id:
            return

        if not monthly.fixed_charged:
            fixed = self.config.fixed_monthly_supplier
            if fixed:
                fixed_vat = apply_vat(fixed, self.config.vat_rate)
                monthly.other_charges += fixed
                monthly.vat += fixed_vat
                self.data.counters.vat_total += fixed_vat
                self.data.counters.invoice_cost_total += fixed + fixed_vat
            monthly.fixed_charged = True

        if not monthly.power_charged:
            amount, _charges, warnings = calculate_monthly_network_power(
                when=today,
                config=self.config,
                registry=self.engine.registry,
            )
            if warnings and amount == 0:
                if any("No network_power" in w for w in warnings):
                    self._missing_tariff_on = today
                monthly.recompute_invoice()
                return  # retried on the next boundary
            vat = apply_vat(amount, self.config.vat_rate)
            monthly.network_power_cost += amount
            monthly.vat += vat
            self.data.counters.network_power_cost_total += amount
            self.data.counters.vat_total += vat
            self.data.counters.invoice_cost_total += amount + vat
            monthly.power_charged = True

        monthly.recompute_invoice()

    def _check_tariff_coverage(self, today: date) -> None:
        """Raise a repair issue while today's network rates are not bundled."""
        if not self.engine.registry.covers("network_energy", today):
            self._missing_tariff_on = today
        elif self._missing_tariff_on is not None and self._missing_tariff_on < today:
            self._missing_tariff_on = None
        async_update_missing_tariff_issue(
            self.hass, self.entry_id, self._missing_tariff_on
        )

    def _ensure_monthly(self, today: date | None = None) -> None:
        """Start a new month when ``today`` is later than the current one.

        Periods only move forward: a late interval from an earlier month is
        booked into the current month rather than wiping it.
        """
        today = today or to_local(dt_util.now()).date()
        monthly = self.data.monthly
        if monthly is None or (today.year, today.month) > (
            monthly.year,
            monthly.month,
        ):
            self.data.monthly = MonthlyPeriodState(
                year=today.year,
                month=today.month,
                # A month the integration rolled into starts a new cycle.
                cycle_started_at=(
                    datetime(today.year, today.month, 1, tzinfo=TZ)
                    if monthly is not None
                    else None
                ),
            )

    def _ensure_net_metering(self, today: date | None = None) -> None:
        """Start a new net-metering year when ``today`` is in a later year."""
        today = today or to_local(dt_util.now()).date()
        models = set(self.config.billing_models)
        if not models & {MODEL_NET_METERING, MODEL_SOUPORABA_DONOR}:
            return
        current = self.data.net_metering
        if current is None or today.year > current.year:
            if current is not None:
                self.data.net_metering_previous = current
            self.data.net_metering = create_year_state(
                today.year,
                self.config,
                # Tracking the previous year means this one is observed from
                # 1 January, starting from zero.
                rolled_over=current is not None and current.year == today.year - 1,
            )
            if current is not None:
                self.data.net_metering.cycle_started_at = datetime(
                    today.year, 1, 1, tzinfo=TZ
                )
        else:
            # Options/config may update opening without recreating the year.
            apply_opening_from_config(current, self.config)

    def _refresh_prices(self, when: datetime) -> None:
        dynamic = None
        if self.config.dynamic_price_entity:
            state = self.hass.states.get(self.config.dynamic_price_entity)
            if state is not None:
                dynamic = _to_decimal(state.state)
        try:
            supplier, network, levies, variable = self.engine.current_variable_price(
                when, dynamic_price=dynamic, include_vat=True
            )
            self._current_prices = {
                "supplier": supplier,
                "network": network,
                "levies": levies,
                "variable": variable,
            }
        except Exception as err:  # noqa: BLE001 - prices are best effort
            _LOGGER.debug("Could not refresh current prices: %s", err)
            self._current_prices = dict.fromkeys(self._current_prices)

    def get_price(self, key: str) -> Decimal | None:
        return self._current_prices.get(key)

    def _monetary_resets_on_day_of(self, now: datetime) -> int:
        count = 0
        for adjustment in self.data.adjustments:
            if not isinstance(adjustment, dict):
                continue
            if adjustment.get("type") != "reset_monetary":
                continue
            try:
                stamp = datetime.fromisoformat(str(adjustment.get("timestamp")))
            except ValueError:
                continue
            if stamp.tzinfo is None:
                stamp = stamp.replace(tzinfo=now.tzinfo)
            if stamp.astimezone(now.tzinfo).date() == now.date():
                count += 1
        return count

    async def async_reset_monetary_counters(self) -> None:
        """Zero EUR cost totals; keep energy counters and processed IDs."""
        now = dt_util.now()
        if self._monetary_resets_on_day_of(now) >= MONETARY_RESET_DAILY_LIMIT:
            raise ServiceValidationError(
                f"Monetary costs were already reset {MONETARY_RESET_DAILY_LIMIT} "
                "times today; try again tomorrow"
            )
        previous = self.data.counters.monetary_snapshot()
        monthly_previous = (
            self.data.monthly.to_dict() if self.data.monthly is not None else None
        )
        self.data.counters.reset_monetary()
        self.data.monetary_reset_at = now
        if self.data.monthly is not None:
            self.data.monthly.reset_monetary()
            self.data.monthly.cycle_started_at = now
        self.data.adjustments.append(
            {
                "type": "reset_monetary",
                "timestamp": now.isoformat(),
                "previous_counters": previous,
                "previous_monthly": monthly_previous,
            }
        )
        del self.data.adjustments[:-MAX_STORED_ADJUSTMENTS]
        self._last_status = "monetary_reset"
        await self.store.async_save()
        self._notify()

    @property
    def status(self) -> str:
        return self._last_status
