"""Live grid cost and Today so far (DESIGN sections 22 and 24): one tracker per site,
reading the site's grid meter (Today so far's) and the live prices. Never written into
the integration's own statistics; the live grid cost sensors have a state class, so Home
Assistant compiles theirs (2.3).

**Moment by moment** (2.3.0b1): whenever the meter's import or export counter changes
(or a price changes, or the 60-second tick runs), each side's increase since the last
accepted reading is priced at that side's live price at that moment: the import at the
general price (a cost), the export at the feed-in price (a credit: both Amber Express and
Amber Electric give the feed-in price positive when you are paid, so a negative feed-in
price makes exporting cost money). The running total (import cost minus export credit)
is current at all times; the statistics sensors write it on the minute tick (2.3.0b2), so
Home Assistant's 5-minute statistics put each minute's cost in the right bucket.

**Failing safe:**

- A side pauses while its counter is unavailable (or not a number, or not energy) or its
  price is unavailable or **stale** (not reported for 15 minutes; detected Amber Express
  and Amber Electric prices only, 2.3.0b2: a price sensor the user chose may legitimately
  stay unreported). Its last accepted reading is kept; nothing is assumed.
- When it resumes within 15 minutes of its last good moment (including a restart of
  Home Assistant), the energy since is priced at the first price afterwards. After a
  longer gap the energy is not priced: it is counted as ``unpriced_kwh``.
- A counter that goes down (a reset, a replaced meter) moves the baseline; the step is
  never priced.

**Calibration offset** (2.2.0, unchanged in value): the grid meter's offset (W) times the
time is added to the import while the 5-minute interval imports at least as much as it
exports, else taken from the export (``offset_corrected``), decided per 5-minute
interval (UTC boundaries) as in 2.2.0. Between boundaries the open interval's correction
so far is included provisionally (so the total keeps moving during flat periods); at each
boundary it is committed. Without a known offset, the energy counts as measured.

**Today so far** reads the same totals: each side's day totals (raw and offset-corrected)
on NEM days, with a 14-day history for the comparison with the billed day.

The state is kept in a small Store of its own (saved at most every 30 s, and when Home
Assistant stops).
"""

from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
import math
from typing import Any, Final

from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN, UnitOfEnergy
from homeassistant.core import CALLBACK_TYPE, Event, EventStateChangedData, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import async_track_state_change_event, async_track_utc_time_change
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_conversion import EnergyConverter

from .const import DOMAIN, NEM_TZ, ROLE_EXPORT, ROLE_IMPORT
from .importer import nem_day_start
from .sources import price_from_state

INTERVAL: Final = timedelta(minutes=5)
INTERVALS_PER_DAY: Final = 288
HISTORY_DAYS: Final = 14
SAVE_DELAY: Final = 30
STORE_VERSION: Final = 1
GAP_LIMIT: Final = timedelta(minutes=15)
"""Energy after a pause up to this long is priced at the first price afterwards; after a
longer one it is not priced."""
PRICE_STALE: Final = timedelta(minutes=15)
"""A detected price not reported for longer than this is stale (Amber Express and Amber
Electric report every minute or so)."""
RATE_WINDOW: Final = timedelta(minutes=5)
RATE_MIN_SPAN: Final = timedelta(minutes=1)
UNAVAILABLE: Final = "unavailable"
STALE: Final = "stale"


def store_key(site_key: str) -> str:
    """The tracker's Store, next to the site's."""
    return f"{DOMAIN}.{site_key}_today"


def live_signal(site_key: str) -> str:
    """The dispatcher signal the site's tracker sends after every change (with True
    for a timer tick); the live grid cost sensors follow it."""
    return f"{DOMAIN}_live_{site_key}"


def interval_end(moment: datetime) -> datetime:
    """The interval boundary at or before ``moment`` (UTC)."""
    moment = moment.astimezone(UTC)
    return moment.replace(minute=moment.minute - moment.minute % 5, second=0, microsecond=0)


def nem_date(moment: datetime) -> date:
    """The NEM day ``moment`` falls in."""
    return moment.astimezone(NEM_TZ).date()


