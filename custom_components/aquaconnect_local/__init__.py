"""Hayward AquaConnect, controlled entirely over the local network."""

from homeassistant.const import CONF_HOST, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import async_track_time_interval

from .client import AquaConnectClient, AquaConnectError
from .coordinator import MENU_CHECK, AquaConnectConfigEntry, AquaConnectCoordinator

PLATFORMS = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.CLIMATE,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SWITCH,
]


async def async_setup_entry(hass: HomeAssistant, entry: AquaConnectConfigEntry) -> bool:
    client = AquaConnectClient(async_get_clientsession(hass), entry.data[CONF_HOST])
    try:
        keys = await client.keys()
    except AquaConnectError as err:
        raise ConfigEntryNotReady(str(err)) from err
    if not keys:
        raise ConfigEntryNotReady("The device did not list any equipment")
    entry.runtime_data = AquaConnectCoordinator(hass, entry, client, keys)
    await entry.runtime_data.async_config_entry_first_refresh()
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    refresh = entry.runtime_data.async_refresh_menus
    entry.async_create_background_task(hass, refresh(), "aquaconnect menus")
    entry.async_on_unload(async_track_time_interval(hass, refresh, MENU_CHECK))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: AquaConnectConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
