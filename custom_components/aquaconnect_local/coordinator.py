"""Polling, plus memory for a display that shows one reading at a time."""

from __future__ import annotations

import asyncio
from collections.abc import Coroutine
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
import logging
import re
import time
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import (
    CoordinatorEntity,
    DataUpdateCoordinator,
    UpdateFailed,
)
from homeassistant.util import dt as dt_util

from .client import (
    AquaConnectClient,
    AquaConnectError,
    Key,
    MenuInterrupted,
    Setpoint,
    Status,
    heater_enabled,
    parse_setpoint,
)

DOMAIN = "aquaconnect_local"
_LOGGER = logging.getLogger(__name__)

# Each display page stays up about 5 s, and a full rotation takes about 50 s.
SCAN_INTERVAL = timedelta(seconds=2)
READING_TTL = 600  # e.g. pool temperature is not displayed while the pump is off
# Reading a menu takes over the controller's display for 10-30 s, so do it sparingly.
MENU_REFRESH = {"Settings": 6 * 3600, "Timers": 6 * 3600, "Diagnostic": 3600}
MENU_CHECK = timedelta(minutes=1)  # how often to see if a refresh is due
MENU_QUIET = 300  # after a command, leave the menus alone: more commands often follow
MENU_RETRY = (50, 900)  # seconds to wait after the first failure, and after any more in a row
MESSAGE_TTL = 150  # a few rotations
CHECK_SYSTEM_DELAY = 10  # the light flashes for 2 s now and then without any message
# The one water sensor sits in the pipe, so it is right only for the body the pump is circulating,
# and only once the water left over from before has been flushed past it.
WATER_TEMPS = ("Pool Temp", "Spa Temp")
WATER_SETTLE = 120
SPA_COUNTDOWN = "Spa Time Remaining"

_DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
_NUMBER = re.compile(r"(-?\d+(?:\.\d+)?)\s*(°F|°C|PPM|g/L|%)", re.I)

type AquaConnectConfigEntry = ConfigEntry[AquaConnectCoordinator]


@dataclass(frozen=True)
class Reading:
    value: float | str
    unit: str | None


def parse_reading(line1: str, line2: str) -> tuple[str, Reading] | None:
    """Turn a display page into (name, reading), or None if it is not a known reading."""
    if re.match(r"Spa-?\s?CountD", line1, re.I):
        if not (match := re.match(r"(\d+):(\d\d)", line2)):
            return None
        return SPA_COUNTDOWN, Reading(int(match[1]) * 60 + int(match[2]), "min")
    if match := re.fullmatch(r"((?:Pool|Spa|Air) Temp)\s+(.+)", line1, re.I):
        name, text = match.groups()
    elif re.fullmatch(
        r"Salt Level|(Pool |Spa )?Chlorinator|Filter Speed|Heater\s?\d?", line1, re.I
    ):
        name, text = line1, line2
    else:
        return None
    if re.match("heater", name, re.I):
        return (f"{name} Status", Reading(text, None)) if text else None
    if name.lower() == "filter speed" and text.lower() == "off":
        return "Filter Speed", Reading(0, "%")
    if not (match := _NUMBER.search(text)):
        return None
    unit = {"°f": "°F", "°c": "°C", "ppm": "ppm", "g/l": "g/L", "%": "%"}[match[2].lower()]
    return name.title(), Reading(float(match[1]), unit)


def parse_cell(status: Status) -> dict[str, Reading]:
    """Cell voltage and current. The sign is the polarity, which reverses to clean the cell."""
    match = re.search(r"(-?[\d.]+)V\s+(-?[\d.]+)A", f"{status.line1} {status.line2}")
    volts, amps = (abs(float(v)) for v in match.groups()) if match else (0.0, 0.0)
    return {"Cell Voltage": Reading(volts, "V"), "Cell Current": Reading(amps, "A")}


