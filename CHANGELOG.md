# Changelog

## 0.1.0b5

### Fixed
- **2027 readiness.** The bundled tariff calendar and network rates ended on 31 Dec 2026. From 31 Dec 22:00 sensors and interval booking would have crashed, and every interval's energy would have been lost. This release adds:
  - the new 2027 time-block hours (methodology Annex 2, chapter 3);
  - the official 2027 network rates (Uradni list RS 2392/26), including the reduced block-1 power rates for Jan–Feb and Nov–Dec 2027.
- **VAT on supplier energy.** VAT was missing when supplier prices were entered VAT-inclusive. The booked cost was about 18 % low for that part.
- **Fixed monthly fee.** The fee was counted twice in `month_estimated_invoice`. Stored totals are repaired on load.
- **Fixed fee without power rates.** The fee is now charged even when the monthly power charge can't be calculated.
- **Local dates for rates.** Rate lookups use the Ljubljana local date. UTC timestamps near midnight picked the wrong day's rates.

### Changed
- **Missing tariffs degrade instead of crashing.**
  - Supplier energy, levies and VAT are still booked.
  - The network part is marked `incomplete`.
  - A repair issue explains what is missing.
- **Failed intervals are retried.** If an interval can't be priced (for example, the dynamic price entity is unavailable), the meter baseline is kept. The energy is billed at the next successful boundary instead of being dropped.
- **Holidays are computed.** Slovenian public holidays are computed for any year, replacing the hard-coded list for 2025–2027.
- **Tariff tables.** The registry loads every `network_rates_*.json` file. Reduced power rates are dated periods, no longer tied to one year.