@dataclass(frozen=True, slots=True)
class Side:
    """One side of the grid meter: its energy sensor and the live price it is priced at."""

    role: str
    """import or export."""
    energy_entity: str
    price_entity: str
    channel: str
    """The Amber channel it is billed on (its identifier), for the comparison."""
    stale_check: bool = True
    """Pause when the price hasn't been reported for ``PRICE_STALE``: for a price detected
    from Amber Express or Amber Electric (which report every minute or so). A price
    sensor the user chose pauses only when unavailable or not a number."""


_TOTALS: Final = (
    "kwh",
    "amount",
    "unpriced_kwh",
    "intervals",
    "estimate_kwh",
    "estimate_amount",
    "corrected_intervals",
)
"""Each side's day totals. kwh and amount are raw (as measured, priced energy only);
estimate_kwh and estimate_amount have the calibration offset applied in the
corrected_intervals that had one (raw in the others)."""
_LIVE: Final = ("reading", "entity_id", "good_at", "price")
"""Each side's live state (not part of a day's totals)."""


def _empty_side(entity_id: str | None = None) -> dict[str, Any]:
    return {
        "kwh": 0.0,
        "amount": 0.0,
        "unpriced_kwh": 0.0,
        "intervals": 0,
        "estimate_kwh": 0.0,
        "estimate_amount": 0.0,
        "corrected_intervals": 0,
        "reading": None,
        "entity_id": entity_id,
        "good_at": None,
        "price": None,
    }


def _empty_lifetime() -> dict[str, float]:
    return {"kwh": 0.0, "amount": 0.0, "unpriced_kwh": 0.0}


def upgraded(record: Mapping[str, Any]) -> dict[str, Any]:
    """A side's totals as saved by 2.2.0rc1 or earlier, with the estimate. Those kept the
    offset-corrected totals of only the intervals that had an offset (none before
    2.2.0b3): the other intervals are added at the raw rate, in proportion."""
    result = {k: v for k, v in record.items() if k not in ("corrected_kwh", "corrected_amount")}
    if "estimate_amount" in record:
        return result
    intervals = record.get("intervals", 0)
    corrected = min(record.get("corrected_intervals", 0), intervals)
    rest = (intervals - corrected) / intervals if intervals else 1.0
    for total, raw in (("estimate_kwh", "kwh"), ("estimate_amount", "amount")):
        part = record.get(f"corrected_{raw}", 0.0) if corrected else 0.0
        result[total] = part + record.get(raw, 0.0) * rest
    result["corrected_intervals"] = corrected
    return result


def offset_corrected(deltas: Mapping[str, float], correction: float) -> dict[str, float]:
    """Each side's energy with ``correction`` (kWh, the calibration offset over the
    interval) applied: added to the import when it is at least the export, else taken
    from the export. A side that would go below zero passes the rest to the other side
    (when that side has a reading), so the net always changes by exactly the correction."""
    imp, exp = deltas.get("import"), deltas.get("export")
    if exp is None:
        return {} if imp is None else {"import": max(imp + correction, 0.0)}
    if imp is None:
        return {"export": max(exp - correction, 0.0)}
    if imp >= exp:
        imp += correction
    else:
        exp -= correction
    if imp < 0:
        exp, imp = exp - imp, 0.0
    if exp < 0:
        imp, exp = imp - exp, 0.0
    return {"import": imp, "export": exp}


def _sign(role: str) -> float:
    """An amount's sign in the net total: import costs, export earns."""
    return 1.0 if role == ROLE_IMPORT else -1.0


