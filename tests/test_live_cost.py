"""Milestone 24 (2.3.0b1): live grid cost (DESIGN section 24), computed by the same
tracker as Today so far. All data is synthetic."""

from datetime import UTC, datetime, timedelta
import random
from typing import Any
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.history import state_changes_during_period
from homeassistant.components.recorder.statistics import statistics_during_period
from homeassistant.const import CONF_API_KEY
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.components.recorder.common import (
    async_wait_recording_done,
    do_adhoc_statistics,
)
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from custom_components.amber_energy_dashboard import today as today_mod
from custom_components.amber_energy_dashboard.const import DOMAIN
from custom_components.amber_energy_dashboard.sensor import LIVE_SENSORS
from custom_components.amber_energy_dashboard.today import (
    GAP_LIMIT,
    Side,
    TodayTracker,
    compare_net,
    interval_end,
)

from . import reference_today_220 as ref
from .fake_amber import FakeAmber
from .synthetic import SITE_ID
from .test_manager import (  # noqa: F401 - fixtures are used by name
    ENTRY_ID,
    NOW,
    SITE_KEY,
    TODAY,
    YESTERDAY,
    Clock,
    _fast_verify,
    _no_real_timers,
    _preload_store,
    _setup,
    clock,
)
from .test_sites import SITE_2, SITES, _copy_store, _site_data
from .test_sources import (
    B1_CREDIT,
    B1_ENERGY,
    CORE_FEED_IN,
    CORE_GENERAL,
    E1_COST,
    E1_ENERGY,
    EXPORT,
    FEED_IN,
    FIVE,
    GENERAL,
    IMPORT,
    _amber_express,
    _energy,
    _entry,
    _grid_meter,
    _price,
    _register,
    _tick,
    _unregistered_states,
)

RATE = "sensor.amber_energy_dashboard_grid_cost_rate"
TOTAL = "sensor.amber_energy_dashboard_grid_energy_cost"
NET = "sensor.amber_energy_dashboard_today_net_grid_cost_estimated"
MINUTE = timedelta(minutes=1)
SECOND = timedelta(seconds=1)


def _tracker(
    hass: HomeAssistant,
    *,
    export: bool = True,
    offset: list[float | None] | None = None,
    live: list[bool] | None = None,
    export_unpriced: str | None = None,
) -> TodayTracker:
    sides = [Side("import", IMPORT, GENERAL, "E1")]
    if export:
        sides.append(Side("export", EXPORT, FEED_IN, "B1"))
    return TodayTracker(
        hass,
        SITE_KEY,
        sides,
        "Whole house meter",
        lambda: None,
        offset_w=lambda: None if offset is None else offset[0],
        on_live=(lambda _tick: None) if live is None else live.append,
        export_unpriced=export_unpriced,
    )


async def _started(hass: HomeAssistant, freezer: FrozenDateTimeFactory, **kw: Any) -> TodayTracker:
    """A tracker started at NOW with prices 0.30 (general) and 0.05 (feed-in) $/kWh, the
    import at 100 kWh and the export at 50 kWh."""
    freezer.move_to(NOW)
    _price(hass, GENERAL, 0.30)
    _price(hass, FEED_IN, 0.05)
    _energy(hass, IMPORT, 100.0)
    _energy(hass, EXPORT, 50.0)
    tracker = _tracker(hass, **kw)
    await tracker.async_load()
    tracker.async_start()
    await _tick(hass, freezer, tracker, NOW)
    return tracker


async def _at(hass: HomeAssistant, freezer: FrozenDateTimeFactory, at: datetime) -> None:
    freezer.move_to(at)
    await hass.async_block_till_done()


async def _written(hass: HomeAssistant, entry: Any) -> None:
    """Every site's minute tick now: the live sensors write their states (2.3.0b2: on
    the tick and on availability changes only)."""
    for site in entry.runtime_data.sites.values():
        if site.manager.today is not None:
            site.manager.today.async_update(dt_util.utcnow(), tick=True)
    await hass.async_block_till_done()


# --- the cost model ------------------------------------------------------------------------


