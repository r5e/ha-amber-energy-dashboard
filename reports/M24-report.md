# Milestone 24 report: live grid cost (2.3.0b1)

Branch `feature/v2.3` from `main` (2.2.0). Commits: `9c801a5` (live grid cost, one
tracker), `80e76fe` (docs), `af445a3` (2.3.0b1 manifest, CHANGELOG, release notes), then
this report. CI and tag status: see section 7.

## 1. Checked first (brief section 1)

1. **Does a grid meter map a power sensor?** No. A grid meter sub-entry holds `name`,
   `import_entity_id`, `import_channel` and optionally `export_entity_id` and
   `export_channel`: energy counters only (`config_flow.py` grid meter step, `meters.py`).
   So **Grid cost rate** is the cost accumulated over the last 5 minutes, as a rate
   (brief 3.2's fallback). No power option was added.
2. **How Today so far gets its prices** (`sources.py`): the site's Sources step has
   `live_price_general` and `live_price_feed_in`. A key absent from the options means
   auto-detect: Amber Express first (unique ID `<site>_general_price` /
   `<site>_feed_in_price`), then Amber Electric (`<site>-current-general` /
   `<site>-current-feed_in`), matched by the site ID, disabled entities ignored; a key
   set to none turns it off; a price found after setup is picked up without a reload.
   Units: $/kWh, AUD/kWh, c/kWh, ¢/kWh, $/MWh, AUD/MWh, converted to $/kWh
   (`price_from_state`); other units are refused in the step. **Feed-in sign:** both
   integrations give the feed-in price **positive when you are paid**; Today so far
   multiplies export kWh by it as a credit. A configured sensor is taken the same way.
   **There is no way to invert the sign for a user-chosen sensor.** Not added (brief:
   use Today so far's sign handling); see section 5.
   - Note on the brief's wording: "a positive feed-in price (paying to export)" is
     Amber's API sign. In these Home Assistant sensors paying to export is a **negative**
     feed-in price; the tests and the lab use that, and it comes out as a cost.
3. **Calibration offset and gaps in 2.2.0 Today so far** (`today.py` at `v2.2.0`):
   - At each UTC 5-minute boundary, each side's energy since the previous boundary was
     priced at the last price state before the boundary (the price at the interval's end).
   - Offset: offset (W) × the time since the previous boundary, added to the import when
     the interval's import ≥ its export, else taken from the export; a side driven below
     zero passes the rest to the other (`offset_corrected`). Unknown offset: as measured.
     Raw and corrected totals kept.
   - Gaps: a sensor without a reading at a boundary added nothing then (its energy counted
     at the next reading); energy with no usable price went to `unpriced_kwh` at once (and
     counted in kWh); a reading going down dropped the interval; after a restart the same
     day, all energy used while down was priced at the first interval's price (however
     long); across midnight it was dropped.

Nothing found conflicted with the brief. Where the brief's rules (3.3) change 2.2.0's
gap behaviour, the change is described in section 5 and the CHANGELOG.

## 2. What was built

**One engine** (`today.py`, `TodayTracker`, one per site): Today so far and live grid cost
are computed from the same totals.
- **Event-driven pricing:** a state change of a counter or price evaluates that side; a
  timer at `hh:mm:59` (UTC) evaluates both (the 60-second tick), and the existing 5-minute
  boundary timer evaluates both and closes the interval. Each counter increase since the
  last accepted reading × that side's price at that moment: import cost, export credit.
- **Offset**, unchanged in value: decided per 5-minute interval as in 2.2.0, from the
  interval's priced energy so far. Between boundaries the correction so far is included
  provisionally (`_adjustments`), so the total moves in flat periods; it is committed at
  the boundary. The first boundary after a fresh start only starts the count (as 2.2.0).
- **Failing safe:** a side pauses while its counter is unavailable/not a number/not energy,
  or its price is unavailable or stale (`last_reported` older than 15 min,
  `PRICE_STALE`). Each side records its last good moment (`good_at`); energy within
  15 minutes of it (`GAP_LIMIT`, restarts included) is priced at the first price
  afterwards, after that it goes to `unpriced_kwh` only. A reset moves the baseline,
  unpriced. A baseline taken without a price makes the first energy after it unpriced.
- **Store** (same key, version 1, new fields with defaults): `total`, `lifetime` (per
  side), `interval`, `since`, and per side `good_at`, `price`. A 2.2 state takes its last
  boundary as `good_at` (verified on the lab upgrade).
- **Day handling:** the day rolls at the midnight boundary tick (or at the first change
  after midnight, closing the old day's open interval at its own end); a finished day's
  summary comes from the history.

**Entities** (`sensor.py`, `LiveCostSensor`, on the site's device; follow the dispatcher
signal `amber_energy_dashboard_live_<site key>`, so a tracker rebuilt when a price is found
later keeps the same entities):

| Name | Entity ID (first site) | Unit | Class |
|---|---|---|---|
| Grid cost rate | `sensor.amber_energy_dashboard_grid_cost_rate` | AUD/h | measurement |
| Grid energy cost | `sensor.amber_energy_dashboard_grid_energy_cost` | AUD | monetary / total |
| Today's net grid cost (estimated) | `sensor.amber_energy_dashboard_today_net_grid_cost_estimated` | AUD | monetary / total, `last_reset` = NEM day start |

A further site: the device name's slug instead of `amber_energy_dashboard` (as Today so
far), e.g. `sensor.beach_house_grid_energy_cost`, fixed when created. Unique IDs
`<site>_grid_cost_rate`, `<site>_grid_energy_cost`, `<site>_today_net_grid_cost`.
- Rate: change of the total over the last 5 minutes per hour; unknown before a minute of
  samples; unavailable while any side pauses; written on the ticks and on availability
  changes only.
- Total: written after every change (current at all times); restored from the Store.
- Net: Today so far's corrected cost minus feed-in credit; attribute
  `yesterday_estimate_vs_billed` (`compare_net`, `manager.net_comparison`).
- Without a feed-in price, the export is not priced (`export_priced: false`); import
  works. Removed from the registry when the site can't have a tracker; added in place when
  a price is found later.
- Diagnostics: Today so far's snapshot gains `live` (meter name redacted as before).

**Reconciliation (3.4):** on the net sensor. Billed net = the meter's import channel cost
minus the site's feed-in compensation (net kWh likewise); fields as Today so far's
(`estimated_corrected`, `error_corrected`, `error_corrected_percent`,
`estimated_corrected_kwh`, the `_raw` set, `billed`, `billed_kwh`, `unpriced_kwh`,
`intervals`, `offset_corrected_intervals`, `complete`), plus `feed_in_estimated`.

**Docs:** README "Live grid cost (estimated)" (needs, model, failing safe, what it leaves
out, estimate caveats, the entity ID contract, a 5-minute `statistics-graph` example and
the `recorder/statistics_during_period` call); INSTALL.md "Live grid cost" and updated
Today so far text; DESIGN.md section 24, milestone list, a note on section 17's lesson;
CHANGELOG `[2.3.0b1]`; `reports/release-notes-v2.3.0b1.md`; manifest `2.3.0b1`.
**Screenshots still needed** (marked in README and INSTALL.md): the three sensors on the
device, and the 5-minute bar chart.

## 3. Tests

- Full suite (before the last test was added): **640 passed**, 0 skipped, 508 s; one
  line uncovered (the minute-timer callback), covered by `test_minute_tick` afterwards
  (today.py 100 %). CI on the pushed head runs the whole suite: section 7.
- Ruff check and format: clean.
- New `tests/test_live_cost.py` (24 tests): pricing at the moment (import only, both,
  export only, in one hour with a price per interval, negative general and feed-in
  prices: paying to export is a cost); import-only meter; the rate; units and the feed-in
  sign for Amber Express, Amber Electric, a configured c/kWh and a configured AUD/MWh
  sensor; export without a feed-in price; the offset (known, provisional between
  changes, committed, unknown, negative clipping); price unavailable (waits, rate
  unavailable); a gap over 15 minutes (unpriced, offset not over the gap); a stale price;
  a counter reset; midnight without its tick; the minute tick; **Today so far against
  2.2.0** (a verbatim copy of the 2.2.0 tracker in `tests/reference_today_220.py`, same
  inputs for 2 hours across NEM midnight with a 14 W offset, 24 intervals: every summary
  value equal at every boundary and for the day before it, and the day's history equal);
  `compare_net` fields; the net sensor's comparison; entities (IDs, device, units, state
  classes, `last_reset`, rate written on ticks, unavailable at once); removal without a
  tracker; added when a price is found later (and not twice); a second site's IDs and
  separate trackers; restore after a reload and after restarts of 10 and 20 minutes; and
  **real compiled 5-minute statistics** (recorder, `do_adhoc_statistics`): a change 10 s
  before a boundary lands in its own bucket, and the buckets sum to the total.
- **Existing tests changed** (4, all in `tests/test_sources.py`, each forced by brief 3.3):
  - `test_tracker_prices_each_interval`: a price that goes unavailable now pauses the side
    and the energy is priced when the price returns (2.2.0: unpriced at once).
  - `test_tracker_without_price_samples`: the energy waiting for the first price shows as
    unpriced when the price arrives, not at the earlier tick.
  - `test_tracker_days_history_and_restart` and `test_tracker_offset_corrected`: the
    price is reported again before the restarts, because a price unreported for over 15
    minutes is now stale. Expected values unchanged.

## 4. Lab verification (VM 9102)

- Snapshot `m24-before` (stopped, 2.2.0 state), started; HA 2026.10.0. Installed 2.3.0b1
  over SSH and restarted: the entry loaded without errors; the existing import-only grid
  meter got the three sensors (`export_priced: false`, its offset −14.8 W) and Today so
  far's saved 2.2 state loaded.
- Added grid meter "M24 meter" (stand-in `sensor.m24_grid_import`/`_export`, REST states,
  kWh, total_increasing) through the sub-entry flow, and set Sources to stand-in prices
  `sensor.m24_price_general`/`_feed_in` ($/kWh) and Today so far's meter to it. It has no
  calibration offset (new meter), so the hand calculation is exact.
- Driver (50 min, 05:35–06:25 UTC): prices change 2 s after each boundary and are
  reported every minute; counters step every 20 s; intervals import only, export only,
  both; feed-in −0.03 and −0.02 $/kWh in two intervals (paying to export); an HA restart
  at 06:06:36 UTC (4 posts failed while it was down; the counters kept rising).
- **Hand calculation** from the recorded stand-in states (each counter change × the price
  in effect, waiting while a price was missing): 209 priced changes, 1.8900 kWh import,
  1.3140 kWh export.

| Check | Result |
|---|---|
| Grid energy cost change vs hand | 0.530640 vs 0.530640 AUD (diff 9e-15) |
| 5-minute statistics (`recorder/statistics_during_period`, `5minute`, `change`), 10 buckets | every bucket equal to the hand figure (worst diff 2.1e-14); one negative bucket (05:45, −0.00744, paying to export) |
| Buckets summed vs total change | 0.530640 vs 0.530640 |
| Today's cost change vs hand import cost | 0.572400 vs 0.572400 |
| Today's feed-in change vs hand export credit | 0.041800 vs 0.041760 (4-decimal display rounding) |
| Today's cost − feed-in vs net, at 11 boundaries | within 4e-5 (rounding), except 05:55: 1.77e-3, explained below |
| Rate (47 states) vs hand cost of (T−5 min, T] × 12 | most equal to 4 decimals; max diff 0.033 AUD/h |
| Restart | total 0.31518 before and after (no jump); next change priced at 06:06:50; the 06:05 bucket equals the hand figure |

- The 05:55 difference: that day's feed-in credit was then −0.00177 (exported at a
  negative feed-in price). The display-only "Today's feed-in so far" sensor shows
  |value| < 0.005 as 0.0 (the 2.2 "never −0.00" rule), so cost − feed-in differs from the
  net by that amount. The underlying totals agree.
- The rate differs a little where its window starts at the first sample at or before
  T − 5 min, not exactly at T − 5 min (up to a minute's difference in the window).
- After the restart the rate was unavailable from 06:06:45 to 06:10:10, because the export
  stand-in (a REST state) didn't exist until the driver next posted it (interval 6 was
  import only). The total kept pricing the import meanwhile (pauses are per side). This is
  the intended behaviour.
- Snapshot `m24-lab` taken after the run; 9102 shut down.

## 5. Deviations and points for the planning chat

1. **Today so far changes in two ways** (forced by the brief): pricing at the moment of
   each reading rather than at the interval's end price (equal when prices change only at
   interval starts; a forecast price confirmed mid-interval now prices energy before the
   confirmation at the forecast), and the gap rules (a brief price outage is priced when
   the price returns; downtime over 15 minutes is unpriced; within 15 minutes across
   midnight it is priced on the new day; unpriced energy no longer counts in the day's
   kWh). Values at boundaries are otherwise unchanged (tested against 2.2.0).
