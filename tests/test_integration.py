"""Runs the whole integration against a simulated AquaConnect."""

from pathlib import Path

import pytest
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM

from custom_components.aquaconnect_local import client as client_mod
from custom_components.aquaconnect_local.client import AquaConnectClient, AquaConnectError, parse_status
from custom_components.aquaconnect_local.coordinator import DOMAIN, parse_message, parse_reading

INDEX = (Path(__file__).parent / "index.html").read_text(encoding="latin-1")


def page(line1, line2, leds):
    return f"<html><body> {line1} xxx {line2} xxx\r\n {leds}xxx </body></html>"


class Device:
    """Lights are the high nibble of the third LED character: C = off, S = on."""

    def __init__(self):
        self.index, self.lights, self.presses = INDEX, "C", []
        self.lcd = ("Pool Temp 74&#176F", "&nbsp;")
        self.menu = self.item = 0
        self.heat = {"Spa Heater1": 104, "Pool Heater1": 86}
        self.drop = None  # ignore the next press of this key
        self.drop_menu = 0  # ignore this many MENU presses made outside the title pages
        self.hijack = False  # someone presses RIGHT at the panel while we adjust
        self.stuck = self.down = self.press_times_out = False

    MENUS = ("Default", "Settings", "Timers", "Diagnostic", "Configuration")

    def display(self):
        if self.menu == 0:
            return self.lcd
        if self.menu != 1 or self.item == 0:
            return self.MENUS[self.menu % 5], "Menu"
        name = (*self.heat, "VSP Speed Settings")[self.item - 1]
        value = self.heat.get(name, "+ to enter")
        value = {64: "Off"}.get(value, f"{value}&#176F" if name in self.heat else value)
        return name, f'<span class="WBON">{value}</span>'

    def navigate(self, code):
        if self.drop_menu and code == "02" and self.item:
            self.drop_menu -= 1
            return
        if self.drop == code:
            self.drop = None
            return
        if code == "02":
            # 5 is the "Default Menu" title page, before the normal rotation resumes
            self.menu, self.item = self.menu % 5 + 1, 0
        elif code == "01":
            self.item = (self.item + 1) % 4
        else:
            name = (None, *self.heat, None)[self.item]
            assert self.menu == 1 and name, "adjusted something that is not a heater"
            self.heat[name] = min(104, max(64, self.heat[name] + (1 if code == "06" else -1)))
            if self.hijack:
                self.item += 1

    async def request(self, _client, method, path, body=None):
        if self.down:
            raise AquaConnectError("down")
        if method == "GET":
            return self.index
        if body.startswith("KeyId="):
            if body[6:8] in ("01", "02", "05", "06"):
                self.navigate(body[6:8])
                return ""
            self.presses.append(body)
            if body == "KeyId=09&" and not self.stuck:
                self.lights = "S" if self.lights == "C" else "C"
            if self.press_times_out:
                raise AquaConnectError("timeout")
            return ""
        return page(*self.display(), f"TE{self.lights}T4C333335")


@pytest.fixture
def device(monkeypatch):
    dev = Device()

    async def request(self, *args):
        return await dev.request(self, *args)

    real_sleep = client_mod.asyncio.sleep

    async def no_sleep(_):
        await real_sleep(0)

    monkeypatch.setattr(AquaConnectClient, "_request", request)
    monkeypatch.setattr(client_mod.asyncio, "sleep", no_sleep)
    return dev


@pytest.fixture
async def entry(hass, device):
    flow = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    done = await hass.config_entries.flow.async_configure(
        flow["flow_id"], {"host": " http://10.0.0.5/ "}
    )
    assert done["type"] == "create_entry" and done["data"] == {"host": "10.0.0.5"}
    await hass.async_block_till_done(wait_background_tasks=True)
    assert device.menu == 5  # setpoints were read, then the menus were left
    device.menu = 0  # the real controller resumes its rotation after a few seconds
    return done["result"]


async def call(hass, service, entity="switch.aquaconnect_lights"):
    await hass.services.async_call("switch", service, {"entity_id": entity}, blocking=True)


async def test_equipment_is_discovered(hass, entry):
    states = {s.entity_id: s.state for s in hass.states.async_all()}
    switches = {k.removeprefix("switch.aquaconnect_"): v for k, v in states.items() if k[:6] == "switch"}
    assert switches == {
        "filter": "on", "lights": "off", "heater1": "on",
        "valve3": "off", "aux1": "off", "aux2": "off",
    }
    assert states["binary_sensor.aquaconnect_pool_mode"] == "on"
    assert states["binary_sensor.aquaconnect_spa_mode"] == "off"
    assert states["binary_sensor.aquaconnect_check_system"] == "on"
    assert states["sensor.aquaconnect_system_messages"] == "Check System"
    assert float(states["sensor.aquaconnect_pool_temp"]) == 74 or hass.config.units.temperature_unit == "°C"
    button = er.async_get(hass).async_get("button.aquaconnect_next_mode_pool_spa_spillover")
    assert button.disabled


async def test_sensors_appear_as_pages_rotate(hass, entry, device):
    coordinator = entry.runtime_data
    for device.lcd in (("Salt Level", "2700 PPM"), ("Check System", "Low Salt"), ("Heater1", "Auto Control")):
        await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert float(hass.states.get("sensor.aquaconnect_salt_level").state) == 2700
    assert hass.states.get("sensor.aquaconnect_system_messages").state == "Low Salt"
    assert hass.states.get("sensor.aquaconnect_heater1_status").state == "Auto Control"
    assert coordinator.reading("Pool Temp").value == 74  # kept while other pages show


