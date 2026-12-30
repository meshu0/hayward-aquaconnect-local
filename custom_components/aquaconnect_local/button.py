"""A button to step through modes that share one key.

Disabled by default: each press can move valves, and the order depends on the installation.
"""

from homeassistant.components.button import ButtonEntity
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
    groups: dict[str, list[Key]] = {}
    for key in coordinator.keys:
        if key.shared:
            groups.setdefault(key.code, []).append(key)
    async_add_entities(NextMode(coordinator, keys) for keys in groups.values())


class NextMode(AquaConnectEntity, ButtonEntity):
    _attr_entity_registry_enabled_default = False

    def __init__(self, coordinator: AquaConnectCoordinator, keys: list[Key]) -> None:
        super().__init__(coordinator, f"Next Mode ({'/'.join(k.name for k in keys)})")
        self._key = keys[0]

    async def async_press(self) -> None:
        await self.coordinator.async_press(self._key)
