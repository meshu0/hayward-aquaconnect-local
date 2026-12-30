"""Readings, modes and schedules. Each reading or schedule gets a sensor when first seen."""

from datetime import datetime
from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorStateClass
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .client import Key
from .coordinator import (
    WATER_TEMPS,
    AquaConnectConfigEntry,
    AquaConnectCoordinator,
    AquaConnectEntity,
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AquaConnectConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    groups: dict[str, list[Key]] = {}
    for key in coordinator.keys:
        if key.shared:
            groups.setdefault(key.code, []).append(key)
    async_add_entities(
        [
            Messages(coordinator),
            Display(coordinator),
            ClockOffset(coordinator),
            *(CurrentMode(coordinator, keys) for keys in groups.values()),
        ]
    )
    added: set[str] = set()

    @callback
    def add_new() -> None:
        if new := coordinator.reading_names - added:
            added.update(new)
            async_add_entities(
                (WaterTemp if name in WATER_TEMPS else ReadingSensor)(coordinator, name)
                for name in sorted(new)
            )
        for name, windows in coordinator.schedules.items():
            for kind in (Schedule, NextChange) if windows else (Schedule,):
                sensor = kind(coordinator, name)
                if sensor.name not in added:
                    added.add(sensor.name)
                    async_add_entities([sensor])

    add_new()
    entry.async_on_unload(coordinator.async_add_listener(add_new))


class ReadingSensor(AquaConnectEntity, SensorEntity):
    def __init__(self, coordinator: AquaConnectCoordinator, name: str) -> None:
        super().__init__(coordinator, name)
        self._reading = name
        if name == "Controller Software":
            self._attr_entity_category = EntityCategory.DIAGNOSTIC
        reading = coordinator.reading(name)
        if reading and (unit := reading.unit):
            self._attr_native_unit_of_measurement = unit
            self._attr_state_class = SensorStateClass.MEASUREMENT
            self._attr_suggested_display_precision = 1 if unit == "g/L" else 0
            if unit in ("°F", "°C"):
                self._attr_device_class = SensorDeviceClass.TEMPERATURE
            elif unit in ("V", "A"):
                self._attr_device_class = (
                    SensorDeviceClass.VOLTAGE if unit == "V" else SensorDeviceClass.CURRENT
                )
                self._attr_suggested_display_precision = 2
            elif unit in ("h", "min"):
                self._attr_device_class = SensorDeviceClass.DURATION

    @property
    def native_value(self) -> float | str | None:
        reading = self.coordinator.reading(self._reading)
        return reading.value if reading else None


class WaterTemp(ReadingSensor):
    """Unknown unless the pump is circulating this body; attributes keep the last good reading."""

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        value, when = self.coordinator.last_water.get(self._reading, (None, None))
        return {"last_reading": value, "last_measured": when}


class CurrentMode(AquaConnectEntity, SensorEntity):
    """Which of the modes sharing one button is active, for example 'Pool'."""

    def __init__(self, coordinator: AquaConnectCoordinator, keys: list[Key]) -> None:
        super().__init__(coordinator, "Mode" if keys[0].name == "Pool" else f"{keys[0].name} Group Mode")
        self._keys = keys

    @property
    def native_value(self) -> str | None:
        leds = self.coordinator.data.leds
        return " + ".join(k.name for k in self._keys if leds[k.index] in ("on", "blink")) or None


class Schedule(AquaConnectEntity, SensorEntity):
    """Programmed run times, for example '10:15 AM – 10:00 PM at 80%'."""

    def __init__(self, coordinator: AquaConnectCoordinator, equipment: str) -> None:
        super().__init__(coordinator, f"{equipment} Schedule")
        self._equipment = equipment

    @property
    def native_value(self) -> str:
        windows = self.coordinator.schedules.get(self._equipment, [])
        return ("; ".join(map(str, windows)) or "Off")[:255]


class NextChange(AquaConnectEntity, SensorEntity):
    """When the schedule next switches the equipment; the 'action' attribute says on or off."""

    _attr_device_class = SensorDeviceClass.TIMESTAMP

    def __init__(self, coordinator: AquaConnectCoordinator, equipment: str) -> None:
        super().__init__(coordinator, f"{equipment} Next Change")
        self._equipment = equipment

    @property
    def native_value(self) -> datetime | None:
        change = self.coordinator.next_change(self._equipment)
        return change[0] if change else None

    @property
    def extra_state_attributes(self) -> dict[str, str | None]:
        change = self.coordinator.next_change(self._equipment)
        return {"action": ("on" if change[1] else "off") if change else None}


class ClockOffset(AquaConnectEntity, SensorEntity):
    """Minutes the controller's clock is ahead of Home Assistant's."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_device_class = SensorDeviceClass.DURATION
    _attr_native_unit_of_measurement = "min"

    def __init__(self, coordinator: AquaConnectCoordinator) -> None:
        super().__init__(coordinator, "Clock Offset")

    @property
    def native_value(self) -> int | None:
        return self.coordinator.clock_offset


class Messages(AquaConnectEntity, SensorEntity):
    """Current fault text, for example 'Low Salt'."""

    def __init__(self, coordinator: AquaConnectCoordinator) -> None:
        super().__init__(coordinator, "System Messages")

    @property
    def native_value(self) -> str:
        idle = "Check System" if self.coordinator.check_system else "OK"
        return ("; ".join(self.coordinator.messages) or idle)[:255]


class Display(AquaConnectEntity, SensorEntity):
    """The raw display. Disabled by default because it changes every few seconds."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_entity_registry_enabled_default = False

    def __init__(self, coordinator: AquaConnectCoordinator) -> None:
        super().__init__(coordinator, "Display")

    @property
    def native_value(self) -> str:
        return f"{self.coordinator.data.line1} {self.coordinator.data.line2}".strip()
