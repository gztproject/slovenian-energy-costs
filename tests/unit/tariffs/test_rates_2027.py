"""Bundled 2027 network tariff table (Uradni list RS 2392/26)."""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from custom_components.slovenian_energy_costs.billing.network_power import (
    calculate_monthly_network_power,
)
from custom_components.slovenian_energy_costs.models import SiteConfig
from custom_components.slovenian_energy_costs.tariffs.network_rates import (
    get_network_energy_rate,
    get_network_power_rate,
)
from custom_components.slovenian_energy_costs.tariffs.rate_registry import (
    MissingTariffError,
    get_default_registry,
)

DATA = (
    Path(__file__).resolve().parents[3]
    / "custom_components/slovenian_energy_costs/tariffs/data/network_rates_2027.json"
)
PAYLOAD = json.loads(DATA.read_text(encoding="utf-8"))


def test_every_combined_cell_is_transmission_plus_distribution() -> None:
    """Guards against transcription errors: the act publishes both parts."""
    cells = 0
    for group, blocks in PAYLOAD["combined"].items():
        for block, cell in blocks.items():
            for kind in ("power", "energy"):
                total = Decimal(cell[kind])
                parts = Decimal(cell["transmission"][kind]) + Decimal(
                    cell["distribution"][kind]
                )
                assert total == parts, (group, block, kind)
                cells += 1
    assert cells == 50


@pytest.mark.parametrize(
    ("block", "power", "energy"),
    [
        (1, "3.23942", "0.02174"),
        (2, "1.86803", "0.02114"),
        (3, "0.68853", "0.01969"),
        (4, "0.17385", "0.01626"),
        (5, "0.00544", "0.01886"),
    ],
)
def test_household_group_0_rates(block: int, power: str, energy: str) -> None:
    when = date(2027, 6, 1)
    assert get_network_power_rate(
        when, customer_category="0", network_block=block
    ).value == Decimal(power)
    assert get_network_energy_rate(
        when, customer_category="0", network_block=block
    ).value == Decimal(energy)


@pytest.mark.parametrize(
    ("when", "rate"),
    [
        (date(2026, 12, 15), "2.67611"),  # 70 % (2026 table)
        (date(2027, 1, 1), "2.26759"),  # 70 %, 2. člen
        (date(2027, 2, 28), "2.26759"),
        (date(2027, 3, 1), "3.23942"),  # full rate
        (date(2027, 10, 31), "3.23942"),
        (date(2027, 11, 1), "2.91547"),  # 90 %, 3. člen
        (date(2027, 12, 31), "2.91547"),
    ],
)
def test_block_1_transitional_power(when: date, rate: str) -> None:
    found = get_network_power_rate(when, customer_category="0", network_block=1)
    assert found.value == Decimal(rate)


def test_reduction_only_applies_to_block_1() -> None:
    rate = get_network_power_rate(
        date(2027, 1, 15), customer_category="0", network_block=2
    )
    assert rate.value == Decimal("1.86803")
    assert rate.rate_type == "network_power"


@pytest.mark.parametrize(
    ("when", "rate"),
    [(date(2027, 1, 15), "2.05478"), (date(2027, 6, 15), "2.56848"),
     (date(2027, 11, 15), "2.31164")],
)
def test_no_15min_flat_power(when: date, rate: str) -> None:
    config = SiteConfig(
        site_name="F",
        site_role="consumer",
        customer_category="0",
        has_15min_measurement=False,
        agreed_power={1: Decimal("1")},
    )
    amount, charges, warnings = calculate_monthly_network_power(
        when=when, config=config
    )
    assert warnings == []
    assert charges[0].rate == Decimal(rate)
    assert amount == Decimal(rate)


def test_versions_and_coverage() -> None:
    registry = get_default_registry()
    assert registry.version_for(date(2026, 12, 31)) == "ANJP239-2026"
    assert registry.version_for(date(2027, 1, 1)) == "TP2027-UL2392-26"
    assert registry.version_for(date(2028, 1, 1)) == "none"
    assert registry.covers("network_energy", date(2027, 12, 31))
    assert not registry.covers("network_energy", date(2028, 1, 1))
    with pytest.raises(MissingTariffError):
        get_network_energy_rate(
            date(2028, 1, 1), customer_category="0", network_block=1
        )
