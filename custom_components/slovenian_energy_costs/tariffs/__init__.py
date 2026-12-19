"""Tariff calendar and rate registry."""

from .calendar import TariffCalendar, _load_schedules, get_tariff_block
from .rate_registry import RateRegistry, get_default_registry
from .supplier_rates import SupplierPriceResolver


def preload_tariff_data() -> None:
    """Read the bundled JSON tables into memory.

    Run this in an executor during setup so the event loop never does file I/O.
    """
    _load_schedules()
    get_default_registry()


__all__ = [
    "RateRegistry",
    "SupplierPriceResolver",
    "TariffCalendar",
    "get_default_registry",
    "get_tariff_block",
    "preload_tariff_data",
]
