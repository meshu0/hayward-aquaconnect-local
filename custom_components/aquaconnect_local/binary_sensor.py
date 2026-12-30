"""Check System light, and the modes that share one button (Pool/Spa/Spillover)."""

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .client import Key
from .coordinator import AquaConnectConfigEntry, AquaConnectCoordinator, AquaConnectEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AquaConnectConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    async_add_entities(
        [CheckSystem(coordinator), *(Mode(coordinator, k) for k in coordinator.keys if k.shared)]
    )


class CheckSystem(AquaConnectEntity, BinarySensorEntity):
    _attr_device_class = BinarySensorDeviceClass.PROBLEM

    def __init__(self, coordinator: AquaConnectCoordinator) -> None:
        super().__init__(coordinator, "Check System")

    @property
    def is_on(self) -> bool:
        return self.coordinator.data.check_system


class Mode(AquaConnectEntity, BinarySensorEntity):
    def __init__(self, coordinator: AquaConnectCoordinator, key: Key) -> None:
        super().__init__(coordinator, f"{key.name} Mode")
        self._key = key

    @property
    def is_on(self) -> bool | None:
        led = self.coordinator.data.leds[self._key.index]
        return None if led is None else led != "off"