class TodayTracker:
    """A site's live grid cost and Today so far (one engine, so they always agree)."""

    def __init__(
        self,
        hass: HomeAssistant,
        site_key: str,
        sides: list[Side],
        meter_name: str,
        on_update: Callable[[], None],
        *,
        offset_w: Callable[[], float | None] = lambda: None,
        on_live: Callable[[bool], None] = lambda _tick: None,
        export_unpriced: str | None = None,
    ) -> None:
        """Create the tracker (call async_start to begin). ``offset_w`` gives the grid
        meter's current calibration offset (W), or None. ``on_update`` runs after each
        5-minute boundary, ``on_live`` after every change (with True for the minute tick).
        ``export_unpriced`` is the meter's export sensor when it has no feed-in price."""
        self.hass = hass
        self._offset_w = offset_w
        self.sides = {side.role: side for side in sides}
        self.meter_name = meter_name
        self.export_unpriced = export_unpriced
        self._on_update = on_update
        self._on_live = on_live
        self._store: Store[dict[str, Any]] = Store(
            hass, STORE_VERSION, store_key(site_key), atomic_writes=True
        )
        self._data: dict[str, Any] = self._fresh({})
        self._paused: dict[str, dict[str, str]] = {}
        """Each side's inputs that pause it now: entity ID -> unavailable or stale."""
        self._samples: deque[tuple[datetime, float]] = deque()
        """(time, total) after each evaluation, for the rate."""
        self._unsubs: list[CALLBACK_TYPE] = []
        self._removed = False

    @staticmethod
    def _fresh(data: Mapping[str, Any]) -> dict[str, Any]:
        return {
            "day": data.get("day"),
            "last_tick": data.get("last_tick"),
            "sides": dict(data.get("sides") or {}),
            "history": dict(data.get("history") or {}),
            "interval": dict(data.get("interval") or {}),
            "total": data.get("total", 0.0),
            "lifetime": dict(data.get("lifetime") or {}),
            "since": data.get("since"),
        }

    @property
    def history(self) -> dict[str, dict[str, Any]]:
        """Each finished day's estimate (ISO date -> {import, export}), at most 14 days."""
        return self._data["history"]

    async def async_load(self) -> None:
        """Load the saved state; a side whose sensor changed starts afresh. A state saved
        by 2.2 has no good moment per side: its last boundary is taken."""
        self._data = self._fresh(await self._store.async_load() or {})
        for role, side in self.sides.items():
            saved = self._data["sides"].get(role)
            saved = None if saved is None else upgraded(saved)
            if saved is None or saved.get("entity_id") != side.energy_entity:
                fresh = _empty_side(side.energy_entity)
                if saved is not None:  # keep the day's totals, but don't diff readings
                    fresh.update({k: v for k, v in saved.items() if k in _TOTALS})
                self._data["sides"][role] = fresh
            else:
                record = {**_empty_side(side.energy_entity), **saved}
                if "good_at" not in saved and record["reading"] is not None:
                    record["good_at"] = self._data["last_tick"]
                self._data["sides"][role] = record
            self._data["lifetime"].setdefault(role, _empty_lifetime())
        self._data["interval"] = {
            r: v for r, v in self._data["interval"].items() if r in self.sides
        }

    @callback
    def async_start(self) -> None:
        """Follow the meter's counters and the prices; tick every minute (just before
        it ends) and on each 5-minute boundary. Every side is evaluated at once."""
        roles: dict[str, list[str]] = {}
        for role, side in self.sides.items():
            for entity_id in (side.energy_entity, side.price_entity):
                roles.setdefault(entity_id, []).append(role)

        @callback
        def _changed(event: Event[EventStateChangedData]) -> None:
            self.async_update(dt_util.utcnow(), roles=roles[event.data["entity_id"]])

        self._unsubs.append(async_track_state_change_event(self.hass, sorted(roles), _changed))

        @callback
        def _minute(now: datetime) -> None:
            self.async_update(now, tick=True)

        @callback
        def _tick(now: datetime) -> None:
            self.async_tick(now)

        self._unsubs.append(async_track_utc_time_change(self.hass, _minute, second=59))
        self._unsubs.append(
            async_track_utc_time_change(self.hass, _tick, minute=range(0, 60, 5), second=0)
        )
        # The baselines now; after a restart, what was used meanwhile (within the limit).
        self.async_update(dt_util.utcnow())

    @callback
    def async_stop(self) -> None:
        """Stop following; the state is saved when Home Assistant stops."""
        while self._unsubs:
            self._unsubs.pop()()

    async def async_save(self) -> None:
        """Save the state now (before another tracker takes over the Store)."""
        await self._store.async_save(self._data)

    async def async_shutdown(self) -> None:
        """Stop, and save now unless the site was removed: on an unload or a reload the
        next tracker loads the state (the delayed save would come too late)."""
        self.async_stop()
        if not self._removed:
            await self.async_save()

    async def async_remove(self) -> None:
        """Delete the saved state (the site was removed)."""
        self._removed = True
        await self._store.async_remove()

    # --- inputs -------------------------------------------------------------------------

    def _reading(self, entity_id: str) -> float | None:
        """The sensor's reading in kWh, or None when it has none."""
        state = self.hass.states.get(entity_id)
        if state is None or state.state in (STATE_UNKNOWN, STATE_UNAVAILABLE):
            return None
        try:
            return EnergyConverter.convert(
                float(state.state),
                state.attributes.get("unit_of_measurement"),
                UnitOfEnergy.KILO_WATT_HOUR,
            )
        except ValueError, HomeAssistantError:
            return None

    def _price(self, side: Side, now: datetime, paused: dict[str, str]) -> float | None:
        """The side's live price in $/kWh, or None (recorded in ``paused``) when it is
        unavailable or (a detected price only) stale."""
        entity_id = side.price_entity
        state = self.hass.states.get(entity_id)
        value = price_from_state(state)
        if value is None:
            paused[entity_id] = UNAVAILABLE
            return None
        assert state is not None  # price_from_state gives None without a state
        if side.stale_check and now - state.last_reported > PRICE_STALE:
            paused[entity_id] = STALE
            return None
        return value

    @property
    def paused(self) -> dict[str, str]:
        """The inputs that pause a side now: entity ID -> unavailable or stale."""
        return {k: v for side in self._paused.values() for k, v in side.items()}

    # --- the engine ---------------------------------------------------------------------

    @callback
    def async_update(
        self, now: datetime, *, tick: bool = False, roles: list[str] | None = None
    ) -> None:
        """Price what the counters have added since their last accepted readings: the
        sides in ``roles`` (a state change of their counter or price), or all of them
        (the minute tick)."""
        self._advance_day(nem_date(now).isoformat())
        self._evaluate(now, roles)
        self._after(now, tick=tick)

    @callback
    def async_tick(self, now: datetime) -> None:
        """The 5-minute boundary at or before ``now``: the readings now belong to the
        interval ending there, whose offset correction is then committed."""
        end = interval_end(now)
        self._advance_day(nem_date(end - INTERVAL).isoformat())
        self._evaluate(now)
        self._commit(end)
        if (day := nem_date(end).isoformat()) != self._data["day"]:
            self._roll(day)
        self._after(now, tick=False)  # the sensors wrote at hh:mm:59 already
        self._on_update()

    def _after(self, now: datetime, *, tick: bool) -> None:
        self._sample(now)
        self._store.async_delay_save(lambda: self._data, SAVE_DELAY)
        self._on_live(tick)

    def _evaluate(self, now: datetime, roles: list[str] | None = None) -> None:
        if self._data["since"] is None:
            self._data["since"] = now.isoformat()
        for role in self.sides if roles is None else roles:
            self._evaluate_side(role, self.sides[role], now)

    def _evaluate_side(self, role: str, side: Side, now: datetime) -> None:
        record = self._data["sides"][role]
        self._paused[role] = paused = {}
        reading = self._reading(side.energy_entity)
        if reading is None:
            paused[side.energy_entity] = UNAVAILABLE
        price = self._price(side, now, paused)
        if reading is None or price is None:
            if record["reading"] is None and reading is not None:
                record["reading"] = reading  # a baseline; energy after it waits for a price
            return
        previous, good_at = record["reading"], record["good_at"]
        record.update(reading=reading, good_at=now.isoformat(), price=price)
        if previous is None or reading < previous:
            return  # the first reading, or a reset: the baseline moves, nothing is priced
        delta = reading - previous
        lifetime = self._data["lifetime"][role]
        if good_at is None or now - datetime.fromisoformat(good_at) > GAP_LIMIT:
            record["unpriced_kwh"] += delta
            lifetime["unpriced_kwh"] += delta
            return
        amount = delta * price
        record["kwh"] += delta
        record["amount"] += amount
        record["estimate_kwh"] += delta
        record["estimate_amount"] += amount
        lifetime["kwh"] += delta
        lifetime["amount"] += amount
        self._data["total"] += _sign(role) * amount
        interval = self._data["interval"]
        interval[role] = interval.get(role, 0.0) + delta

    def _since(self, end: datetime) -> datetime:
        """Where the open interval's correction starts: the last boundary, or (after a
        gap longer than the limit) the boundary before ``end``."""
        last = self._data["last_tick"]
        if last is not None and end - (start := datetime.fromisoformat(last)) <= GAP_LIMIT:
            return start
        return interval_end(end - timedelta(microseconds=1))

    def _adjustments(self, now: datetime) -> dict[str, tuple[float, float]]:
        """The open interval's offset correction up to ``now``, per side: (kWh, amount)."""
        offset = self._offset_w()
        deltas = self._data["interval"]
        if offset is None or not deltas or self._data["last_tick"] is None:
            return {}
        hours = max((now - self._since(now)) / timedelta(hours=1), 0.0)
        corrected = offset_corrected(deltas, offset * hours / 1000)
        result = {}
        for role, value in corrected.items():
            kwh = value - deltas[role]
            price = self._data["sides"][role]["price"]
            result[role] = (kwh, 0.0 if price is None else kwh * price)
        return result

    def _commit(self, end: datetime) -> None:
        """Close the open interval at the boundary ``end``: count it, and commit its
        offset correction. The first boundary only starts the count."""
        last = self._data["last_tick"]
        if last is not None and end <= datetime.fromisoformat(last):
            return  # this boundary is done
        if last is None:  # the first boundary: tracked only in part (as in 2.2.0)
            self._data["interval"] = {}
            self._data["last_tick"] = end.isoformat()
            return
        for role, (kwh, amount) in self._adjustments(end).items():
            record = self._data["sides"][role]
            record["estimate_kwh"] += kwh
            record["estimate_amount"] += amount
            record["corrected_intervals"] += 1
            self._data["lifetime"][role]["kwh"] += kwh
            self._data["lifetime"][role]["amount"] += amount
            self._data["total"] += _sign(role) * amount
        for role in self._data["interval"]:
            self._data["sides"][role]["intervals"] += 1
        self._data["interval"] = {}
        self._data["last_tick"] = end.isoformat()

    def _advance_day(self, day: str) -> None:
        """Start ``day`` if it is a later one: an open interval of the previous day is
        closed at its own end first."""
        current = self._data["day"]
        if current is not None and day <= current:
            return
        if current is not None and self._data["interval"] and self._data["last_tick"]:
            self._commit(datetime.fromisoformat(self._data["last_tick"]) + INTERVAL)
        self._roll(day)

    def _roll(self, day: str) -> None:
        """Start ``day``: the previous day's estimate goes into the history. The live
        state carries over (a gap is judged by the time since each side's last good
        moment)."""
        if self._data["day"] is not None:
            self.history[self._data["day"]] = {
                role: {k: v for k, v in record.items() if k not in _LIVE}
                for role, record in self._data["sides"].items()
            }
            for old in sorted(self.history)[:-HISTORY_DAYS]:
                del self.history[old]
        self._data["day"] = day
        for role, side in self.sides.items():
            previous = self._data["sides"][role]
            self._data["sides"][role] = {
                **_empty_side(side.energy_entity),
                **{k: previous[k] for k in ("reading", "good_at", "price")},
            }

    # --- results ------------------------------------------------------------------------

    def total(self, now: datetime) -> float:
        """The running total (AUD): import cost minus export credit, offset-corrected,
        including the open interval's correction so far."""
        return self._data["total"] + sum(
            _sign(role) * amount for role, (_, amount) in self._adjustments(now).items()
        )

    def _sample(self, now: datetime) -> None:
        self._samples.append((now, self.total(now)))
        cutoff = now - RATE_WINDOW
        while len(self._samples) > 1 and self._samples[1][0] <= cutoff:
            self._samples.popleft()

    def rate(self, now: datetime) -> float | None:
        """The cost over the last 5 minutes as a rate (AUD/h; negative while earning),
        or None while an input pauses or before a minute of samples."""
        if self.paused or not self._samples:
            return None
        start, value = self._samples[0]
        span = now - start
        if span < RATE_MIN_SPAN:
            return None
        return (self.total(now) - value) / (span / timedelta(hours=1))

    def live(self, now: datetime) -> dict[str, Any]:
        """The live grid cost: the total, the rate and their context."""
        lifetime = self._data["lifetime"]
        imp = lifetime.get(ROLE_IMPORT, _empty_lifetime())
        exp = lifetime.get(ROLE_EXPORT) if ROLE_EXPORT in self.sides else None
        return {
            "total": self.total(now),
            "rate": self.rate(now),
            "paused": dict(self.paused),
            "since": self._data["since"],
            "meter": self.meter_name,
            "offset_w": self._offset_w(),
            "import_kwh": round(imp["kwh"], 3),
            "import_cost": round(imp["amount"], 4),
            "export_kwh": None if exp is None else round(exp["kwh"], 3),
            "export_credit": None if exp is None else round(exp["amount"], 4),
            "unpriced_kwh": {
                r: round(v["unpriced_kwh"], 3) for r, v in lifetime.items() if r in self.sides
            },
            "export_priced": None
            if ROLE_EXPORT not in self.sides and self.export_unpriced is None
            else ROLE_EXPORT in self.sides,
            "inputs": {
                role: {"energy": side.energy_entity, "price": side.price_entity}
                for role, side in self.sides.items()
            },
        }

    def _day_record(self, role: str, today: date, now: datetime) -> dict[str, Any] | None:
        """A side's totals for ``today``: the current day's with the open interval's
        correction so far, a finished day's from the history, else None."""
        if self._data["day"] == today.isoformat():
            record = dict(self._data["sides"][role])
            kwh, amount = self._adjustments(now).get(role, (0.0, 0.0))
            record["estimate_kwh"] += kwh
            record["estimate_amount"] += amount
            return record
        saved = self.history.get(today.isoformat(), {}).get(role)
        return None if saved is None else upgraded(saved)

    def summary(self, now: datetime) -> dict[str, Any]:
        """Today's estimate so far, per side."""
        today = nem_date(now)
        elapsed = int((now - nem_day_start(today)) / INTERVAL)
        result: dict[str, Any] = {
            "date": today.isoformat(),
            "expected_intervals": min(elapsed, INTERVALS_PER_DAY),
            "last_interval_end": self._data["last_tick"],
            "meter": self.meter_name,
            "offset_w": self._offset_w(),
        }
        for role, side in self.sides.items():
            record = self._day_record(role, today, now) or _empty_side()
            result[role] = {
                "amount": round(record["estimate_amount"], 4),
                "kwh": round(record["estimate_kwh"], 3),
                "raw_estimate": round(record["amount"], 4),
                "raw_energy_kwh": round(record["kwh"], 3),
                "unpriced_kwh": round(record["unpriced_kwh"], 3),
                "intervals": record["intervals"],
                "offset_corrected_intervals": record["corrected_intervals"],
                "energy_entity": side.energy_entity,
                "price_entity": side.price_entity,
                "channel": side.channel,
            }
        return result

    def net_today(self, now: datetime) -> dict[str, Any]:
        """Today's net grid cost (estimated): Today so far's cost minus its feed-in
        credit, at full precision."""
        today = nem_date(now)
        amounts = {}
        unpriced = 0.0
        for role in self.sides:
            record = self._day_record(role, today, now) or _empty_side()
            amounts[role] = record["estimate_amount"]
            unpriced += record["unpriced_kwh"]
        return {
            "date": today.isoformat(),
            "net": amounts.get(ROLE_IMPORT, 0.0) - amounts.get(ROLE_EXPORT, 0.0),
            "import_cost": round(amounts.get(ROLE_IMPORT, 0.0), 4),
            "feed_in_credit": None
            if ROLE_EXPORT not in amounts
            else round(amounts[ROLE_EXPORT], 4),
            "unpriced_kwh": round(unpriced, 3),
            "last_reset": nem_day_start(today),
        }


