"""Buttons to re-read the menus, and to step through modes that share one key."""

from homeassistant.components.button import ButtonEntity
from homeassistant.const import EntityCategory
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
    async_add_entities(
        [Reread(coordinator), *(NextMode(coordinator, keys) for keys in groups.values())]
    )
    async_add_entities(
        RestartSpaTimer(coordinator, keys, key)
        for keys in groups.values()
        for key in keys
        if key.name == "Spa"
    )


class Reread(AquaConnectEntity, ButtonEntity):
    """For after someone changes a schedule or setting at the panel."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: AquaConnectCoordinator) -> None:
        super().__init__(coordinator, "Refresh Settings and Schedules")

    async def async_press(self) -> None:
        await self.coordinator.async_reread_menus()


class RestartSpaTimer(AquaConnectEntity, ButtonEntity):
    """Available only in spa mode. The pump and heater pause for about 35 seconds."""

    def __init__(self, coordinator: AquaConnectCoordinator, keys: list[Key], spa: Key) -> None:
        super().__init__(coordinator, "Restart Spa Timer")
        self._keys, self._spa = keys, spa

    @property
    def available(self) -> bool:
        led = self.coordinator.data.leds[self._spa.index] if self.coordinator.data else None
        return super().available and led in ("on", "blink")

    async def async_press(self) -> None:
        await self.coordinator.async_restart_spa(self._keys, self._spa)


class NextMode(AquaConnectEntity, ButtonEntity):
    """Disabled by default: each press can move valves, and the order varies by installation."""

    _attr_entity_registry_enabled_default = False

    def __init__(self, coordinator: AquaConnectCoordinator, keys: list[Key]) -> None:
        super().__init__(coordinator, f"Next Mode ({'/'.join(k.name for k in keys)})")
        self._key = keys[0]

    async def async_press(self) -> None:
        await self.coordinator.async_press(self._key)
