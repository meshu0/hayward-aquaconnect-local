"""Polling, plus memory for a display that shows one reading at a time."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
import logging
import re
import time

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import (
    CoordinatorEntity,
    DataUpdateCoordinator,
    UpdateFailed,
)

from .client import (
    AquaConnectClient,
    AquaConnectError,
    Key,
    Setpoint,
    Status,
    parse_setpoint,
)

DOMAIN = "aquaconnect_local"
_LOGGER = logging.getLogger(__name__)

# Each display page stays up about 5 s, and a full rotation takes about 50 s.
SCAN_INTERVAL = timedelta(seconds=2)
READING_TTL = 600  # e.g. pool temperature is not displayed while the pump is off
SETPOINT_REFRESH = 6 * 3600  # reading them briefly takes over the display
SETPOINT_CHECK = timedelta(minutes=15)  # how often to see if a refresh is due
MESSAGE_TTL = 150  # a few rotations

_NUMBER = re.compile(r"(-?\d+(?:\.\d+)?)\s*(°F|°C|PPM|g/L|%)", re.I)

type AquaConnectConfigEntry = ConfigEntry[AquaConnectCoordinator]


@dataclass(frozen=True)
class Reading:
    value: float | str
    unit: str | None


def parse_reading(line1: str, line2: str) -> tuple[str, Reading] | None:
    """Turn a display page into (name, reading), or None if it is not a known reading."""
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
    if not (match := _NUMBER.search(text)):
        return None
    unit = {"°f": "°F", "°c": "°C", "ppm": "ppm", "g/l": "g/L", "%": "%"}[match[2].lower()]
    return name.title(), Reading(float(match[1]), unit)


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
        self.setpoints: dict[str, Setpoint] = {}
        self._setpoints_read: float | None = None

    async def _async_update_data(self) -> Status:
        try:
            status = await self.client.status()
        except AquaConnectError as err:
            raise UpdateFailed(str(err)) from err
        self._remember(status)
        return status

    def _remember(self, status: Status) -> None:
        now = time.monotonic()
        if setpoint := parse_setpoint(status):  # also catches changes made by hand
            self.setpoints[setpoint.page] = setpoint
        if found := parse_reading(status.line1, status.line2):
            self._readings[found[0]] = (now, found[1])
        if message := parse_message(status.line1, status.line2):
            self._messages[message] = now
        self._messages = {m: t for m, t in self._messages.items() if now - t < MESSAGE_TTL}

    @property
    def reading_names(self) -> set[str]:
        return set(self._readings)

    def reading(self, name: str) -> Reading | None:
        seen, reading = self._readings.get(name, (0.0, None))
        return reading if reading and time.monotonic() - seen < READING_TTL else None

    @property
    def messages(self) -> list[str]:
        return sorted(self._messages)

    async def async_set_state(self, key: Key, on: bool) -> None:
        try:
            status = await self.client.set_state(key, on)
        except AquaConnectError as err:
            raise HomeAssistantError(str(err)) from err
        self._remember(status)
        self.async_set_updated_data(status)

    async def async_refresh_setpoints(self, _now: datetime | None = None) -> None:
        """Read the setpoints if that is due. A failure is retried at the next check."""
        read = self._setpoints_read
        if read is not None and time.monotonic() - read < SETPOINT_REFRESH:
            return
        try:
            found = await self.client.setpoints()
        except AquaConnectError as err:
            _LOGGER.debug("Setpoints not read: %s", err)
            return
        self._setpoints_read = time.monotonic()
        self.setpoints.update({s.page: s for s in found})
        self.async_update_listeners()

    async def async_set_setpoint(self, page: str, target: int) -> None:
        try:
            self.setpoints[page] = await self.client.set_setpoint(page, target)
        except AquaConnectError as err:
            self._setpoints_read = None  # value uncertain: read it again at the next check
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
