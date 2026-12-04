# Amber Energy Dashboard (unofficial)

A Home Assistant custom integration, installed through HACS, that imports your **actual
metered usage and cost** from Amber Electric into Home Assistant's long-term statistics.
The Energy dashboard then shows what Amber really billed, hour by hour.

This is an unofficial community project. It is not affiliated with or endorsed by
Amber Electric.

> **Version 2.2.** Version 2 replaces the earlier YAML kit (v1) with a proper
> integration: set up in the UI, with no YAML at all. If you use the v1 kit, see the
> **[migration guide](docs/MIGRATION.md)**. The v1 kit itself is kept in
> [`legacy/v1/`](legacy/v1/).

> [!IMPORTANT]
> **Updating from version 2.1 or earlier?** Take a Home Assistant backup first, and read
> [Upgrading from version 2.1](#upgrading-from-version-21): 2.2 changes the integration's
> layout, and there is no downgrade without the backup.

## Why

Home Assistant's core Amber Electric integration provides live and forecast **prices**
only. Two things are not available anywhere in Home Assistant core:
- Amber's metered **usage**, which Amber publishes about a day later;
- the real per-interval **cost** of that usage.

This integration fills that gap. It runs **alongside** the core integration, not instead
of it: keep the core integration (or Amber Express) for live prices.

What you get:
- **Hourly history** of grid import (general and controlled load) and grid export
  (feed-in) energy, with cost and feed-in compensation. It is written as external
  statistics that the Energy dashboard uses directly.
- **Automatic backfill** of everything Amber still holds (about three months), and
  **automatic catch-up** after outages.
- **Revision handling:** estimated days are re-checked, and history is corrected when
  Amber revises them.
- **Controlled load** support, detected from your site's channels.
- **More than one site** on an Amber account, sharing Amber's rate limit.
- **Grid meters and appliances (optional):** your own meters priced at Amber's billed
  rate for every 5-minute interval. A grid meter (a CT clamp on the mains, or an
  inverter's grid meter) is also reconciled with Amber's billed totals and gets a
  calibration offset; an appliance (a smart plug, a circuit, a heat pump) gets
  yesterday's energy and cost, and optionally a solar-aware cost.
- **Today so far (optional):** today's cost and feed-in estimated from your grid meter
  and a live price, until Amber's billed figures arrive.
- **Live grid cost (optional, 2.3):** what the grid is costing you right now and over
  any recent window (export credits subtracted), from the same estimate, with 5-minute
  and hourly statistics for dashboards.
- **Bill estimate (optional):** bill to date, projected bill and the previous bill,
  with your daily charges.
- **Price series (optional):** an hourly price series.
- **Migration** from the v1 YAML kit, with a dry run and undo.

Out of scope: live and forecast prices, and battery or device control.

## Requirements

- **Home Assistant 2026.9 or later**, with the recorder (on by default).
- **HACS**, to install and update the integration. A manual install also works.
- **An Amber Electric API key.** Create one on Amber's developer page:
  <https://app.amber.com.au/developers>, or in the Amber app under Settings > Developer
  mode.

## Installation and setup

**➡️ Follow the [installation guide](docs/INSTALL.md).** It walks through creating the
Amber API key, installing through HACS (as a custom repository), adding the integration,
the settings, and the Energy dashboard, step by step with screenshots.

In short: add `https://github.com/r5e/ha-amber-energy-dashboard` to HACS as a custom
repository of type **Integration**, download **Amber Energy Dashboard (unofficial)**,
restart, then add it under **Settings > Devices & services**. Setup asks for the API key,
the site and a name for it, the metering channels (always taken from Amber; for example
`E1` general, `E2` controlled load, `B1` feed-in) and the schedule (**Automatic** is
recommended). The first run then imports everything Amber still holds, about three months;
after that, each day costs a few API calls.

The integration's entry is your Amber **account**; each **site** is a row under it, with
its own device and settings (the cog next to the entry, or the pencil on the site). Grid
meters and appliances are added with the buttons on the integration's page.

**Manual install:** copy `custom_components/amber_energy_dashboard` into your
`/config/custom_components/`, then restart.

## Upgrading from version 2.1

**Take a Home Assistant backup before you update.** At its first start, 2.2 moves the
integration to a new layout (the entry becomes your Amber account, with the site as a
**Site** under it). Version 2.1 can't read that layout, so the only way back is restoring
the backup. Statistics, entity IDs, settings, the Energy dashboard and a YAML-kit migration
(with its undo) are all kept.

After the update:
- the site is titled **Site …1234** and its device **Amber Energy Dashboard (site)** until
  you use **Rename site** in its settings;
- settings open from the cog (which asks for the site when there are several) or the
  pencil on the site; **Refresh channels** replaces Reconfigure;
- own energy sensors from 2.1 keep working, and a **Repairs** item converts them to a grid
  meter and appliances, keeping their statistics and the reconciliation sensors' entity IDs;
- Repairs items you ignored in 2.1 come back if they still apply.

The [installation guide, section 9](docs/INSTALL.md#9-upgrading-from-version-21) has the
details and the new features to set up.

## What it creates

**Statistics created** (`<site>` is your Amber site ID in lower case, `<ch>` the channel):

| Statistic | Unit | Meaning |
|---|---|---|
| `amber_energy_dashboard:<site>_<ch>_energy` | kWh | Energy per hour, for every channel |
| `amber_energy_dashboard:<site>_<ch>_cost` | AUD | Cost per hour on general and controlled-load channels. Positive means paid |
| `amber_energy_dashboard:<site>_<ch>_compensation` | AUD | Feed-in earnings per hour. **Positive means earned**, as the Energy dashboard expects |
| `amber_energy_dashboard:<site>_net_cost` | AUD | All channels together, in Amber's sign: what you owe |
| `amber_energy_dashboard:<site>_<ch>_cost_incl_fixed` | AUD | Optional (see [Bill estimate](#bill-estimate-optional)): the import cost plus your daily fixed charges |
| `amber_energy_dashboard:<site>_<ch>_compensation_adjusted` | AUD | With the [export allowance](#export-allowance-two-way-network-tariffs): feed-in earnings with the export charge refunded within the free allowance, as on the bill |
| `amber_energy_dashboard:<site>_own_<sensor>_cost` | AUD | Each [grid meter or appliance](#grid-meters-and-appliances) sensor priced at Amber's billed rate |
| `amber_energy_dashboard:<site>_own_<sensor>_cost_solar_aware` | AUD | Optional, per appliance: its [solar-aware cost](#solar-aware-appliance-cost) |

**Energy dashboard** ([guide, section 6](docs/INSTALL.md#6-add-it-to-the-energy-dashboard)):
if the Energy dashboard has no grid connection yet, setup offers **Add to the Energy
dashboard** (on by default), which sets all of this up for you. An existing grid
connection is never changed. Otherwise, under **Settings > Dashboards > Energy**, in the
grid section, set:
- "Grid consumption" to the general channel's energy, with "Use an entity tracking the
  total costs" set to its cost;
- for controlled load, a second grid consumption with its own energy and cost;
- "Return to grid" to the feed-in energy, with "Use an entity tracking the total
  received" set to its compensation.

Two optional statistics can replace the defaults: the **cost including fixed charges**
(from the [bill estimate](#bill-estimate-optional)) for a dashboard cost that matches the
bill, and the **compensation with the export allowance applied** (from the [export
allowance](#export-allowance-two-way-network-tariffs)) on two-way tariffs. The guide's
[table](docs/INSTALL.md#6-add-it-to-the-energy-dashboard) says which to select and when.
The cost including fixed charges already includes a controlled load's cost, so with it,
leave the controlled-load connection's cost empty.

Do **not** use "current price" here: that multiplies usage by a live price, and gives the
approximate figures this integration exists to replace.

**Live grid cost sensors** (2.3, with a grid meter and a live price; see [Live grid
cost](#live-grid-cost-estimated)): **Grid cost rate**, **Grid energy cost** and **Today's
net grid cost (estimated)**. These are estimates with a state class, so Home Assistant
keeps their own 5-minute and hourly statistics (under the entity IDs). They are separate
from the integration's statistics above, which stay the billed figures.

**Display sensors** (these are not statistics, so they never disturb the history):
- import status, last imported date, days behind, and next scheduled run;
- yesterday's energy, cost and compensation per channel;
- with a grid meter and a live price: **Today's cost so far (estimated)** and **Today's
  feed-in so far (estimated)** (see [Today so far](#today-so-far-estimated));
- with the bill estimate: **Bill to date**, **Projected bill**, **Days into billing
  cycle**, **Average cost per day** and **Previous bill estimate**.

**Buttons** on the device: **Run now** (the same as `run_now`) and, under Diagnostic,
**Re-check retention** (the same as `probe_retention`).

**Services:**
- `amber_energy_dashboard.run_now`: run the import now;
- `bill_estimate`: the bill estimate for any billing cycle, with the line breakdown (see
  [Bill estimate](#bill-estimate-optional));
- `probe_retention` (Re-check retention): find Amber's retention boundary again from
  scratch (at most 8 API calls). Normally not needed, because the daily check follows the boundary;
- `import_day`: import one day;
- `backfill`: import a date range; see Recovery-only below;
- `migrate_v1`, `undo_migration` and `delete_legacy_statistics`: see the migration guide.

Every service takes an optional **site** (the site's device). With one site it can be left
out; with several, it says which. The older `config_entry_id` field still works for an
account with one site.

## How importing works

- Amber publishes a day's usage about a day later. Each morning the integration imports
  every complete day it does not have yet.
  - Amber's 5-minute records are grouped into full hours, on Amber's own calendar day
    (00:00 to 24:00 AEST, all year). Daylight saving can never create a duplicated or
    missing hour.
  - A day is written only when it is complete: every interval is present, with no
    duplicates.
  - Every write is read back and checked before the integration records the day as done.
- **If yesterday isn't published by the day's last attempt** (Amber sometimes publishes
  it only in the afternoon), the integration keeps trying every 3 hours until 22:00 (for
  example 16:22 and 19:22), and stops as soon as the day is imported. Days that import
  normally get no extra attempts.
- **After an outage,** the next run catches up on all the missing days. It fetches 7 days
  per API call and stays well inside Amber's rate limit (50 calls per 5 minutes, shared
  with your other Amber tools).
- **Retention:** Amber keeps roughly three months of usage history. The integration finds
  the earliest available date at setup, then checks it daily with 2 API calls. If the date
  moves, it follows it. Days older than that can no longer be fetched, and are skipped.
- **Revisions:** days that contain Amber *estimated* data are re-checked daily for 14 days
  (configurable). If Amber revises them, the history from that day on is rewritten, so
  every later total stays correct.
- **If a day stays empty** while later days have data, it is treated as a gap after 7
  separate days of trying (configurable). It is then skipped, so one missing day cannot
  block everything after it.

## Usage modes

You choose the mode in the site's settings (**Import settings**). The default is **Full**.

- **Full:** imports your Amber usage and cost every day, as described above.
- **Recovery-only:** imports nothing on a schedule. Instead, call
  `amber_energy_dashboard.backfill` with a `start_date` and `end_date` whenever you need a
  range. For example, when your own metering is your main source, you can fill a period
  where it failed.
  - A range that overlaps existing history is rewritten, with every later total
    re-derived.
  - A range after the existing history is appended.
- **Pricing-only:** writes no usage statistics. Usage is still fetched for its prices, to
  drive the cost of grid meters and appliances, and the price series.

**Switching modes never deletes statistics.** Statistics that a mode does not update simply
stop, and resume where they left off when you switch back.

## Grid meters and appliances

If you measure energy yourself, you can price it at the rate Amber actually billed you.
Add each one with **Add grid meter** or **Add appliance** on the integration's page
([guide, section 5](docs/INSTALL.md#adding-a-grid-meter)):

- **Grid meter:** a meter on your main supply, for example a CT clamp or energy monitor
  on the mains feed, or an inverter or battery system's own grid meter (such as a
  Sigenergy system or a Fronius smart meter). An import energy sensor (priced on the
  general channel, or controlled load), and optionally an export energy sensor (priced at
  the feed-in rate).
- **Appliance:** any single energy sensor, for example a smart plug, a CT clamp on one
  circuit, a heat pump's or hot water system's own energy sensor, or an EV charger,
  priced on the general channel (or controlled load).

Each sensor must be an energy sensor with state class `total` or `total_increasing`, and
can be priced by one grid meter or appliance only.

**How the cost is worked out.** Each 5-minute interval of your sensor's energy is
multiplied by Amber's billed price for that interval. The result is summed per hour into
`amber_energy_dashboard:<site>_own_<sensor>_cost` (AUD).
- Export (feed-in) is recorded as **positive earnings**.
- Home Assistant keeps 5-minute data for only about 10 days. Older days are priced from
  hourly energy at the hour's average price, and are marked "lower precision". An option
  can skip them instead.
- History starts from the later of your sensor's first statistics and Amber's retention
  boundary.
- Deleting a grid meter or appliance keeps its statistic.

**Energy dashboard with your own meter (the CT-clamp use case).** In the grid section:
- set "Grid consumption" to **your grid meter's import sensor**;
- under "Use an entity tracking the total costs", pick its **cost statistic**.

The dashboard then shows your own meter's energy, in real time, priced at Amber's real
billed rates (the cost arrives a day later, when Amber publishes it).

**Grid meter sensors.** On the meter's device:
- **Import reconciliation** and **Export reconciliation:** for the most recent day both
  have, your meter's kWh minus Amber's billed kWh (the percentage and both totals are
  attributes). They catch calibration drift or a sensor that stopped reporting.
- **Calibration offset** (with import and export): the mean, over the hours of the last
  14 complete billed days, of Amber's net energy minus the meter's, in watts: the
  correction that makes the meter's totals match the bill. Attributes give the median
  (`median_w`), the spread (`iqr_w`), the hours used and the date range. Only hours where
  the meter's statistics have gaps are left out. Map the **raw, uncorrected** sensors: the
  offset is measured from them, so a sensor already corrected by it would feed the
  correction back.

**Appliance sensors.** **Yesterday energy** and **Yesterday cost** (and **Yesterday
solar-aware cost** with that option). Appliances are not reconciled: one circuit compared
with the whole house's billed total means nothing.

**Own energy sensors from version 2.1** keep working unchanged (same statistics, entity
IDs and reconciliation). A Repairs item offers to convert them: an import and a feed-in
mapping become one grid meter, every other one an appliance, keeping every statistic (see
[Upgrading from version 2.1](#upgrading-from-version-21)).

## Solar-aware appliance cost

With solar panels, the energy an appliance uses during the day partly comes from your
own solar, which costs nothing to import but would otherwise have been exported. Turn on
**Solar-aware cost** for an appliance (when adding it, or with **Reconfigure** on an
existing one) to record a second statistic, **"<name> cost (solar-aware)"**, and a
**Yesterday solar-aware cost** sensor:
- for each 5-minute interval, the share of the house's load covered by solar (from your
  grid meter's import and export and your solar sensor) is the appliance's solar share;
- that part is valued at the interval's **feed-in price** (the income given up by not
  exporting it; with the export allowance, the feed-in price with the network's charge
  refunded while within the allowance), the rest at the import price, as usual.

It needs a solar sensor in the site's **Sources**, a grid meter with import and export,
and an appliance on the general channel. The normal cost statistic doesn't change. With
battery sensors in Sources, battery discharge is reported as its own share
(`battery_kwh`); for now it is valued at the import price (valuing it at the cost of
the energy that charged it is planned for 2.3). The method and its limits are
in the [guide](docs/INSTALL.md#solar-aware-cost).

## Today so far (estimated)

A site's settings have a **Sources** step: a live price for the general and feed-in
channels (found automatically from [Amber Express](https://github.com/hass-energy/amber-express)
or Home Assistant's Amber Electric integration for the same site; you can choose another,
or none), and optional solar (power and/or energy) and battery (charge and discharge)
sensors, used by [solar-aware appliance cost](#solar-aware-appliance-cost). A price
integration set up later (or whose sensors are registered after this one starts) is
picked up by itself within a few minutes.

With a grid meter and a general live price, the site gets **Today's cost so far
(estimated)** and, with an export and a feed-in price, **Today's feed-in so far
(estimated)**: the meter's energy since midnight (NEM time), each reading priced at the
live price of that moment (from 2.3; until then at the price at the end of each 5-minute
interval). They are display estimates, never written into statistics. Once Amber
publishes a day, the attribute `yesterday_estimate_vs_billed` shows that day's estimate
against the bill, and the bill estimate's **Bill to date** gains
`including_today_estimated`. The estimates apply the grid meter's calibration offset
(`raw_estimate` shows them without it). See the
[guide](docs/INSTALL.md#today-so-far).

## Live grid cost (estimated)

From 2.3.0b1. What the grid is costing you **right now**, and over any recent window,
with export credits subtracted. It is worked out from the site's grid meter (the one
Today so far uses) and the live prices, by the same calculation as Today so far, so the
two always agree.

**What it needs:** a [grid meter](#grid-meters-and-appliances) with its import on the
general channel, and a general live price ([Sources](#today-so-far-estimated): Amber
Express or Amber Electric, found by itself). For export credits, the meter also needs an
export sensor and the site a feed-in live price. Without a feed-in price the export is
not priced (`export_priced` is false) and everything still works for the import.

**How it is worked out:** every time the meter's import or export counter goes up, the
increase is priced at the live price **at that moment**: the import at the general price
(a cost), the export at the feed-in price (a credit). A site can import and export in the
same hour; each is priced as it happens, never netted. When the feed-in price is negative
(you pay to export), exporting adds to the cost. The grid meter's calibration offset is
applied as in Today so far. A 60-second tick keeps the offset correction and the rate
moving when the counters are still.

**Once a minute.** The totals are updated at every meter reading, but the three sensors
write their state once a minute (at `hh:mm:59`, so each 5-minute statistic holds its own
period's cost) and when they become available or unavailable (from 2.3.0b2). That keeps
the recorder small: 1,440 rows a day per sensor, even for a meter reporting every few
seconds.

**Failing safe.** Nothing is ever assumed to be zero:
- while a counter or a needed price is unavailable (or not a number), or a price found
  from Amber Express or Amber Electric hasn't been reported for 15 minutes (stale), the
  rate is unavailable and the total pauses (attribute `paused` names the input). A price
  sensor you chose yourself in Sources is never judged stale (from 2.3.0b2);
- energy that arrives after a gap of up to 15 minutes (including a Home Assistant
  restart) is priced at the first price afterwards; after a longer gap it is not priced,
  and is counted in `unpriced_kwh` instead;
- a counter that goes down (a replaced meter, a reloaded integration) is ignored, never
  priced as a negative.

**What it leaves out:** the daily supply charge, the Amber subscription, the network's
export charges and the export allowance adjustment. The [bill estimate](#bill-estimate-optional)
covers those.

**It is an estimate.** Live 5-minute prices can differ from Amber's settled prices (the
bill uses the settled ones), and a CT clamp's error matters most at small loads (the
calibration offset corrects the average, not every moment). The billed figures in the
integration's statistics remain the reference; **Today's net grid cost** compares
yesterday's estimate with the bill (below).

### The sensors (the dashboard contract)

On the site's device. The entity IDs are stable: dashboards and other tools may rely on
them.

| Sensor | Entity ID (first site) | Unit | Class |
|---|---|---|---|
| Grid cost rate | `sensor.amber_energy_dashboard_grid_cost_rate` | AUD/h | measurement |
| Grid energy cost | `sensor.amber_energy_dashboard_grid_energy_cost` | AUD | monetary, total |
| Today's net grid cost (estimated) | `sensor.amber_energy_dashboard_today_net_grid_cost_estimated` | AUD | monetary, total (resets at the start of each NEM day) |

A further site's sensors start with its device's name (the site name) instead, as it was
when the site was added: for a site named "Beach house",
`sensor.beach_house_grid_cost_rate`, `sensor.beach_house_grid_energy_cost` and
`sensor.beach_house_today_net_grid_cost_estimated`. Renaming the site later doesn't
change them.

- **Grid cost rate:** the cost of the last 5 minutes, as a rate per hour (grid meters
  have energy counters, not power, so it is not instantaneous). Negative while you earn.
  Unavailable while an input is. Updated every minute.
- **Grid energy cost:** the running total (import cost minus export credit) since live
  grid cost started. It goes down while you export at a paid price. Restored after a
  restart without a jump. Attributes: the lifetime import and export (`import_kwh`,
  `import_cost`, `export_kwh`, `export_credit`), `unpriced_kwh`, `paused`, `offset_w`,
  `since`, the `meter` and the `inputs`.
- **Today's net grid cost (estimated):** Today so far's cost minus its feed-in credit, on
  the NEM day. `yesterday_estimate_vs_billed` compares yesterday's net with Amber's billed
  net (cost minus compensation) once the day is imported, with the same fields as Today so
  far's comparison (`estimated_corrected`, `error_corrected`, `error_corrected_percent`,
  the `_raw` ones, `billed`, `billed_kwh` as net kWh, `complete`), plus
  `feed_in_estimated`.

### Using the statistics in a chart

Home Assistant keeps **5-minute statistics** for these sensors (for about 10 days, the
recorder's `purge_keep_days`) and **hourly** ones for good. For Grid energy cost, the
statistic's **change** in a period is that period's grid cost: one bar per 5 minutes, or
per hour (the twelve 5-minute changes added up). The total is updated the moment the
meter reports, so each change falls into the 5 minutes the energy was used in.

A bar chart of the last day, one bar per 5 minutes:

```yaml
type: statistics-graph
title: Grid cost per 5 minutes
entities:
  - sensor.amber_energy_dashboard_grid_energy_cost
chart_type: bar
period: 5minute
stat_types:
  - change
days_to_show: 1
```

Use `period: hour` (or `day`) for larger bars. Another program can read the same data
over Home Assistant's WebSocket API:

```json
{"id": 1, "type": "recorder/statistics_during_period",
 "start_time": "2026-12-04T00:00:00Z",
 "statistic_ids": ["sensor.amber_energy_dashboard_grid_energy_cost"],
 "period": "5minute", "types": ["change"]}
```

Each row's `change` is that 5-minute period's cost in AUD (negative when the period
earned more than it cost).

<!-- Screenshot needed: the three sensors on the site's device, and the 5-minute bar
chart above. -->

## Bill estimate (optional)

In the site's settings, under **Bill estimate**, enter your **billing day** (1 to 28, the first day of
the period your bill covers) and, from your Amber bill's charges summary, excluding GST: the
**daily supply charge** (the "Network Daily Supply Charges" rate, which already includes
metering), the **Amber subscription** per day (0 if it is currently free), any **other
daily charges**, and the **GST rate** (10 %). The installation guide shows
[where to find these on your bill](docs/INSTALL.md#finding-these-on-your-bill).
Four sensors then show, for the current cycle (and a fifth the previous cycle):

| Sensor | Meaning |
|---|---|
| Bill to date | Usage cost (Amber's figures, GST included) − export credit + fixed charges × days × (1 + GST). Attributes: each line, the cycle's start and end, and the days the data covers |
| Projected bill | The average daily usage so far × the days in the cycle, plus the fixed charges for the whole cycle |
| Days into billing cycle | Today's day of the cycle |
| Average cost per day | Bill to date ÷ the days it covers |
| Previous bill estimate | The last cycle before the current one: its total, with each line, its dates and `complete` (every day of it imported) as attributes |

- **It runs a day behind:** only complete imported days count, and the attributes say
  which day the data runs to (`data_through`). If you installed the integration part-way
  through a cycle, it covers from your first imported day (`data_from`).
- **Cycle days are Amber's days** (AEST, all year), like your bill. In summer a cycle
  starts at 01:00 local time.
- **One-off charges** (such as card payment fees) are not included.
- Changing the billing day recalculates at once. In Pricing-only mode there is no usage,
  so no estimate.
- The `amber_energy_dashboard.bill_estimate` action returns the estimate for any cycle
  that is still in the integration's day records (give a date in it).
- **Optional statistic, "cost including fixed charges":** the import cost (general and
  controlled load) plus the daily fixed charges (with GST), spread evenly over each day's
  hours. It is built from the integration's own statistics, so it covers the whole history,
  including history the migration copied from the YAML kit, with no API calls. Select it
  in the Energy dashboard instead of the plain cost if you want the dashboard's totals to
  match your bill; it includes a controlled load's cost, so then leave the controlled-load
  connection's cost empty. **Changed charges apply from the day after the last imported
  day**; earlier days keep the charges they had.

Export credits use Amber's billed compensation, or, with the export allowance below, the
compensation with the allowance applied.

An example [bill card](docs/cards/README.md) (button-card based) shows the current cycle
and the previous bill.

## Export allowance (two-way network tariffs)

Some networks charge for exports in a midday window, but only beyond a free allowance that
is applied on the bill. Endeavour Energy's N61 allows 2,920 kWh a year, "calculated on a
daily basis and applied to the billing period": 8 kWh × the days in the billing period,
set against all exports in the solar sponge window (10:00 to 14:00) over the period. Amber's
usage data charges every exported kWh in that window, so the feed-in earnings it shows can
be lower than the bill's (in September 2026, $2.12 against the bill's $5.38).

The integration detects the network and tariff from Amber at setup. For N61 with a billing
day set (see Bill estimate), it is on by default; for other tariffs, turn it on in the
site's settings under **Export allowance** and enter the allowance. It then:
- measures the export charge and the peak reward from your data each day (Amber's rates,
  which can differ from the network's price list), using the tariff period Amber gives for
  each interval;
- writes **adjusted compensation**: your feed-in earnings plus the charge refunded on window
  exports within the allowance. Refunds stop once the period's window export passes the
  allowance. Days older than Amber's history (about three months) are carried unchanged;
- shows **Export allowance used**, **Export allowance remaining** and **Export charge after
  allowance** for the current billing period;
- uses the adjusted earnings in the bill estimate, with the export charge after the
  allowance as its own line.

To use it in the Energy dashboard, select the "compensation (export allowance applied)"
statistic as the grid connection's compensation (**Use an entity tracking the total
received**), instead of the plain compensation. See the guide's
[table](docs/INSTALL.md#6-add-it-to-the-energy-dashboard).

## Price series (optional)

This option writes an hourly price statistic per channel,
`amber_energy_dashboard:<site>_<ch>_price`. It is in AUD/kWh and holds the mean, minimum
and maximum of Amber's billed 5-minute prices, with Amber's sign (feed-in prices are
negative).

It is useful for charts, but an hourly **mean price is not a cost rate**. Your usage is
not spread evenly across the hour, so hourly energy × mean price does not give your bill.
Use the cost statistics for that.

Enabling the option fills the history by fetching Amber's full retention window once
(about 13 API calls for 90 days). After that it shares the daily fetch, at no extra cost.

## Migrating from the YAML kits

If you used the earlier YAML kit, the integration can take over its history and your
Energy dashboard settings. It works with both the published **v1 kit** (`legacy/v1/`) and
the unpublished "advanced" YAML version.

**➡️ Follow the [migration guide](docs/MIGRATION.md).** It covers the backup, the dry
run, running the migration, checking the result, undo, and removing the old kit, with
screenshots. Install the integration and let its first import finish first, and leave the
old kit running until then: the migration needs a few days where both have data, to
compare them.

The rest of this section explains what the migration checks and does, in more detail.

### What the dry run checks

The migration is in the site's settings, **Migrate from the YAML kit**, or the
`amber_energy_dashboard.migrate_v1` action, which is always a dry run unless you set
`dry_run: false` (and `confirm_backup: true`). The dry run changes nothing. It shows:

- **Which kit it found.** It recognises the kit by its entity names and uses the one with
  recent data. If it cannot tell (renamed entities, or two kits both recent), you pick the
  old statistics from lists.
- **Parity:** a comparison of the daily totals over the days both have. The advanced
  version must match exactly (cost within 1 cent a day). The v1 kit must be within
  0.01 kWh a day; its cost was approximate, so cost differences are only reported. If
  they do not match, the migration will not run. Days the kit has no data for (it
  stopped, or paused) are listed as gaps, not differences. If the kit's data doesn't
  overlap the integration's at all (for example it stopped before the integration's
  first day), the old history can't be checked: the dry run explains why, and the
  migration runs only if you tick "I understand the old history can't be checked against
  Amber's data" (the `acknowledge_unverified` option).
- **Implausible rows** in the old statistics:
  - more energy between two rows than 100 kWh per hour between them;
  - more cost between two rows than 500 per hour between them (a real price spike hour
    stays well below this, and a cost that goes down is never flagged, since negative
    prices can do that);
  - an energy total that goes down;
  - a sudden reset.

  One example is the `99999` test value that the v1 README's recorder test suggested
  importing. Each row found is listed, and by default the migration refuses to run. If you
  agree they are corruption, tick "Leave the flagged rows out" (the `exclude_flagged`
  option). The dry run is then repeated without them, and the totals around them are
  re-derived.
- **What will be copied,** and the exact Energy dashboard settings before and after.
- Which automation will be turned off.

### What it does

1. **Copies your older history** (from before the integration's first day) into the new
   statistics. The Energy dashboard then shows one continuous series; the old and new
   totals join with no jump. Where both have data, the integration's own hourly data
   wins.
2. **Switches the Energy dashboard's grid source** to the new statistics: energy, cost and
   compensation. Any "current price" setting is cleared. Your old settings are saved
   first.
3. **Turns off** the kit's daily automation. It is never deleted.
4. **Lists everything else for you to remove by hand,** in the result and in a Repairs
   item: the helpers, scripts, YAML blocks (`rest:`, template sensors, `recorder:
   exclude`) and the `amber_api_key` secret if nothing else uses it. The Repairs item is
   re-checked when Home Assistant starts and after each scheduled import, lists only what
   is still there, and clears itself once everything is gone. The `amber_api_key` secret
   is not checked, since another tool may use it: remove it yourself if nothing does.

If the migration is interrupted, running it again resumes where it stopped.

**The compensation sign fix.** The Energy dashboard expects feed-in compensation to be
**positive when you earn money**. The advanced YAML version stored Amber's own sign,
which is negative when earned, so the dashboard showed earnings as a cost. The migration
flips that history to positive-when-earned. The v1 kit's compensation was created by the
dashboard itself, so it already has the right sign and is copied as it is.

**v1 kit notes.**
- v1 history is **daily totals**, not hourly, and it stays that way.
- The v1 kit had no real cost history. Its cost came from the dashboard's "current price"
  setting, applied to a sensor that never changes, so it recorded nothing. The migration
  detects this ("v1 cost history appears empty; not copied").
- Your new cost history therefore starts with the integration's own data, which covers
  about the last three months, at Amber's billed rates.

**Controlled load:** neither kit had a controlled-load channel. Controlled-load
statistics start with the integration's own data.

### The old statistics, and undo

- **Old statistics are kept** unless you delete them. They are optional to remove, so
  they do not keep the Repairs item open. When you are happy, you can remove them with
  `amber_energy_dashboard.delete_legacy_statistics` (`confirm: true`). After that, undo is
  no longer possible.
- **Undo migration** (in the site's settings, or the `undo_migration` action):
  - restores your saved Energy dashboard settings;
  - turns back on only the automations the migration turned off.
  - The copied older history stays in the new statistics; it is harmless.
- After an undo you can run the migration again.

## Troubleshooting and diagnostics

**The import status sensor** shows what the last run did ("Up to date" only while nothing
is outstanding):

| Status | Meaning |
|---|---|
| Up to date | All complete days are imported |
| Waiting for next run | The last run was up to date, but days have become due since, for example after Home Assistant was off for a while. The next scheduled attempt imports them; "Days behind" shows how many |
| Waiting for Amber data | Yesterday is not published yet. This is normal early in the morning; later attempts retry (in the evening every 3 hours until 22:00) |
| Paused (rate limit budget) / Paused (rate limited) | The shared Amber rate limit was low. The next attempt continues |
| Amber unavailable | Network error or an Amber server error. The next attempt retries |
| Authentication failed | Home Assistant asks you to re-enter the API key (reauthentication) |
| Needs attention | See Repairs |

**Repairs items** (Settings > System > Repairs):

| Item | Meaning and what to do |
|---|---|
| Amber import is behind | The day's last attempt (including the evening retries) still left days missing. It clears itself once caught up |
| Amber usage data is incomplete | A day failed the completeness check on the day's last attempt. Nothing was written; the next attempt fetches it again, and the item clears once the day is complete |
| Amber reports a new metering channel | For example, a newly installed controlled load. Imports stop until you open the site's settings and choose **Refresh channels** to add it |
| Amber import stopped: marker and statistics disagree | The stored progress and the statistics disagree, for example after restoring an old database backup. Nothing is written until this is resolved; download diagnostics and open an issue |
| Amber site no longer visible | The account's API key no longer sees this site (for example it was closed). That site is skipped; the account's other sites keep running. Delete a closed site from its ⋮ menu (its statistics are kept), or re-authenticate with a key that sees it. It clears itself when the key sees the site again |
| Amber import could not be verified | A day was written but did not read back as expected. Progress was not advanced; the next attempt rewrites the day |
| The Energy dashboard isn't using Amber Energy Dashboard | A day after the first import, nothing in the Energy dashboard uses this integration's statistics. **Fix** adds them if there is no grid connection yet, points to the migration if the YAML kit is in use, or explains how to choose them (and lets you dismiss the item). It clears itself once the statistics are in use |
| Convert own energy sensors to grid meters and appliances | After updating from 2.1: converts your own energy sensors, keeping their statistics (see [Upgrading from version 2.1](#upgrading-from-version-21)). You can ignore it and keep them |
| Solar-aware cost for … is waiting | An appliance's solar-aware cost has waited more than 2 days for the site's solar sensor (Sources) or a grid meter with import and export. Add what it names, or turn solar-aware cost off; it clears once the cost is written again |
| Finish removing the YAML kit | After a migration: the old kit items still present, to remove by hand. It is re-checked when Home Assistant starts and after each scheduled import, and clears itself once they are gone. The old statistics do not count; delete them later if you wish |

**Diagnostics.** Open the integration, then the three-dot menu, then **Download
diagnostics**. The file contains:
- the import progress, the per-day status and the last run's summary;
- the retention and revision details;
- the schedule;
- the API call counts and the last rate-limit reading.

Your **API key, your NMI and the names you gave** (the site, grid meters and
appliances) **are redacted**. Your usage figures are personal data, so check the file
before you attach it to an issue.

**HACS shows "icon not available"** for this integration in its own list. That is a
known HACS limitation for custom integrations that ship their brand icon locally (since
Home Assistant 2026.3). The icon shows in Home Assistant itself (Settings > Devices &
services), so nothing needs fixing.

**Debug logging:**
```yaml
logger:
  logs:
    custom_components.amber_energy_dashboard: debug
```

**Common questions** (more in the [installation guide's FAQ](docs/INSTALL.md#8-troubleshooting-and-faq)):
- *Feed-in earnings are lower than the export credit on my bill.* Amber's usage data
  applies your network's export charges to every interval. Some networks give a free
  export allowance instead, for example Endeavour Energy's two-way tariff N61, with
  8 kWh per day free before a midday export charge applies. Your bill applies that
  allowance, but the usage data does not, so the dashboard can show lower feed-in earnings
  than the bill. Turn on the [export allowance](#export-allowance-two-way-network-tariffs)
  to correct for it. Import costs match the bill to the cent.
- *Supply and subscription charges are missing.* Amber's usage data covers usage only.
  The daily supply charge (network and metering) and Amber's subscription are separate
  charges on your
  bill.
- *Today and yesterday are missing.* Amber publishes each day about a day late. Yesterday
  normally appears in the morning.
- *Why does an hour of yesterday's usage appear after midnight?* Amber's days are NEM
  days: 00:00 to 24:00 Australian Eastern Standard Time all year, with no daylight saving.
  During daylight saving, a NEM day runs from 01:00 to 01:00 local time, so its last hour
  shows at 00:00 to 01:00 on the next local day. Daily totals in the Energy dashboard
  therefore shift by an hour in summer; totals over a billing period don't, because the
  bill uses the same NEM days. (In South Australia the same applies, with half-hour
  offsets.)
- *The first days are missing.* Amber only keeps about three months, so anything older
  cannot be fetched. If you used the YAML kit, the migration copies its older history.
- *Why AUD and not cents?* Home Assistant statistics use your currency; the cents Amber
  reports are converted once, when written.

Please report problems at <https://github.com/r5e/ha-amber-energy-dashboard/issues>. Include
the diagnostics file, after checking it.

## Privacy

Your usage history is personal data. It stays in your Home Assistant; this integration
talks only to Amber's API.

## Credits and prior art

This project builds on ideas and lessons from earlier community work:

- [Tmbao/amberelectric-usages](https://github.com/Tmbao/amberelectric-usages): the same
  foundation (external statistics plus a config flow). Its feed-in compensation sign and
  per-channel-identifier keying are adopted here, and its limitations shaped much of this
  design.
- [danVnest/amberelectric-usage](https://github.com/danVnest/amberelectric-usage):
  yesterday's figures as live sensors, which showed the demand for simple "yesterday"
  display sensors.
- [melvanderwal/HA-Amber-Electric-Usage-Charts](https://github.com/melvanderwal/HA-Amber-Electric-Usage-Charts):
  a live cost estimate from your own power sensor times the live price, the approximate
  ancestor of the own-sensor cost feature here.
- [hass-energy/amber-express](https://github.com/hass-energy/amber-express) and
  [nickw444/ha-amberelectric](https://github.com/nickw444/ha-amberelectric): ideas for
  confirmation-aware polling and jittered scheduling.
- [madpilot/hass-amber-electric](https://github.com/madpilot/hass-amber-electric): the
  original Amber component. Its usage sensor was dropped during the merge into Home
  Assistant core, which is the gap this project fills.
- **ha-amber-energy-dashboard v1**: the YAML predecessor of this integration, from this
  same repository. It is preserved in [`legacy/v1/`](legacy/v1/) and is the reference for
  the migration tool.

## Licence

[MIT](LICENSE)
