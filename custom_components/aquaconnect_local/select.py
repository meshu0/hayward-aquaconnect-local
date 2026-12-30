"""Choose between the modes that share one button (Pool/Spa)."""

from homeassistant.components.select import SelectEntity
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
    async_add_entities(ModeSelect(coordinator, keys) for keys in groups.values())


class ModeSelect(AquaConnectEntity, SelectEntity):
    """Changing mode moves valves: the controller stops the pump meanwhile."""

    def __init__(self, coordinator: AquaConnectCoordinator, keys: list[Key]) -> None:
        super().__init__(coordinator, f"Set Mode ({'/'.join(k.name for k in keys)})")
        self._keys = {k.name: k for k in keys}
        # ponytail: the only controller tested lists Spillover but never reaches it, so it is not
        # offered. If another one does reach it, make this a setting.
        self._attr_options = [name for name in self._keys if name != "Spillover"]

    @property
    def current_option(self) -> str | None:
        leds = self.coordinator.data.leds
        return next((n for n in self._attr_options if leds[self._keys[n].index] in ("on", "blink")), None)

    async def async_select_option(self, option: str) -> None:
        await self.coordinator.async_set_mode(list(self._keys.values()), self._keys[option])