async def test_switch_presses_once_and_only_when_needed(hass, entry, device):
    await call(hass, "turn_on")
    assert device.presses == ["KeyId=09&"]
    assert hass.states.get("switch.aquaconnect_lights").state == "on"
    await call(hass, "turn_on")
    assert len(device.presses) == 1
    device.press_times_out = True  # landed, but the reply was lost
    await call(hass, "turn_off")
    assert len(device.presses) == 2
    assert hass.states.get("switch.aquaconnect_lights").state == "off"


async def test_ignored_press_is_an_error_and_is_not_repeated(hass, entry, device):
    device.stuck = True
    with pytest.raises(HomeAssistantError):
        await call(hass, "turn_on")
    assert len(device.presses) == 1


async def set_temp(hass, body, temperature, **extra):
    data = {"entity_id": f"climate.aquaconnect_{body}_heater1", "temperature": temperature, **extra}
    await hass.services.async_call("climate", "set_temperature", data, blocking=True)


async def test_thermostats(hass, entry, device):
    hass.config.units = US_CUSTOMARY_SYSTEM
    await entry.runtime_data.async_refresh()
    pool = hass.states.get("climate.aquaconnect_pool_heater1")
    assert (pool.state, pool.attributes["temperature"], pool.attributes["current_temperature"]) == ("heat", 86, 74)
    assert hass.states.get("climate.aquaconnect_spa_heater1").attributes["temperature"] == 104
    assert device.presses == []  # reading setpoints touched no equipment

    await set_temp(hass, "pool", 82)
    assert device.heat == {"Spa Heater1": 104, "Pool Heater1": 82}
    assert hass.states.get("climate.aquaconnect_pool_heater1").attributes["temperature"] == 82
    await set_temp(hass, "spa", 100)
    assert device.heat == {"Spa Heater1": 100, "Pool Heater1": 82}
    assert device.menu == 5

    device.heat["Pool Heater1"] = 64  # shown as Off
    await set_temp(hass, "pool", 66)
    assert device.heat["Pool Heater1"] == 66


@pytest.mark.parametrize("lost", ["01", "02", "05"])
async def test_lost_menu_press_is_repeated(entry, device, lost):
    client = entry.runtime_data.client
    device.menu, device.drop = 5, lost  # also starts on the lingering Default title
    assert [s.value for s in await client.setpoints()] == [104, 86]
    device.drop = lost
    assert (await client.set_setpoint("Pool Heater1", 83)).value == 83
    assert device.heat == {"Spa Heater1": 104, "Pool Heater1": 83} and device.drop is None


@pytest.mark.parametrize("lost", [2, 6])
async def test_menu_is_left_even_if_exit_presses_are_lost(entry, device, lost):
    client = entry.runtime_data.client
    device.drop_menu = lost
    await client.setpoints()
    assert device.menu == (5 if lost == 2 else 1)  # 6 lost: stranded in Settings
    assert [s.value for s in await client.setpoints()] == [104, 86]  # not mistaken for a person
    assert device.menu == 5


async def test_adjusting_stops_if_the_page_changes(hass, entry, device):
    hass.config.units = US_CUSTOMARY_SYSTEM
    device.hijack = True
    with pytest.raises(HomeAssistantError):
        await set_temp(hass, "spa", 100)
    assert device.heat == {"Spa Heater1": 103, "Pool Heater1": 86}  # one press, then stopped


async def test_outage_recovery_and_unload(hass, entry, device):
    device.down = True
    await entry.runtime_data.async_refresh()
    assert hass.states.get("switch.aquaconnect_lights").state == "unavailable"
    device.down = False
    await entry.runtime_data.async_refresh()
    assert hass.states.get("switch.aquaconnect_lights").state == "off"
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize(
    ("host", "index", "down", "error"),
    [
        ("10.0.0.5", "<html>router</html>", False, "not_aquaconnect"),
        ("10.0.0.5", INDEX, True, "cannot_connect"),
        ("a b?c", INDEX, False, "invalid_host"),
    ],
)
async def test_bad_address(hass, device, host, index, down, error):
    device.index, device.down = index, down
    flow = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    result = await hass.config_entries.flow.async_configure(flow["flow_id"], {"host": host})
    assert result["errors"] == {"base": error}


async def test_reconfigure(hass, entry):
    flow = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "reconfigure", "entry_id": entry.entry_id}
    )
    result = await hass.config_entries.flow.async_configure(flow["flow_id"], {"host": "10.0.0.6"})
    await hass.async_block_till_done()
    assert result["reason"] == "reconfigure_successful" and entry.data["host"] == "10.0.0.6"


def test_parsing():
    status = parse_status(page("Pool Temp 74&#176F", "&nbsp;", "TEST4C333336"))
    assert (status.line1, status.line2, status.leds[4], status.check_system) == ("Pool Temp 74°F", "", "on", True)
    assert not parse_status(page("a", "b", "TEST4C333333")).check_system
    assert parse_reading("Filter Speed", "80% Speed1")[1].value == 80
    assert parse_reading("Wednesday", "10:18A") is None
    assert parse_message("Filter", "VSP Comm Error") == "Filter: VSP Comm Error"
    assert parse_message("Lights", "Turned On") is None
    with pytest.raises(AquaConnectError):
        parse_status("<html>nope</html>")
