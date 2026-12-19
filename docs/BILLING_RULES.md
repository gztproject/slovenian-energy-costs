# Billing rules and regulatory sources

This integration produces **estimated** settlements. Official invoices from your supplier / DSO remain authoritative.

## Network energy (omrežnina za energijo)

| Item | Value |
|------|--------|
| Base | Physical grid import (kWh) |
| Rate | Combined transmission + distribution by user category and time block |
| Source 2026 | [ANJP239](https://pisrs.si/pregledPredpisa?id=ANJP239) / [URO tariff tables](https://www.uro.si/documents/d/guest/tp_od_1_3_2026_do_31_12_2026) |
| Source 2027 | [Uradni list RS 2392/26](https://pisrs.si/pregledPredpisa?sop=2026-01-3052) / [AGEN tariff tables 2027](https://www.agen-rs.si/documents/10926/32579/Tarifne+postavke+omre%C5%BEnine+za+leto+2027/ada22691-c550-4c47-9f34-4ea1c1032773) |
| Effective | 2026-03-01 … 2027-12-31 |
| Time blocks | New hours from 2027-01-01 (methodology Annex 2, ch. 3, Uradni list RS 76/25) |
| Souporaba | Does **not** reduce network-billable kWh |

## Network power (dogovorjena obračunska moč)

| Item | Value |
|------|--------|
| Base | Configured agreed power per block (kW) |
| Rate | EUR/kW/month from the bundled tariff tables |
| Special | Block 1 uses **reduced** transitional tariffs: 70 % Nov 2026–Feb 2027, 90 % Nov–Dec 2027 (80 %/90 % without 15-min metering) |
| Source | Methodology Article 56.b; tariff act UL RS 2392/26, Articles 2 and 3 |

## Excess power (presežna moč)

| Item | Value |
|------|--------|
| Status | **Partial** — requires 15-min average power and an explicitly configured rate |
| Method | `P_avg = interval_kWh / 0.25h`; excess = max(0, P_avg − agreed) |
| Note | Instantaneous peak power is not used |

## Supplier commodity

| Mode | Rule |
|------|------|
| ET | Single €/kWh |
| VT/MT | Independent of network blocks; default 06:00–22:00 workdays = VT; weekends/holidays = MT |
| Dynamic | Home Assistant price entity + optional markup/discount |
| VAT | Never applied twice when prices are VAT-inclusive |

## Levies

Configurable per-kWh charges (trošarina, OVE/SPTE) applied to **physical import**. Defaults are illustrative — set from your invoice.

## Souporaba (receiver)

| Quantity | Owner | Financial use |
|----------|-------|---------------|
| `billable_energy` | Souporaba | Supplier energy charge |
| `receiver_import` | Souporaba / meter | Network + levies |
| `used_shared` | Souporaba | Savings estimate |
| `unused_shared` | Souporaba | Opportunity cost (not invoiced) |

## Annual net metering (donor)

```
eligible_export = physical_export − allocated_shared_energy
balance = opening + eligible_export − physical_import
```

Unused allocation is still deducted from the donor. Incomplete history is marked explicitly.

**Settlement year.** The balance runs per calendar year.
- An opening balance belongs to the year of its date. An undated opening belongs to the year it was first entered for.
- If the integration was running when a year started, the new year opens at 0 kWh and its history is complete. The closed year is kept in storage as the previous year.
- An interval belongs to the month and year it started in, so the 23:45–24:00 interval of 31 December is booked into December and the old year.
- Monthly and net-metering sensors report `last_reset` from the first cycle that starts after upgrading to 0.1.0b6, so Home Assistant statistics treat each reset as a new cycle instead of a negative value. The money totals report the time of the last `reset_monetary_costs` call.

## Energy dashboard cost sensor vs invoice sensor

| Sensor | Includes |
|--------|----------|
| `grid_variable_cost_total` | Supplier energy + network energy + per-kWh levies + VAT on those |
| `invoice_cost_total` | Above + network power + fixed monthly charges |
