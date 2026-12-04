# v2.3.0b2: live grid cost

The second **beta** of 2.3. It adds **live grid cost**: what the grid is costing you right
now and over any recent window, with export credits subtracted. Everything in
[2.2.0](https://github.com/r5e/ha-amber-energy-dashboard/blob/v2.3.0b2/reports/release-notes-v2.2.0.md)
is included.

Requires **Home Assistant 2026.9 or later**. Updating from 2.2.0 or 2.3.0b1 needs no
migration. To try a beta in HACS, turn on "Show beta versions" for this repository.

## Since 2.3.0b1

- **A price sensor you chose yourself** in Sources is no longer judged stale: it pauses
  live grid cost and Today so far only while it is unavailable or not a number. Prices
  found from Amber Express or Amber Electric still pause after 15 minutes without a
  report.
- **Fewer recorder rows:** Grid energy cost and Today's net grid cost (estimated) write
  their state once a minute (just before the minute ends) and when they become available
  or unavailable, instead of at every meter reading. For a meter whose import and export
  both report every 5 s that is 1,440 rows a day per sensor instead of 34,560. The
  totals are still updated at every reading, and each 5-minute statistic still holds its
  own period's cost.

## New: live grid cost

With a **grid meter** (its import on the general channel) and a **live price** (Amber
Express or Amber Electric, found by itself), the site's device gets three sensors:

| Sensor | Entity ID (first site) | Unit |
|---|---|---|
| **Grid cost rate** | `sensor.amber_energy_dashboard_grid_cost_rate` | AUD/h |
| **Grid energy cost** | `sensor.amber_energy_dashboard_grid_energy_cost` | AUD |
| **Today's net grid cost (estimated)** | `sensor.amber_energy_dashboard_today_net_grid_cost_estimated` | AUD |

A further site's sensors start with the site's name instead (for "Beach house",
`sensor.beach_house_grid_energy_cost`). These entity IDs are stable, for dashboards.

- **Grid cost rate:** the cost of the last 5 minutes, per hour. Negative while you earn.
- **Grid energy cost:** a running total of import cost minus export credit, written once
  a minute. Home Assistant keeps its **5-minute and hourly statistics**, so a statistics graph can show
  your grid cost per 5 minutes or per hour (an example is in the
  [README](https://github.com/r5e/ha-amber-energy-dashboard/blob/v2.3.0b2/README.md#live-grid-cost-estimated)).
- **Today's net grid cost (estimated):** today's cost minus today's feed-in credit. Its
  `yesterday_estimate_vs_billed` attribute compares yesterday's figure with Amber's
  billed net once the day is imported.

**How it works.** Every time the meter's import or export counter goes up, the increase
is priced at the live price at that moment: the import at the general price, the export at
the feed-in price (a credit). Import and export in the same hour are each priced as they
happen. A negative feed-in price (you pay to export) makes exporting a cost. The grid
meter's calibration offset is applied, as in Today so far. With an export sensor but no
feed-in price, the export isn't priced (`export_priced: false`); the import still is.

**It is an estimate.** Live prices can differ from Amber's settled prices, and a CT clamp
is least accurate at small loads. It leaves out the daily supply charge, the
subscription, network export charges and the export allowance (the bill estimate has
those). The integration's billed statistics are unchanged and stay the reference.

**Nothing is assumed.** While the meter's sensor or a price is unavailable, or a price
found from Amber Express or Amber Electric hasn't been reported for 15 minutes, the rate
is unavailable and the total pauses (a price sensor you chose yourself is never judged
stale). Energy
that arrives after a gap of up to 15 minutes (a Home Assistant restart included) is
priced at the first price afterwards; after a longer gap it isn't priced and shows in
`unpriced_kwh`. A meter that goes back to zero is ignored.

## Changed: Today so far

Today so far now comes from the same calculation, so it always agrees with live grid
cost. Its sensors, attributes and saved state carry over. Two things differ from 2.2.0:

- Each meter reading is priced at the price of that moment, not the price at the end of
  its 5-minute interval. When prices change only at the start of an interval (as Amber's
  do, apart from a forecast being confirmed during the interval) the figure is the same.
- The gap rules above apply: energy used while the price was briefly unavailable is now
  priced when it returns, and energy after a longer outage (over 15 minutes) is counted
  as unpriced instead of being priced at the first price (or dropped across midnight).

## Known limitations

- The rate is the last 5 minutes' cost as a rate, not an instantaneous figure (grid meters
  have energy sensors, not power sensors).
- A live price sensor you choose yourself in Sources must give the feed-in price positive
  when you are paid (as Amber Express and Amber Electric do).
- The sensors' attributes (such as `paused`) update with the state, once a minute; the
  rate's availability changes at once.
- Live grid cost uses the site's Today so far grid meter only.
