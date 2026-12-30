"""One switch per piece of equipment that has its own button."""

from typing import Any

from homeassistant.components.switch import SwitchEntity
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
    async_add_entities(EquipmentSwitch(coordinator, k) for k in coordinator.keys if not k.shared)


class EquipmentSwitch(AquaConnectEntity, SwitchEntity):
    def __init__(self, coordinator: AquaConnectCoordinator, key: Key) -> None:
        super().__init__(coordinator, key.name)
        self._key = key

    @property
    def is_on(self) -> bool | None:
        led = self.coordinator.data.leds[self._key.index]
        return None if led is None else led != "off"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {"indicator": self.coordinator.data.leds[self._key.index]}

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.coordinator.async_set_state(self._key, True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.coordinator.async_set_state(self._key, False)