def _versus(estimated: float, billed: float, suffix: str) -> dict[str, Any]:
    """An estimate against the billed amount: the error (estimate minus billed)."""
    error = estimated - billed
    return {
        f"estimated_{suffix}": round(estimated, 4),
        f"error_{suffix}": round(error, 4),
        f"error_{suffix}_percent": round(100 * error / billed, 1) if billed else None,
    }


def compare(
    history: Mapping[str, Mapping[str, Any]],
    *,
    billed: Callable[[date], Mapping[str, Any] | None],
    role: str,
    amount_sid: str | None,
    energy_sid: str | None,
    before: date,
) -> dict[str, Any] | None:
    """The latest estimated day before ``before`` whose billed data has arrived, against
    the bill: the amount (cost, or feed-in credit) and the energy, with the error
    (estimate minus billed), for the offset-corrected estimate (the sensor's value) and
    the raw one."""
    for day in sorted(history, reverse=True):
        saved = history[day].get(role)
        if saved is None or date.fromisoformat(day) >= before:
            continue
        estimate = upgraded(saved)
        record = billed(date.fromisoformat(day)) or {}
        totals = record.get("totals") or {}
        if record.get("status") != "imported" or amount_sid not in totals:
            continue
        amount, kwh = totals[amount_sid], totals.get(energy_sid)
        return {
            "date": day,
            "billed": round(amount, 4),
            "billed_kwh": None if kwh is None else round(kwh, 3),
            **_versus(estimate["estimate_amount"], amount, "corrected"),
            "estimated_corrected_kwh": round(estimate["estimate_kwh"], 3),
            **_versus(estimate["amount"], amount, "raw"),
            "estimated_raw_kwh": round(estimate["kwh"], 3),
            "unpriced_kwh": round(estimate["unpriced_kwh"], 3),
            "intervals": estimate["intervals"],
            "offset_corrected_intervals": estimate["corrected_intervals"],
            "complete": estimate["intervals"] >= INTERVALS_PER_DAY
            and math.isclose(estimate["unpriced_kwh"], 0.0),
        }
    return None


