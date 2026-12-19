"""Repairs issues for missing tariff periods and configuration problems."""

from __future__ import annotations

from datetime import date

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir

from .const import DOMAIN

ISSUE_MISSING_NETWORK_TARIFF = "missing_network_tariff"


@callback
def async_update_missing_tariff_issue(
    hass: HomeAssistant, entry_id: str, missing_on: date | None
) -> None:
    """Raise the missing-tariff issue for a site, or clear it once covered."""
    issue_id = f"{ISSUE_MISSING_NETWORK_TARIFF}_{entry_id}"
    if missing_on is None:
        ir.async_delete_issue(hass, DOMAIN, issue_id)
        return
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id,
        is_fixable=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key=ISSUE_MISSING_NETWORK_TARIFF,
        translation_placeholders={"date": missing_on.isoformat()},
    )