async def test_each_change_is_priced_at_its_moment(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Each counter increase is priced at the price current when it happens: the import
    at the general price (a cost), the export at the feed-in price (a credit; a negative
    feed-in price, paying to export, makes it a cost). Import only, both, and export only,
    in one hour with a price per interval; the total is current at once, not at the next
    boundary; Today so far's net is the same figure."""
    live: list[bool] = []
    tracker = await _started(hass, freezer, live=live)
    assert tracker.total(NOW) == 0.0

    # Interval 1, import only.
    await _at(hass, freezer, NOW + MINUTE)
    _energy(hass, IMPORT, 100.2)
    assert tracker.total(NOW + MINUTE) == pytest.approx(0.2 * 0.30)
    assert live[-1] is False  # a change, not a tick
    await _at(hass, freezer, NOW + 3 * MINUTE)
    _energy(hass, IMPORT, 100.5)
    assert tracker.total(NOW + 3 * MINUTE) == pytest.approx(0.15)
    await _tick(hass, freezer, tracker, NOW + FIVE)
    assert live[-1] is False  # the boundary: the sensors wrote at hh:mm:59 already

    # Interval 2, both: the new prices arrive just after the boundary.
    await _at(hass, freezer, NOW + FIVE + SECOND)
    _price(hass, GENERAL, 0.40)
    _price(hass, FEED_IN, 0.08)
    await _at(hass, freezer, NOW + 6 * MINUTE)
    _energy(hass, EXPORT, 50.4)
    assert tracker.total(NOW + 6 * MINUTE) == pytest.approx(0.15 - 0.4 * 0.08)
    await _at(hass, freezer, NOW + 7 * MINUTE)
    _energy(hass, IMPORT, 100.6)
    await _tick(hass, freezer, tracker, NOW + 2 * FIVE)
    assert tracker.total(NOW + 2 * FIVE) == pytest.approx(0.15 - 0.032 + 0.04)

    # Interval 3, negative prices: importing earns, exporting costs.
    await _at(hass, freezer, NOW + 2 * FIVE + SECOND)
    _price(hass, GENERAL, -0.02)
    _price(hass, FEED_IN, -0.10)
    await _at(hass, freezer, NOW + 12 * MINUTE)
    _energy(hass, EXPORT, 50.9)
    assert tracker.total(NOW + 12 * MINUTE) == pytest.approx(0.158 + 0.05)
    await _at(hass, freezer, NOW + 13 * MINUTE)
    _energy(hass, IMPORT, 101.6)
    await _tick(hass, freezer, tracker, NOW + 3 * FIVE)

    # Interval 4, export only, paid again.
    await _at(hass, freezer, NOW + 3 * FIVE + SECOND)
    _price(hass, FEED_IN, 0.06)
    await _at(hass, freezer, NOW + 17 * MINUTE)
    _energy(hass, EXPORT, 51.4)
    await _tick(hass, freezer, tracker, NOW + 4 * FIVE)

    _check_four_intervals(tracker, NOW + 4 * FIVE)
    tracker.async_stop()


def _check_four_intervals(tracker: TodayTracker, end: datetime) -> None:
    expected = 0.15 + 0.04 - 0.02 - (0.032 - 0.05 + 0.03)
    assert tracker.total(end) == pytest.approx(expected)
    summary = tracker.summary(end)
    assert summary["import"]["amount"] == pytest.approx(0.17)
    assert summary["import"]["kwh"] == pytest.approx(1.6)
    assert summary["export"]["amount"] == pytest.approx(0.012)
    assert summary["export"]["kwh"] == pytest.approx(1.4)
    assert summary["import"]["intervals"] == summary["export"]["intervals"] == 4
    net = tracker.net_today(end)
    assert net["net"] == pytest.approx(expected)
    assert net["feed_in_credit"] == pytest.approx(0.012)
    live_now = tracker.live(end)
    assert live_now["import_cost"] == pytest.approx(0.17)
    assert live_now["export_credit"] == pytest.approx(0.012)
    assert live_now["export_priced"] is True
    assert live_now["inputs"]["export"] == {"energy": EXPORT, "price": FEED_IN}
    assert live_now["since"] == NOW.isoformat()


async def test_import_only_meter(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    """A meter without an export: the import alone, and the export isn't asked about."""
    tracker = await _started(hass, freezer, export=False)
    await _at(hass, freezer, NOW + MINUTE)
    _energy(hass, IMPORT, 101.0)
    _energy(hass, EXPORT, 60.0)  # not this tracker's
    live = tracker.live(NOW + MINUTE)
    assert live["total"] == pytest.approx(0.30)
    assert (live["export_kwh"], live["export_credit"], live["export_priced"]) == (None,) * 3
    assert tracker.net_today(NOW + MINUTE)["feed_in_credit"] is None
    tracker.async_stop()


async def test_rate(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    """The rate is the cost over the last 5 minutes per hour (negative while earning),
    unknown before a minute of samples."""
    tracker = _tracker(hass)
    assert tracker.rate(NOW) is None  # nothing yet
    tracker = await _started(hass, freezer)
    assert tracker.rate(NOW + 30 * SECOND) is None
    await _at(hass, freezer, NOW + 2 * MINUTE)
    _energy(hass, IMPORT, 100.1)
    assert tracker.rate(NOW + 2 * MINUTE) == pytest.approx(0.03 * 30)  # 0.03 in 2 min
    await _at(hass, freezer, NOW + 7 * MINUTE)
    _energy(hass, EXPORT, 51.0)
    # The window is the 5 minutes since the 2-minute sample: -0.05 over them.
    assert tracker.rate(NOW + 7 * MINUTE) == pytest.approx(-0.05 * 12)
    tracker.async_stop()


async def test_minute_tick(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    """A timer just before each minute ends evaluates every side (the rate and the
    offset keep moving when the counters are still), besides the 5-minute boundary."""
    freezer.move_to(NOW)
    _price(hass, GENERAL, 0.30)
    _energy(hass, IMPORT, 100.0)
    live: list[bool] = []
    tracker = _tracker(hass, export=False, live=live)
    await tracker.async_load()
    with patch.object(today_mod, "async_track_utc_time_change") as timer:
        tracker.async_start()
    minute = next(c for c in timer.call_args_list if c.kwargs == {"second": 59})
    tracker.async_stop()  # no state listener: only the tick sees the change
    freezer.move_to(NOW + 30 * SECOND)
    _energy(hass, IMPORT, 101.0)
    await hass.async_block_till_done()
    assert tracker.total(NOW + 30 * SECOND) == 0.0
    freezer.move_to(NOW + 59 * SECOND)
    minute.args[1](NOW + 59 * SECOND)
    assert tracker.total(NOW + 59 * SECOND) == pytest.approx(0.30)
    assert live[-1] is True


# --- sources: units and the feed-in sign ---------------------------------------------------


@pytest.mark.parametrize(
    ("source", "unit", "general", "feed_in"),
    [
        ("amber_express", "$/kWh", 0.30, 0.05),
        ("amberelectric", "$/kWh", 0.30, 0.05),
        ("configured", "c/kWh", 30, 5),
        ("configured", "AUD/MWh", 300, 50),
    ],
)
async def test_sources_units_and_feed_in_sign(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    clock: Clock,
    hass_storage: dict,
    freezer: FrozenDateTimeFactory,
    source: str,
    unit: str,
    general: float,
    feed_in: float,
) -> None:
    """Every source is converted to $/kWh, and every source's feed-in price is positive
    when paid (Amber Express and Amber Electric give it so; a configured sensor is taken
    the same way): an export lowers the total."""
    freezer.move_to(NOW)
    options: dict[str, Any] = {}
    general_id, feed_in_id = GENERAL, FEED_IN
    if source == "amber_express":
        _amber_express(hass)
    elif source == "amberelectric":
        general_id, feed_in_id = CORE_GENERAL, CORE_FEED_IN
        _register(hass, "amberelectric", f"{SITE_ID}-current-general", CORE_GENERAL)
        _register(hass, "amberelectric", f"{SITE_ID}-current-feed_in", CORE_FEED_IN)
    else:
        general_id, feed_in_id = "sensor.my_general_price", "sensor.my_feed_in_price"
        options = {"live_price_general": general_id, "live_price_feed_in": feed_in_id}
    _price(hass, general_id, general, unit)
    _price(hass, feed_in_id, feed_in, unit)
    entry = await _entry(hass, aioclient_mock, hass_storage, options=options)
    origin = entry.runtime_data.manager.sources.prices["general"].origin
    assert origin == source
    await _at(hass, freezer, NOW + MINUTE)
    _energy(hass, IMPORT, 101.0)
    await _written(hass, entry)
    assert float(hass.states.get(TOTAL).state) == pytest.approx(0.30)
    await _at(hass, freezer, NOW + 2 * MINUTE)
    _energy(hass, EXPORT, 51.0)
    await _written(hass, entry)
    assert float(hass.states.get(TOTAL).state) == pytest.approx(0.25)
    assert float(hass.states.get(NET).state) == pytest.approx(0.25)


async def test_export_without_a_feed_in_price(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    clock: Clock,
    hass_storage: dict,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A meter with an export but no feed-in price: the export is not priced (an
    attribute says so) and the import still is."""
    freezer.move_to(NOW)
    _amber_express(hass, feed_in=False)
    entry = await _entry(hass, aioclient_mock, hass_storage)
    tracker = entry.runtime_data.manager.today
    assert set(tracker.sides) == {"import"}
    await _at(hass, freezer, NOW + MINUTE)
    _energy(hass, IMPORT, 101.0)
    _energy(hass, EXPORT, 52.0)
    await _written(hass, entry)
    total = hass.states.get(TOTAL)
    assert float(total.state) == pytest.approx(0.30)
    assert total.attributes["export_priced"] is False
    assert total.attributes["export_kwh"] is None
    assert hass.states.get(NET).attributes["export_priced"] is False


# --- the calibration offset ----------------------------------------------------------------


async def test_offset_correction(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    """The grid meter's offset times the time goes on the import while the interval
    imports at least as much as it exports, else comes off the export, as Today so far
    does; it keeps moving between changes (the minute tick) and is committed at each
    boundary. Unknown: the energy counts as measured. A side driven below zero passes the
    rest to the other."""
    offset: list[float | None] = [120.0]  # 0.01 kWh per 5 minutes
    tracker = await _started(hass, freezer, offset=offset)

    # Interval 1: importing. 0.5 kWh at once, then a flat period.
    await _at(hass, freezer, NOW + MINUTE)
    _energy(hass, IMPORT, 100.5)
    assert tracker.total(NOW + MINUTE) == pytest.approx((0.5 + 0.002) * 0.30)
    tracker.async_update(NOW + 4 * MINUTE + 59 * SECOND, tick=True)
    flat = tracker.total(NOW + 4 * MINUTE + 59 * SECOND)
    assert flat == pytest.approx((0.5 + 0.01 * 299 / 300) * 0.30)
    await _tick(hass, freezer, tracker, NOW + FIVE)
    assert tracker.total(NOW + FIVE) == pytest.approx(0.51 * 0.30)
    summary = tracker.summary(NOW + FIVE)["import"]
    assert (summary["kwh"], summary["raw_energy_kwh"]) == (pytest.approx(0.51), 0.5)
    assert summary["offset_corrected_intervals"] == 1

    # Interval 2: exporting; the correction comes off the export credit.
    await _at(hass, freezer, NOW + 6 * MINUTE)
    _energy(hass, EXPORT, 50.3)
    await _tick(hass, freezer, tracker, NOW + 2 * FIVE)
    assert tracker.summary(NOW + 2 * FIVE)["export"]["kwh"] == pytest.approx(0.29)
    assert tracker.total(NOW + 2 * FIVE) == pytest.approx(0.153 - 0.29 * 0.05)

    # Interval 3: no known offset.
    offset[0] = None
    await _at(hass, freezer, NOW + 11 * MINUTE)
    _energy(hass, IMPORT, 100.6)
    await _tick(hass, freezer, tracker, NOW + 3 * FIVE)
    assert tracker.summary(NOW + 3 * FIVE)["import"]["kwh"] == pytest.approx(0.61)

    # Interval 4: a large negative offset clips the import at zero; the rest is export.
    offset[0] = -12_000.0  # -1 kWh per 5 minutes
    await _at(hass, freezer, NOW + 16 * MINUTE)
    _price(hass, GENERAL, 0.30)  # both reported again (else stale by now)
    _price(hass, FEED_IN, 0.05)
    _energy(hass, IMPORT, 101.1)
    await _tick(hass, freezer, tracker, NOW + 4 * FIVE)
    summary = tracker.summary(NOW + 4 * FIVE)
    assert summary["import"]["kwh"] == pytest.approx(0.61)
    assert summary["export"]["kwh"] == pytest.approx(0.29 + 0.5)
    assert summary["import"]["raw_energy_kwh"] == pytest.approx(1.1)
    net = tracker.net_today(NOW + 4 * FIVE)["net"]
    assert tracker.total(NOW + 4 * FIVE) == pytest.approx(net)
    tracker.async_stop()


# --- failing safe ----------------------------------------------------------------------------


async def test_price_unavailable_pauses_and_waits(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """A price that is unavailable pauses its side (never priced at zero) and the rate;
    energy used meanwhile is priced at the first price afterwards (within 15 minutes)."""
    tracker = await _started(hass, freezer)
    await _at(hass, freezer, NOW + MINUTE)
    _price(hass, GENERAL, "unavailable")
    assert tracker.paused == {GENERAL: "unavailable"}
    await _at(hass, freezer, NOW + 2 * MINUTE)
    _energy(hass, IMPORT, 101.0)
    assert tracker.total(NOW + 2 * MINUTE) == 0.0
    assert tracker.rate(NOW + 2 * MINUTE) is None
    await _at(hass, freezer, NOW + 11 * MINUTE)
    _price(hass, GENERAL, 0.50)
    assert tracker.paused == {}
    assert tracker.total(NOW + 11 * MINUTE) == pytest.approx(0.50)
    assert tracker.live(NOW + 11 * MINUTE)["unpriced_kwh"] == {"import": 0.0, "export": 0.0}
    tracker.async_stop()


async def test_a_long_gap_is_not_priced(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """A counter unavailable for longer than 15 minutes: the energy since is counted as
    unpriced, not priced; the offset correction doesn't cover the gap either."""
    tracker = await _started(hass, freezer, offset=[120.0])
    await _at(hass, freezer, NOW + MINUTE)
    _energy(hass, IMPORT, "unavailable")
    assert tracker.paused == {IMPORT: "unavailable"}
    await _at(hass, freezer, NOW + MINUTE + GAP_LIMIT + MINUTE)
    _price(hass, GENERAL, 0.30)
    _price(hass, FEED_IN, 0.05)
    _energy(hass, IMPORT, 103.0)
    now = NOW + MINUTE + GAP_LIMIT + MINUTE
    assert tracker.total(now) == 0.0
    live = tracker.live(now)
    assert live["unpriced_kwh"]["import"] == pytest.approx(3.0)
    assert tracker.summary(now)["import"]["unpriced_kwh"] == pytest.approx(3.0)
    assert tracker.summary(now)["import"]["kwh"] == 0.0  # unpriced energy isn't in kWh
    # Priced again from here; the correction starts at the last boundary only.
    await _at(hass, freezer, now + MINUTE)
    _energy(hass, IMPORT, 103.5)
    await _tick(hass, freezer, tracker, interval_end(now) + FIVE)
    assert tracker.summary(interval_end(now) + FIVE)["import"]["kwh"] == pytest.approx(0.51)
    tracker.async_stop()


async def test_a_stale_price_pauses(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    """A price not reported for 15 minutes is stale: its side pauses until it is
    reported again, then the energy since is priced (the gap is within the limit)."""
    tracker = await _started(hass, freezer, export=False)
    tracker.async_update(NOW + 14 * MINUTE, tick=True)
    assert tracker.paused == {}
    await _at(hass, freezer, NOW + 16 * MINUTE)
    _energy(hass, IMPORT, 101.0)
    assert tracker.paused == {GENERAL: "stale"}
    assert tracker.total(NOW + 16 * MINUTE) == 0.0
    await _at(hass, freezer, NOW + 20 * MINUTE)
    _price(hass, GENERAL, 0.30)  # reported again (the same value: no state change)
    tracker.async_update(NOW + 20 * MINUTE, tick=True)  # the minute tick sees it
    assert tracker.paused == {}
    assert tracker.total(NOW + 20 * MINUTE) == pytest.approx(0.30)
    tracker.async_stop()


@pytest.mark.parametrize("source", ["amber_express", "configured"])
async def test_staleness_only_for_detected_prices(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    clock: Clock,
    hass_storage: dict,
    freezer: FrozenDateTimeFactory,
    source: str,
) -> None:
    """2.3.0b2: the 15-minute staleness rule applies to a price detected from Amber
    Express or Amber Electric only. A price sensor the user chose in Sources pauses only
    while it is unavailable or not a number, however long it goes unreported."""
    freezer.move_to(NOW)
    options: dict[str, Any] = {}
    general = GENERAL
    if source == "amber_express":
        _amber_express(hass, feed_in=False)
    else:
        general = "sensor.my_general_price"
        options = {"live_price_general": general, "live_price_feed_in": None}
    _price(hass, general, 0.30)
    entry = await _entry(hass, aioclient_mock, hass_storage, options=options)
    tracker = entry.runtime_data.manager.today
    assert tracker.sides["import"].price_entity == general
    assert tracker.sides["import"].stale_check is (source == "amber_express")

    # 20 minutes unreported (the minute ticks run meanwhile), then a reading.
    await _at(hass, freezer, NOW + 19 * MINUTE + 59 * SECOND)
    await _written(hass, entry)
    await _at(hass, freezer, NOW + 20 * MINUTE)
    _energy(hass, IMPORT, 101.0)
    await _written(hass, entry)
    if source == "amber_express":
        assert tracker.paused == {general: "stale"}
        assert hass.states.get(RATE).state == "unavailable"
        assert float(hass.states.get(TOTAL).state) == 0.0
    else:
        assert tracker.paused == {}
        assert hass.states.get(RATE).state != "unavailable"
        assert float(hass.states.get(TOTAL).state) == pytest.approx(0.30)

    # Unavailable, then not a number: both pause either kind.
    for bad in ("unavailable", "n/a"):
        await _at(hass, freezer, NOW + 21 * MINUTE)
        _price(hass, general, bad)
        await _written(hass, entry)
        assert tracker.paused == {general: "unavailable"}, bad
        assert hass.states.get(RATE).state == "unavailable"


async def test_a_counter_reset_is_ignored(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """A counter that goes down (a meter replaced, an integration reloaded) moves the
    baseline; the step is never priced as a negative."""
    tracker = await _started(hass, freezer)
    await _at(hass, freezer, NOW + MINUTE)
    _energy(hass, IMPORT, 0.5)
    assert tracker.total(NOW + MINUTE) == 0.0
    await _at(hass, freezer, NOW + 2 * MINUTE)
    _energy(hass, IMPORT, 0.7)
    assert tracker.total(NOW + 2 * MINUTE) == pytest.approx(0.2 * 0.30)
    assert tracker.live(NOW + 2 * MINUTE)["unpriced_kwh"]["import"] == 0.0
    tracker.async_stop()


async def test_midnight_without_its_tick(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """A change after NEM midnight before the midnight tick has run: the open interval
    closes at its own end, in the old day, and the change counts on the new day; the
    late tick changes nothing."""
    midnight = datetime(2026, 9, 26, 14, 0, tzinfo=UTC)
    freezer.move_to(midnight - FIVE)
    _price(hass, GENERAL, 0.30)
    _energy(hass, IMPORT, 10.0)
    tracker = _tracker(hass, export=False, offset=[120.0])
    await tracker.async_load()
    tracker.async_start()
    await _tick(hass, freezer, tracker, midnight - FIVE)
    await _at(hass, freezer, midnight - 2 * MINUTE)
    _energy(hass, IMPORT, 11.0)
    await _at(hass, freezer, midnight + SECOND)
    _energy(hass, IMPORT, 11.5)
    old = tracker.history[TODAY.isoformat()]["import"]
    assert (old["kwh"], old["estimate_kwh"]) == (1.0, pytest.approx(1.01))
    assert tracker.summary(midnight + SECOND)["import"]["raw_energy_kwh"] == 0.5
    tracker.async_tick(midnight + 2 * SECOND)
    assert tracker.summary(midnight + 2 * SECOND)["import"]["intervals"] == 0
    assert tracker.history[TODAY.isoformat()]["import"]["intervals"] == 1
    # A day the tracker has nothing for shows nothing.
    assert tracker.summary(midnight + timedelta(days=3))["import"]["kwh"] == 0.0
    tracker.async_stop()


# --- Today so far, unchanged ------------------------------------------------------------------


async def test_today_so_far_matches_2_2_0(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """On the same inputs (prices that change at the start of each interval, counters
    that change every 30 seconds, importing, exporting and both, a calibration offset,
    across NEM midnight), Today so far gives what 2.2.0 gave, at every boundary and in
    the day's history."""
    midnight = datetime(2026, 9, 26, 14, 0, tzinfo=UTC)
    start = midnight - timedelta(hours=1)
    freezer.move_to(start)
    rng = random.Random(24)
    _price(hass, GENERAL, 0.30)
    _price(hass, FEED_IN, 0.05)
    readings = {IMPORT: 100.0, EXPORT: 50.0}
    for entity_id, value in readings.items():
        _energy(hass, entity_id, value)
    with patch.object(ref, "async_track_utc_time_change", return_value=lambda: None):
        old = ref.TodayTracker(
            hass,
            "reference",
            [ref.Side("import", IMPORT, GENERAL, "E1"), ref.Side("export", EXPORT, FEED_IN, "B1")],
            "M",
            lambda: None,
            offset_w=lambda: 14.0,
        )
        new = _tracker(hass, offset=[14.0])
        for tracker in (old, new):
            await tracker.async_load()
            tracker.async_start()
            tracker.async_tick(start)
        await hass.async_block_till_done()
        for k in range(24):
            await _drive_interval(hass, freezer, rng, readings, new, k, start + k * FIVE)
            end = start + (k + 1) * FIVE
            freezer.move_to(end)
            for tracker in (old, new):
                tracker.async_tick(end)
            _assert_same(old, new, end, k)
        for role in ("import", "export"):
            for key, value in old.history[TODAY.isoformat()][role].items():
                if key not in ("reading", "entity_id"):
                    assert new.history[TODAY.isoformat()][role][key] == pytest.approx(value)
        for tracker in (old, new):
            tracker.async_stop()


async def _drive_interval(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    rng: random.Random,
    readings: dict[str, float],
    new: TodayTracker,
    k: int,
    boundary: datetime,
) -> None:
    """Interval k: prices at its start, the counters every 30 s (import, export or both
    by turns), the new tracker's minute ticks."""
    events: list[tuple[datetime, str]] = [(boundary + SECOND, "prices")]
    events += [(boundary + timedelta(seconds=15 + 30 * j), "meter") for j in range(9)]
    events += [(boundary + timedelta(seconds=59 + 60 * m), "tick") for m in range(5)]
    for at, kind in sorted(events):
        freezer.move_to(at)
        if kind == "prices":
            _price(hass, GENERAL, round(rng.uniform(-0.05, 0.6), 4))
            _price(hass, FEED_IN, round(rng.uniform(-0.1, 0.2), 4))
        elif kind == "tick":
            new.async_update(at, tick=True)
        else:
            for entity_id, modes in ((IMPORT, (0, 2)), (EXPORT, (1, 2))):
                if k % 3 in modes:
                    readings[entity_id] += rng.uniform(0, 0.05)
                    _energy(hass, entity_id, readings[entity_id])
        await hass.async_block_till_done()


def _assert_same(old: Any, new: TodayTracker, end: datetime, k: int) -> None:
    """Both trackers' Today so far at the boundary, and for the day just before it."""
    for at in (end, end - SECOND):
        expected, actual = old.summary(at), new.summary(at)
        for role in ("import", "export"):
            for key, value in expected[role].items():
                assert actual[role][key] == pytest.approx(value, abs=1e-4), (k, role, key)
        assert actual["last_interval_end"] == expected["last_interval_end"]


# --- reconciliation ----------------------------------------------------------------------------


def _day(**values: float) -> dict[str, Any]:
    base = {"unpriced_kwh": 0.0, "intervals": 288, "corrected_intervals": 288}
    return base | values


def test_compare_net() -> None:
    """Yesterday's net estimate (cost minus feed-in credit) against Amber's billed net
    (cost minus compensation), with the same fields as Today so far's comparison."""
    billed = {
        "status": "imported",
        "totals": {E1_COST: 2.0, E1_ENERGY: 10.0, B1_CREDIT: 0.5, B1_ENERGY: 5.0},
    }
    history = {
        YESTERDAY.isoformat(): {
            "import": _day(estimate_amount=2.1, amount=2.0, estimate_kwh=10.2, kwh=10.0),
            "export": _day(estimate_amount=0.45, amount=0.5, estimate_kwh=5.1, kwh=5.2),
        },
        TODAY.isoformat(): {"import": _day(estimate_amount=9, amount=9, estimate_kwh=9, kwh=9)},
        (TODAY - timedelta(days=5)).isoformat(): {},
    }
    args = {
        "billed": lambda _: billed,
        "cost_sid": E1_COST,
        "import_sid": E1_ENERGY,
        "compensation_sid": B1_CREDIT,
        "export_sid": B1_ENERGY,
        "before": TODAY,
    }
    result = compare_net(history, **args)
    assert result == {
        "date": YESTERDAY.isoformat(),
        "billed": 1.5,
        "billed_kwh": 5.0,
        "estimated_corrected": 1.65,
        "error_corrected": pytest.approx(0.15),
        "error_corrected_percent": 10.0,
        "estimated_corrected_kwh": 5.1,
        "estimated_raw": 1.5,
        "error_raw": 0.0,
        "error_raw_percent": 0.0,
        "estimated_raw_kwh": 4.8,
        "unpriced_kwh": 0.0,
        "intervals": 288,
        "offset_corrected_intervals": 288,
        "feed_in_estimated": True,
        "complete": True,
    }
    # Without an export side, the estimate is the import alone (and says so).
    only_import = {YESTERDAY.isoformat(): {"import": history[YESTERDAY.isoformat()]["import"]}}
    result = compare_net(only_import, **args)
    assert (result["estimated_corrected"], result["feed_in_estimated"]) == (2.1, False)
    # Billed data without the energy; not imported yet; another day only.
    billed["totals"] = {E1_COST: 2.0}
    assert compare_net(history, **args)["billed_kwh"] is None
    billed["status"] = "waiting"
    assert compare_net(history, **args) is None


async def test_net_sensor_compares_yesterday(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    clock: Clock,
    hass_storage: dict,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Today's net grid cost (estimated) compares yesterday's net with the billed net
    once the day is imported; a meter without an export is compared with the full
    billed net (feed_in_estimated false)."""
    freezer.move_to(NOW)
    _amber_express(hass)
    entry = await _entry(hass, aioclient_mock, hass_storage)
    manager = entry.runtime_data.manager
    manager.today.history[YESTERDAY.isoformat()] = {
        "import": _day(estimate_amount=2.1, amount=2.0, estimate_kwh=10.2, kwh=10.0),
        "export": _day(estimate_amount=0.45, amount=0.5, estimate_kwh=5.1, kwh=5.2),
    }
    await _at(hass, freezer, NOW + MINUTE)
    _energy(hass, IMPORT, 100.1)
    await _written(hass, entry)
    versus = hass.states.get(NET).attributes["yesterday_estimate_vs_billed"]
    assert (versus["billed"], versus["estimated_corrected"]) == (1.5, 1.65)
    snapshot = manager.today_snapshot()
    assert snapshot["live"]["yesterday_net_vs_billed"] == versus
    assert snapshot["live"]["net_today"] == pytest.approx(0.03)

    with patch.object(manager.today, "sides", {"import": manager.today.sides["import"]}):
        # The billed net still includes the site's feed-in compensation.
        assert manager.net_comparison()["billed"] == 1.5
    manager.today = None
    assert manager.net_comparison() is None


# --- the entities -----------------------------------------------------------------------------


async def test_live_entities(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    clock: Clock,
    hass_storage: dict,
    freezer: FrozenDateTimeFactory,
) -> None:
    """The three sensors on the site's device: stable entity IDs, units and state
    classes (statistics), today's net resetting at the NEM day's start; the rate is
    written on the timer ticks, and is unavailable while an input is."""
    freezer.move_to(NOW)
    _amber_express(hass)
    entry = await _entry(hass, aioclient_mock, hass_storage)
    registry = er.async_get(hass)
    for entity_id in (RATE, TOTAL, NET):
        assert registry.async_get(entity_id).device_id == entry.runtime_data.device_id
    total = hass.states.get(TOTAL)
    assert total.attributes["state_class"] == "total"
    assert total.attributes["device_class"] == "monetary"
    assert total.attributes["unit_of_measurement"] == "AUD"
    assert total.attributes["friendly_name"].endswith("Grid energy cost")
    assert total.attributes["meter"] == "Whole house meter"
    assert total.attributes["inputs"]["import"] == {"energy": IMPORT, "price": GENERAL}
    net = hass.states.get(NET)
    assert net.attributes["state_class"] == "total"
    assert net.attributes["last_reset"] == "2026-09-25T14:00:00+00:00"
    assert net.attributes["friendly_name"].endswith("Today's net grid cost (estimated)")
    rate = hass.states.get(RATE)
    assert rate.attributes["state_class"] == "measurement"
    assert rate.attributes["unit_of_measurement"] == "AUD/h"
    assert rate.state == "unknown"  # under a minute of samples

    tracker = entry.runtime_data.manager.today
    await _at(hass, freezer, NOW + 2 * MINUTE)
    _energy(hass, IMPORT, 100.1)
    await hass.async_block_till_done()
    # Written on the minute tick, not on every change (2.3.0b2: recorder load); the
    # tracker's total is current at once.
    assert float(hass.states.get(TOTAL).state) == 0.0
    assert float(hass.states.get(NET).state) == 0.0
    assert hass.states.get(RATE).state == "unknown"
    assert tracker.total(NOW + 2 * MINUTE) == pytest.approx(0.03)
    tracker.async_update(NOW + 2 * MINUTE, tick=True)
    await hass.async_block_till_done()
    assert float(hass.states.get(TOTAL).state) == pytest.approx(0.03)
    assert float(hass.states.get(NET).state) == pytest.approx(0.03)
    assert float(hass.states.get(RATE).state) == pytest.approx(0.9)

    await _at(hass, freezer, NOW + 3 * MINUTE)
    _price(hass, GENERAL, "unavailable")
    await hass.async_block_till_done()
    assert hass.states.get(RATE).state == "unavailable"  # at once
    assert hass.states.get(TOTAL).attributes["paused"] == {}  # until the minute tick
    tracker.async_update(NOW + 3 * MINUTE, tick=True)
    await hass.async_block_till_done()
    assert hass.states.get(TOTAL).attributes["paused"] == {GENERAL: "unavailable"}
    assert float(hass.states.get(TOTAL).state) == pytest.approx(0.03)  # kept

    # Without a tracker (cannot normally happen once added): unavailable.
    entry.runtime_data.manager.today = None
    for description in LIVE_SENSORS:
        entity = hass.data["entity_components"]["sensor"].get_entity(
            f"sensor.amber_energy_dashboard_{description.entity_id_suffix}"
        )
        assert entity.available is False
        assert entity.extra_state_attributes is None
        assert entity.last_reset is None
    entry.runtime_data.manager.today = tracker


async def test_entities_removed_without_a_tracker(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    clock: Clock,
    hass_storage: dict,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A site that can no longer have live grid cost (no grid meter) loses the sensors
    rather than keeping them unavailable; the statistics are Home Assistant's to keep."""
    freezer.move_to(NOW)
    _amber_express(hass)
    registry = er.async_get(hass)
    for description in LIVE_SENSORS:
        registry.async_get_or_create("sensor", DOMAIN, f"{SITE_ID}_{description.key}")
    entry = await _entry(hass, aioclient_mock, hass_storage, subentries=[])
    assert entry.runtime_data.manager.today is None
    for description in LIVE_SENSORS:
        assert (
            registry.async_get_entity_id("sensor", DOMAIN, f"{SITE_ID}_{description.key}") is None
        )


async def test_live_entities_added_when_a_price_is_found(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    clock: Clock,
    hass_storage: dict,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A live price found after setup adds the live sensors too, without a reload; a
    feed-in price found later doesn't add them twice."""
    freezer.move_to(NOW)
    entry = await _entry(hass, aioclient_mock, hass_storage)
    manager = entry.runtime_data.manager
    assert manager.today is None and hass.states.get(TOTAL) is None
    _unregistered_states(hass)
    _register(hass, "amber_express", f"{SITE_ID}_general_price", GENERAL)
    await hass.async_block_till_done()
    _price(hass, GENERAL, 0.30)
    await hass.async_block_till_done()
    assert manager.today is not None
    assert hass.states.get(TOTAL) is not None
    await _at(hass, freezer, NOW + MINUTE)
    _energy(hass, IMPORT, 101.0)
    await _written(hass, entry)
    assert float(hass.states.get(TOTAL).state) == pytest.approx(0.30)

    _register(hass, "amber_express", f"{SITE_ID}_feed_in_price", FEED_IN)
    await hass.async_block_till_done()
    _price(hass, FEED_IN, 0.05)
    await hass.async_block_till_done()
    assert set(manager.today.sides) == {"import", "export"}
    # The same entities follow the new tracker, which carried the total over.
    assert len([s for s in hass.states.async_entity_ids("sensor") if s == TOTAL]) == 1
    await _at(hass, freezer, NOW + 2 * MINUTE)
    _energy(hass, EXPORT, 51.0)
    await _written(hass, entry)
    assert float(hass.states.get(TOTAL).state) == pytest.approx(0.25)


async def test_a_second_sites_entity_ids(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    clock: Clock,
    hass_storage: dict,
    freezer: FrozenDateTimeFactory,
) -> None:
    """The first site's sensors start with amber_energy_dashboard_, a further site's
    with its device's name; each site has its own tracker."""
    freezer.move_to(NOW)
    _price(hass, GENERAL, 0.30)
    _price(hass, "sensor.beach_price", 0.20)
    _energy(hass, IMPORT, 100.0)
    _energy(hass, "sensor.beach_import", 10.0)
    beach_meter = _grid_meter(export=False, sub_id="sub_beach", sensor="sensor.beach_import")
    beach_meter["data"]["site_id"] = SITE_2
    _preload_store(hass_storage, retention_days=2)
    _copy_store(hass_storage, f"{ENTRY_ID}_{SITE_2.lower()}")
    fake = FakeAmber(TODAY - timedelta(days=30), YESTERDAY)
    fake.install(aioclient_mock, SITES)
    fake.install_usage(aioclient_mock, SITE_2)
    entry = MockConfigEntry(
        domain=DOMAIN,
        entry_id=ENTRY_ID,
        unique_id=SITE_ID,
        title="Amber Energy Dashboard",
        version=2,
        minor_version=1,
        data={CONF_API_KEY: "psk_test"},
        subentries_data=[
            _site_data(SITE_ID, "Home", live_price_general=GENERAL),
            _site_data(SITE_2, "Beach house", live_price_general="sensor.beach_price"),
            _grid_meter(export=False),
            beach_meter,
        ],
    )
    entry.add_to_hass(hass)
    with patch(
        "custom_components.amber_energy_dashboard.manager.AmberManager.needs_startup_run",
        new=False,
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    beach = "sensor.beach_house_grid_energy_cost"
    assert hass.states.get(TOTAL) is not None
    assert hass.states.get(beach) is not None
    assert hass.states.get("sensor.beach_house_grid_cost_rate") is not None
    assert hass.states.get("sensor.beach_house_today_net_grid_cost_estimated") is not None
    await _at(hass, freezer, NOW + MINUTE)
    _energy(hass, "sensor.beach_import", 11.0)
    await _written(hass, entry)
    assert float(hass.states.get(beach).state) == pytest.approx(0.20)
    assert float(hass.states.get(TOTAL).state) == 0.0


# --- restarts and statistics ------------------------------------------------------------------


async def test_restored_after_a_restart(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    clock: Clock,
    hass_storage: dict,
    freezer: FrozenDateTimeFactory,
) -> None:
    """The total is restored after a reload or a restart, with no jump; energy used
    while Home Assistant was down is priced at the first price afterwards when the
    downtime is within 15 minutes, and counted as unpriced after a longer one."""
    freezer.move_to(NOW)
    _amber_express(hass)
    entry = await _entry(hass, aioclient_mock, hass_storage)
    await _at(hass, freezer, NOW + MINUTE)
    _energy(hass, IMPORT, 101.0)
    await _written(hass, entry)
    assert float(hass.states.get(TOTAL).state) == pytest.approx(0.30)
    since = hass.states.get(TOTAL).attributes["since"]

    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert float(hass.states.get(TOTAL).state) == pytest.approx(0.30)
    assert hass.states.get(TOTAL).attributes["since"] == since

    # Down for 10 minutes: priced.
    await hass.config_entries.async_unload(entry.entry_id)
    await _at(hass, freezer, NOW + 11 * MINUTE)
    _price(hass, GENERAL, 0.40)
    _price(hass, FEED_IN, 0.05)
    _energy(hass, IMPORT, 102.0)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert float(hass.states.get(TOTAL).state) == pytest.approx(0.70)

    # Down for 20 minutes: not priced.
    await hass.config_entries.async_unload(entry.entry_id)
    await _at(hass, freezer, NOW + 31 * MINUTE)
    _price(hass, GENERAL, 0.40)
    _price(hass, FEED_IN, 0.05)
    _energy(hass, IMPORT, 105.0)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    total = hass.states.get(TOTAL)
    assert float(total.state) == pytest.approx(0.70)
    assert total.attributes["unpriced_kwh"]["import"] == pytest.approx(3.0)


async def _five_minute_changes(
    hass: HomeAssistant, entity_id: str, start: datetime, end: datetime
) -> dict[datetime, float]:
    rows = await get_instance(hass).async_add_executor_job(
        statistics_during_period, hass, start, end, {entity_id}, "5minute", None, {"change"}
    )
    return {
        datetime.fromtimestamp(row["start"], UTC): row["change"] for row in rows.get(entity_id, [])
    }


async def test_five_minute_statistics_follow_the_changes(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    clock: Clock,
    hass_storage: dict,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Home Assistant builds the 5-minute statistics from the state in each period. The
    states are written on the minute tick (hh:mm:59) only (2.3.0b2: recorder load), so a
    counter updating every 5 s gives one state row a minute instead of twelve; each
    bucket still holds exactly that period's cost (the tick writes before the minute
    ends, so a change 2 s before a boundary stays in its period), with prices
    changing just after the boundaries, and the buckets add up to the total's change."""
    freezer.move_to(NOW - 4 * MINUTE)
    _amber_express(hass)
    entry = await _entry(hass, aioclient_mock, hass_storage)
    tracker = entry.runtime_data.manager.today
    prices = {  # just after a boundary: the new prices
        NOW + FIVE + 2 * SECOND: {GENERAL: 0.40},
        NOW + 2 * FIVE + 2 * SECOND: {GENERAL: 0.20, FEED_IN: -0.02},
    }
    price = {GENERAL: 0.30, FEED_IN: 0.05}
    counter = {IMPORT: 100.0, EXPORT: 50.0}
    hand: dict[datetime, float] = {}
    changes = 0
    at = NOW - 3 * MINUTE
    while at < NOW + 3 * FIVE:
        await _at(hass, freezer, at)
        if at.second == 0 and at.minute % 5 == 0:
            await _tick(hass, freezer, tracker, at)
        for entity_id, value in prices.get(at, {}).items():
            _price(hass, entity_id, value)
            price[entity_id] = value
        if at.second % 5 == 3:  # every 5 s; the last 2 s before each boundary
            step = {IMPORT: 0.01} if at < NOW + FIVE else {IMPORT: 0.01, EXPORT: 0.004}
            for entity_id, kwh in step.items():
                counter[entity_id] = round(counter[entity_id] + kwh, 6)
                _energy(hass, entity_id, counter[entity_id])
                cost = kwh * (price[GENERAL] if entity_id == IMPORT else -price[FEED_IN])
                bucket = at - timedelta(minutes=at.minute % 5, seconds=at.second)
                hand[bucket] = hand.get(bucket, 0.0) + cost
            changes += 1
            await hass.async_block_till_done()
        if at.second == 59:
            tracker.async_update(at, tick=True)
            await hass.async_block_till_done()
        at += SECOND
    assert tracker.total(at) == pytest.approx(sum(hand.values()))
    await _at(hass, freezer, NOW + 3 * FIVE + 30 * SECOND)
    await async_wait_recording_done(hass)
    for period in (NOW - FIVE, NOW, NOW + FIVE, NOW + 2 * FIVE):
        do_adhoc_statistics(hass, start=period, period="5minute")
        await async_wait_recording_done(hass)
    buckets = await _five_minute_changes(hass, TOTAL, NOW - FIVE, NOW + 3 * FIVE)
    assert set(buckets) == set(hand)
    for start, cost in hand.items():
        assert buckets[start] == pytest.approx(cost, abs=1e-9), start
    assert sum(buckets.values()) == pytest.approx(float(hass.states.get(TOTAL).state))

    # One state row a minute: 18 minutes, 216 counter changes.
    assert changes == 18 * 12
    for entity_id in (TOTAL, NET):
        rows = await _state_rows(hass, entity_id, NOW - 3 * MINUTE, at)
        assert len(rows) == 18, entity_id
        assert all(row.last_updated.second == 59 for row in rows)


async def _state_rows(
    hass: HomeAssistant, entity_id: str, start: datetime, end: datetime
) -> list[Any]:
    """The entity's states recorded in (start, end): the one in effect at start is left out
    (it is returned with last_updated = start)."""
    states = await get_instance(hass).async_add_executor_job(
        state_changes_during_period, hass, start, end, entity_id
    )
    return [state for state in states.get(entity_id, []) if state.last_updated > start]