def compare_net(
    history: Mapping[str, Mapping[str, Any]],
    *,
    billed: Callable[[date], Mapping[str, Any] | None],
    cost_sid: str | None,
    import_sid: str | None,
    compensation_sid: str | None,
    export_sid: str | None,
    before: date,
) -> dict[str, Any] | None:
    """The latest estimated day before ``before`` whose billed data has arrived, as a
    net figure (cost minus feed-in credit) against Amber's billed net (cost minus
    compensation on the meter's channels), with the same fields as ``compare``. The kWh
    are net too (import minus export). ``feed_in_estimated`` says whether the estimate
    had an export side; the billed net always includes the compensation."""
    for day in sorted(history, reverse=True):
        saved = history[day]
        if ROLE_IMPORT not in saved or date.fromisoformat(day) >= before:
            continue
        record = billed(date.fromisoformat(day)) or {}
        totals = record.get("totals") or {}
        if record.get("status") != "imported" or cost_sid not in totals:
            continue
        sides = {role: upgraded(value) for role, value in saved.items()}
        empty = upgraded(_empty_side())

        def net(key: str, sides: dict[str, Any] = sides, empty: dict = empty) -> float:
            return sides[ROLE_IMPORT][key] - sides.get(ROLE_EXPORT, empty)[key]

        amount = totals[cost_sid] - totals.get(compensation_sid, 0.0)
        kwh = None
        if import_sid in totals:
            kwh = totals[import_sid] - totals.get(export_sid, 0.0)
        intervals = min(s["intervals"] for s in sides.values())
        unpriced = sum(s["unpriced_kwh"] for s in sides.values())
        return {
            "date": day,
            "billed": round(amount, 4),
            "billed_kwh": None if kwh is None else round(kwh, 3),
            **_versus(net("estimate_amount"), amount, "corrected"),
            "estimated_corrected_kwh": round(net("estimate_kwh"), 3),
            **_versus(net("amount"), amount, "raw"),
            "estimated_raw_kwh": round(net("kwh"), 3),
            "unpriced_kwh": round(unpriced, 3),
            "intervals": intervals,
            "offset_corrected_intervals": min(s["corrected_intervals"] for s in sides.values()),
            "feed_in_estimated": ROLE_EXPORT in sides,
            "complete": intervals >= INTERVALS_PER_DAY and math.isclose(unpriced, 0.0),
        }
    return None
