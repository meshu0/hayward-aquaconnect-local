"""Readings from the rotating display. Each sensor is created when its page first appears."""

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorStateClass
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import AquaConnectConfigEntry, AquaConnectCoordinator, AquaConnectEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AquaConnectConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    async_add_entities([Messages(coordinator), Display(coordinator)])
    added: set[str] = set()

    @callback
    def add_new() -> None:
        if new := coordinator.reading_names - added:
            added.update(new)
            async_add_entities(ReadingSensor(coordinator, name) for name in sorted(new))

    add_new()
    entry.async_on_unload(coordinator.async_add_listener(add_new))


class ReadingSensor(AquaConnectEntity, SensorEntity):
    def __init__(self, coordinator: AquaConnectCoordinator, name: str) -> None:
        super().__init__(coordinator, name)
        self._reading = name
        reading = coordinator.reading(name)
        if reading and (unit := reading.unit):
            self._attr_native_unit_of_measurement = unit
            self._attr_state_class = SensorStateClass.MEASUREMENT
            self._attr_suggested_display_precision = 1 if unit == "g/L" else 0
            if unit in ("°F", "°C"):
                self._attr_device_class = SensorDeviceClass.TEMPERATURE

    @property
    def native_value(self) -> float | str | None:
        reading = self.coordinator.reading(self._reading)
        return reading.value if reading else None


class Messages(AquaConnectEntity, SensorEntity):
    """Current fault text, for example 'Low Salt'."""

    def __init__(self, coordinator: AquaConnectCoordinator) -> None:
        super().__init__(coordinator, "System Messages")

    @property
    def native_value(self) -> str:
        idle = "Check System" if self.coordinator.data.check_system else "OK"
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
