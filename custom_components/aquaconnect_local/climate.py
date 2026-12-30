"""Pool and spa thermostats, set through the controller's Settings menu."""

from typing import Any

from homeassistant.components.climate import (
    ATTR_HVAC_MODE,
    ClimateEntity,
    ClimateEntityFeature,
    HVACAction,
    HVACMode,
)
from homeassistant.const import ATTR_TEMPERATURE, UnitOfTemperature
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .client import Setpoint
from .coordinator import AquaConnectConfigEntry, AquaConnectCoordinator, AquaConnectEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AquaConnectConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    added: set[str] = set()

    @callback
    def add_new() -> None:
        if new := coordinator.setpoints.keys() - added:
            added.update(new)
            async_add_entities(Thermostat(coordinator, page) for page in sorted(new))

    add_new()
    entry.async_on_unload(coordinator.async_add_listener(add_new))


class Thermostat(AquaConnectEntity, ClimateEntity):
    """Off/Heat is the heater's own button, which the pool and spa share."""

    _attr_hvac_modes = [HVACMode.OFF, HVACMode.HEAT]
    _attr_supported_features = (
        ClimateEntityFeature.TARGET_TEMPERATURE
        | ClimateEntityFeature.TURN_ON
        | ClimateEntityFeature.TURN_OFF
    )
    _attr_target_temperature_step = 1

    def __init__(self, coordinator: AquaConnectCoordinator, page: str) -> None:
        super().__init__(coordinator, page)
        self._page = page
        self._key = next(
            (k for k in coordinator.keys if k.name == self._setpoint.heater and not k.shared), None
        )
        # ponytail: Hayward's usual 65-104 °F range; the controller enforces its own limits.
        celsius = self._setpoint.unit == "°C"
        self._attr_native_temperature_unit = (
            UnitOfTemperature.CELSIUS if celsius else UnitOfTemperature.FAHRENHEIT
        )
        self._attr_min_temp, self._attr_max_temp = (18, 40) if celsius else (65, 104)

    @property
    def _setpoint(self) -> Setpoint:
        return self.coordinator.setpoints[self._page]

    @property
    def native_current_temperature(self) -> float | None:
        reading = self.coordinator.reading(f"{self._setpoint.body} Temp")
        return reading.value if reading else None

    @property
    def native_target_temperature(self) -> float | None:
        return self._setpoint.value

    @property
    def hvac_mode(self) -> HVACMode | None:
        if self._setpoint.value is None:
            return HVACMode.OFF
        if self._key is None:
            return HVACMode.HEAT
        if (enabled := self.coordinator.is_on(self._key)) is None:
            return None
        return HVACMode.HEAT if enabled else HVACMode.OFF

    @property
    def hvac_action(self) -> HVACAction | None:
        if (mode := self.hvac_mode) in (None, HVACMode.OFF):
            return HVACAction.OFF if mode else None
        if self._key and self.coordinator.is_heating(self._key, self._setpoint.body):
            return HVACAction.HEATING
        return HVACAction.IDLE

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        if self._key is None:
            raise HomeAssistantError("This heater has no on/off button")
        if hvac_mode == HVACMode.HEAT and self._setpoint.value is None:
            raise HomeAssistantError(f"{self._page} is set to Off; choose a temperature first")
        await self.coordinator.async_set_state(self._key, hvac_mode == HVACMode.HEAT)

    async def async_set_temperature(self, **kwargs: Any) -> None:
        await self.coordinator.async_set_setpoint(self._page, round(kwargs[ATTR_TEMPERATURE]))
        if (mode := kwargs.get(ATTR_HVAC_MODE)) is not None:
            await self.async_set_hvac_mode(mode)