2. **Live cost only for the site's Today so far grid meter.** The brief said "a tracker
   per grid meter" and "entities per site": I read it as the site's grid (the one Today so
   far uses). A second grid meter (e.g. an inverter meter) gets none. Decide whether any
   grid meter should have its own set.
3. **Stale applies to prices only.** A counter can be flat for hours legitimately (export
   at night), so only unavailability and downtime count as a counter gap.
4. **A price reported again with the same value** fires no state change, so a stale side
   resumes at the next minute tick (within 60 s), not instantly.
5. **A configured price sensor** must report at least every 15 minutes and give the
   feed-in positive when paid. A constant template price that never re-reports would be
   stale. Options: a longer limit for configured sensors, or a sign/staleness option in
   Sources.
6. **No "−0.00" snapping** on the two statistics sensors (total and net): snapping would
   put a fraction of a cent into the wrong 5-minute bucket near zero. The display may show
   "−A$0.00" briefly at the start of a day. Confirm.
7. **Section 17 lesson** ("never derive a dashboard statistic from a live entity
   state"): this feature does so deliberately, under its own entity IDs; DESIGN.md notes
   the exception.
8. **Recorder load:** the total and the net write a state on every counter change (often
   every few seconds with a CT meter), which is what makes the 5-minute buckets right.
   The rate writes once a minute.
9. **Today so far's display sensors** still update every 5 minutes (no state class), so
   between boundaries they lag the live net; at each boundary they agree.

## 6. Live Amber API calls

None made by me directly; no Amber Express or Amber Electric on the clone (no price
polling). The integration made no import run during the session (last run in October).
Each entry setup validates the key with one `GET /sites`: at most 5 setups on 9102
(boot, the install restart, the grid meter added, Sources saved, the restart test), so at
most 5 calls, between 16:27 and 17:07 local time, outside 07:17–07:27.

## 7. Lab state, CI, tag

- VM 9102: **stopped**, snapshots `m24-before` (2.2.0 state) and `m24-lab` (2.3.0b1, M24
  meter and stand-in sources configured; the stand-ins are REST states, gone after a
  restart). Earlier snapshots kept. No other clones exist. No files left in `/config`
  apart from the installed integration.
- CI on `af445a3` (includes `test_minute_tick`, so the full 641-test suite): Validate with
  hassfest, HACS validation and Tests all **success**.
- Tag: annotated `v2.3.0b1` (tag object `8f3aeae`) on `af445a3`, pushed. No GitHub release
  created.

## 8. Next steps

- Review and decide the points in section 5.
- The screenshots (sensors on the device, the 5-minute chart).
- Production observation: compare `yesterday_estimate_vs_billed` on the net sensor for a
  few days; check the recorder load of the total on a real CT meter.
- Then the next 2.3 milestones: the battery cost basis and the built-in card.