def parse_menu_reading(menu: str, status: Status, first: bool) -> tuple[str, Reading] | None:
    """Turn a menu page into (name, reading), or None if it is not useful."""
    name, text = status.line1, status.line2
    if menu == "Diagnostic":
        if first:  # why the cell is off, or its electrical readings while it runs
            return "Chlorinator Status", Reading(f"{name} {text}".strip(), None)
        if name == "Main Software":
            return "Controller Software", Reading(text.removeprefix("Revision "), None)
        if name == "Flow Switch":
            return name, Reading(text, None)
        if name not in ("Cell Temp Sensor", "Instant Salt"):
            return None  # the air and water sensors are already on the main display
        name = name.removesuffix(" Sensor")
    elif name == "Super Chlorinate":
        if match := re.fullmatch(r"(\d+) hours?", text, re.I):
            return "Super Chlorinate Duration", Reading(float(match[1]), "h")
        return name, Reading(text, None)
    elif not re.fullmatch(r"(Pool |Spa )?Chlorinator", name, re.I):
        return None
    if not (match := _NUMBER.search(text)):
        return None
    unit = {"ppm": "ppm", "g/l": "g/L"}.get(match[2].lower(), match[2].upper())
    return name, Reading(float(match[1]), unit)


@dataclass(frozen=True)
class Window:
    """One programmed run time, in minutes after midnight on the controller's clock."""

    days: str  # "all", or whatever the controller shows
    start: int
    stop: int
    speed: str | None = None

    def __str__(self) -> str:
        text = f"{_clock_text(self.start)} – {_clock_text(self.stop)}"
        text += f" at {self.speed}" if self.speed else ""
        return text if self.days == "all" else f"{self.days}: {text}"


def parse_clock(text: str) -> int | None:
    if not (match := re.fullmatch(r"(\d{1,2}):(\d\d)\s*([AP])", text, re.I)):
        return None
    return int(match[1]) % 12 * 60 + int(match[2]) + (720 if match[3].upper() == "P" else 0)


def _clock_text(minute: int) -> str:
    return f"{minute // 60 % 12 or 12}:{minute % 60:02} {'PM' if minute >= 720 else 'AM'}"


def parse_schedules(pages: list[Status]) -> dict[str, list[Window]]:
    """Programmed run times per piece of equipment. An empty list means no schedule."""
    schedules: dict[str, list[Window]] = {}
    seen: set[str] = set()
    fresh = False  # the last timer was in use, so a speed page belongs to it
    for page in pages:
        if page.line1 in seen or not (
            match := re.fullmatch(r"(.+?)(?: T\d+)?-(\S+)", page.line1)
        ):
            continue  # each timer shows twice, with a different field highlighted
        seen.add(page.line1)
        windows = schedules.setdefault(match[1], [])
        if match[2].startswith("Spd"):
            if fresh:
                windows[-1] = replace(windows[-1], speed=page.line2)
            continue
        start, _, stop = page.line2.partition(" to ")
        begin, end = parse_clock(start), parse_clock(stop)
        if fresh := begin is not None and end is not None and begin != end:
            windows.append(Window(match[2], begin, end))
    return schedules


def next_change(windows: list[Window], minute: int) -> tuple[int, bool] | None:
    """Minutes until the schedule next switches, and whether it switches on."""
    # ponytail: only every-day timers were available to test; others show no next change.
    if not windows or any(w.days != "all" for w in windows):
        return None

    def active(at: int) -> bool:
        return any((at - w.start) % 1440 < (w.stop - w.start) % 1440 for w in windows)

    now = active(minute)
    return next(((m, not now) for m in range(1, 1441) if active(minute + m) != now), None)


def parse_message(line1: str, line2: str) -> str | None:
    """Return fault text from a display page."""
    if line1.lower() == "check system":
        return line2 or None
    if re.search(r"\b(error|fault|fail(ed|ure)?|no flow)\b", f"{line1} {line2}", re.I):
        return f"{line1}: {line2}" if line2 else line1
    return None


class AquaConnectCoordinator(DataUpdateCoordinator[Status]):
    config_entry: AquaConnectConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: AquaConnectConfigEntry,
        client: AquaConnectClient,
        keys: list[Key],
    ) -> None:
        super().__init__(
            hass, _LOGGER, config_entry=entry, name=DOMAIN, update_interval=SCAN_INTERVAL
        )
        self.client = client
        self.keys = keys
        self._readings: dict[str, tuple[float, Reading]] = {}
        self._messages: dict[str, float] = {}
        self._check_since: float | None = None
        self.heaters: dict[str, bool] = {}  # enabled or not, as last shown
        self._circulating: set[str] = set()  # the pump and the modes that are lit
        self._circulating_since = 0.0
        self.last_water: dict[str, tuple[float | str, datetime]] = {}  # last good readings
        self.setpoints: dict[str, Setpoint] = {}
        self._menu_values: dict[str, Reading] = {}  # kept until the menu is read again
        self._menu_due: dict[str, float] = {}
        self._menu_failures: dict[str, int] = {}
        self._menu_quiet_until = 0.0
        self._menu_lock = asyncio.Lock()  # a refresh can outlast the time between checks
        self.schedules: dict[str, list[Window]] = {}
        self.clock_offset: int | None = None  # minutes the controller is ahead of us

    async def _async_update_data(self) -> Status:
        try:
            status = await self.client.status()
        except AquaConnectError as err:
            raise UpdateFailed(str(err)) from err
        self._remember(status)
        return status

    def _remember(self, status: Status) -> None:
        now = time.monotonic()
        if not status.check_system:
            self._check_since = None
        elif self._check_since is None:
            self._check_since = now
        for key in self.keys:
            if key.is_heater and (enabled := heater_enabled(status, key)) is not None:
                self.heaters[key.name] = enabled
        if setpoint := parse_setpoint(status):  # also catches changes made by hand
            self.setpoints[setpoint.page] = setpoint
        lit = {
            k.name
            for k in self.keys
            if (k.shared or k.name == "Filter") and status.leds[k.index] in ("on", "blink")
        }
        if lit != self._circulating:
            self._circulating, self._circulating_since = lit, now
            for name in WATER_TEMPS:
                if old := self._readings.pop(name, None):
                    age = timedelta(seconds=now - old[0])
                    self.last_water[name] = (old[1].value, dt_util.now() - age)
        settled = "Filter" in lit and now - self._circulating_since >= WATER_SETTLE
        if (found := parse_reading(status.line1, status.line2)) and (
            settled or found[0] not in WATER_TEMPS
        ):
            self._readings[found[0]] = (now, found[1])
        if status.line1 in _DAYS and (minute := parse_clock(status.line2)) is not None:
            self._set_clock(_DAYS.index(status.line1) * 1440 + minute)
        if message := parse_message(status.line1, status.line2):
            self._messages[message] = now
        self._messages = {m: t for m, t in self._messages.items() if now - t < MESSAGE_TTL}

    def _set_clock(self, shown: int) -> None:
        now = dt_util.now()
        ours = now.weekday() * 1440 + now.hour * 60 + now.minute + now.second / 60
        week = 7 * 1440
        offset = round((shown + 0.5 - ours + week / 2) % week - week / 2)
        # The display has no seconds; ignore 1-minute jitter so that times stay put.
        if self.clock_offset is None or abs(offset - self.clock_offset) > 1:
            self.clock_offset = offset

    def next_change(self, equipment: str) -> tuple[datetime, bool] | None:
        """When the schedule next switches this, allowing for the controller's clock."""
        if self.clock_offset is None:
            return None
        offset = timedelta(minutes=self.clock_offset)
        theirs = dt_util.now().replace(second=0, microsecond=0) + offset
        windows = self.schedules.get(equipment, [])
        found = next_change(windows, theirs.hour * 60 + theirs.minute)
        return found and (theirs + timedelta(minutes=found[0]) - offset, found[1])

    @property
    def reading_names(self) -> set[str]:
        return self._readings.keys() | self._menu_values.keys()

    def reading(self, name: str) -> Reading | None:
        seen, reading = self._readings.get(name, (0.0, None))
        ttl = MESSAGE_TTL if name == SPA_COUNTDOWN else READING_TTL
        if reading and time.monotonic() - seen < ttl:
            return reading
        return self._menu_values.get(name)

    def is_on(self, key: Key) -> bool | None:
        if key.is_heater:
            return self.heaters.get(key.name)
        led = self.data.leds[key.index]
        return None if led is None else led != "off"

    def is_heating(self, key: Key, body: str) -> bool:
        """The heater is being called for, and the pump is circulating this body."""
        return self.data.leds[key.index] in ("on", "blink") and body in self._circulating

    @property
    def check_system(self) -> bool:
        since = self._check_since
        return since is not None and time.monotonic() - since >= CHECK_SYSTEM_DELAY

    @property
    def messages(self) -> list[str]:
        return sorted(self._messages)

    async def async_set_state(self, key: Key, on: bool) -> None:
        if key.is_heater:
            action = self.client.set_heater(key, on, self.heaters.get(key.name))
        else:
            action = self.client.set_state(key, on)
        await self._command(action)

    async def async_set_mode(self, keys: list[Key], target: Key) -> None:
        await self._command(self.client.set_mode(keys, target))

    async def async_restart_spa(self, keys: list[Key], spa: Key) -> None:
        await self._command(self.client.restart_spa(keys, spa))

    async def _command(self, action: Coroutine[Any, Any, Status]) -> None:
        self._menu_quiet_until = time.monotonic() + MENU_QUIET
        try:
            status = await action
        except AquaConnectError as err:
            raise HomeAssistantError(str(err)) from err
        self._remember(status)
        self.async_set_updated_data(status)

    async def async_refresh_menus(self, _now: datetime | None = None) -> None:
        """Read the menus that are due. Stops if a command interrupts, and resumes later."""
        async with self._menu_lock:
            for menu, interval in MENU_REFRESH.items():
                if time.monotonic() < self._menu_quiet_until:
                    return
                if time.monotonic() < self._menu_due.get(menu, 0):
                    continue
                try:
                    pages = await self.client.read_menu(menu)
                except MenuInterrupted:
                    return
                except AquaConnectError as err:
                    _LOGGER.debug("%s menu not read: %s", menu, err)
                    failures = self._menu_failures[menu] = self._menu_failures.get(menu, 0) + 1
                    self._menu_due[menu] = time.monotonic() + MENU_RETRY[failures > 1]
                    continue
                self._menu_failures.pop(menu, None)
                self._menu_due[menu] = time.monotonic() + interval
                self._store_menu(menu, pages)
                self.async_update_listeners()

    def _store_menu(self, menu: str, pages: list[Status]) -> None:
        for i, page in enumerate(pages):
            if menu == "Settings" and (setpoint := parse_setpoint(page)):
                self.setpoints[setpoint.page] = setpoint
            if found := parse_menu_reading(menu, page, i == 0):
                self._menu_values[found[0]] = found[1]
            if menu == "Diagnostic" and i == 0:
                self._menu_values |= parse_cell(page)
        if menu == "Timers":
            self.schedules = parse_schedules(pages)

    async def async_reread_menus(self) -> None:
        self._menu_due.clear()
        self._menu_quiet_until = 0.0
        await self.async_refresh_menus()
        if self._menu_failures:
            raise HomeAssistantError(f"Could not read: {', '.join(sorted(self._menu_failures))}")
        if self._menu_due.keys() != MENU_REFRESH.keys():
            raise HomeAssistantError("Interrupted by another command; the rest is read in 5 minutes")

    async def async_set_setpoint(self, page: str, target: int) -> None:
        self._menu_quiet_until = time.monotonic() + MENU_QUIET
        try:
            self.setpoints[page] = await self.client.set_setpoint(page, target)
        except AquaConnectError as err:
            self._menu_due.pop("Settings", None)  # value uncertain: read it again at the next check
            raise HomeAssistantError(str(err)) from err
        self.async_update_listeners()

    async def async_press(self, key: Key) -> None:
        try:
            await self.client.press(key)
        except AquaConnectError as err:
            raise HomeAssistantError(str(err)) from err


class AquaConnectEntity(CoordinatorEntity[AquaConnectCoordinator]):
    _attr_has_entity_name = True

    def __init__(self, coordinator: AquaConnectCoordinator, name: str) -> None:
        super().__init__(coordinator)
        entry_id = coordinator.config_entry.entry_id
        self._attr_name = name
        self._attr_unique_id = f"{entry_id}_{name.lower().replace(' ', '_')}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry_id)},
            name="AquaConnect",
            manufacturer="Hayward",
            model="AquaConnect AQ-CO-HOMENET",
            configuration_url=coordinator.client.url,
        )
