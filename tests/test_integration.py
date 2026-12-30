"""Runs the whole integration against a simulated AquaConnect."""

from pathlib import Path

import pytest
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM

from custom_components.aquaconnect_local import client as client_mod, coordinator as coordinator_mod
from custom_components.aquaconnect_local.client import AquaConnectClient, AquaConnectError, parse_setpoint, parse_status
from custom_components.aquaconnect_local.coordinator import (
    DOMAIN, Reading, Window, next_change, parse_cell, parse_message, parse_reading, parse_schedules,
)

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
        self.drop_right = 0  # ignore this many RIGHT presses on the third page
        self.drop_menu = 0  # ignore this many MENU presses made outside the title pages
        self.hijack = False  # someone presses RIGHT at the panel while we adjust
        self.drop_equipment = 0  # ignore this many equipment presses
        self.heater_auto, self.resting = True, False
        self.spa = False
        self.drop_presses = ()  # which presses to ignore, counted from 1
        self.blind_after = {}  # press number: how many readings then fail
        self.blind = 0
        self.pump = True
        self.check = "5"
        self.stuck = self.down = self.press_times_out = False

    MENUS = ("Default", "Settings", "Timers", "Diagnostic", "Configuration")

    # Copied from the real controller. [] marks the highlighted field.
    PAGES = {
        1: [
            ("VSP Speed Settings", "[+ to enter]"), ("Super Chlorinate", "[Off]"),
            ("Spa Chlorinator", "[5%]"), ("Pool Chlorinator", "[75%]"),
            ("Set Day and Time", "[Wednesday] 11:22A"), ("Teach Wireless:", "[+ to start]"),
        ],
        2: [
            ("Filter T1-all", "[10:15A] to 10:00P"), ("Filter T1-all", "10:15A to [10:00P]"),
            ("Filter T1-Spd1", "80%"),
            ("Filter T2-all", "[---] Off ---"), ("Filter T2-all", "--- Off [---]"),
            ("Filter T2-Spd2", "50%"),
            ("Spa-all", "[---] Off ---"), ("Spa-all", "--- Off [---]"),
            ("Super Chlorinate", "[21] hours"),
        ],
        3: [
            ("Chlorinator Off", "Percentage met"), ("Instant Salt", "0000 PPM[(+=save)]"),
            ("Flow Switch", "Flow"), ("Cell Temp Sensor", "79&#176F"),
            ("Water Sensor", "75&#176F"), ("Main Software", "Revision 4.47"),
        ],
    }

    def pages(self):
        heat = [(n, "[Off]" if v == 64 else f"[{v}&#176F]") for n, v in self.heat.items()]
        return (heat if self.menu == 1 else []) + self.PAGES.get(self.menu, [])

    def display(self):
        if self.menu == 0:
            return self.lcd
        if self.item == 0:
            return self.MENUS[self.menu % 5], "Menu"
        name, value = self.pages()[self.item - 1]
        assert name != "Teach Wireless:", "went past the clock into installer pages"
        return name, value.replace("[", '<span class="WBON">').replace("]", "</span>")

    def navigate(self, code):
        if self.drop_menu and code == "02" and self.item:
            self.drop_menu -= 1
            return
        if self.drop == code:
            self.drop = None
            return
        if code == "01" and self.item == 3 and self.drop_right:
            self.drop_right -= 1
            return
        if code == "02":
            # 5 is the "Default Menu" title page, before the normal rotation resumes
            self.menu, self.item = self.menu % 5 + 1, 0
        elif code == "01":
            self.item = (self.item + 1) % (len(self.pages()) + 1)
        else:
            name = self.pages()[self.item - 1][0] if self.item else None
            assert self.menu == 1 and name in self.heat, "adjusted something that is not a heater"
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
            self.blind = self.blind_after.get(len(self.presses), 0)
            if len(self.presses) in self.drop_presses:
                return ""
            if self.drop_equipment:
                self.drop_equipment -= 1
                return ""
            if body == "KeyId=13&":
                self.heater_auto = not self.heater_auto
                self.lcd = ("Heater1", "Auto Control" if self.heater_auto else "Manual Off")
            if body == "KeyId=07&":  # this controller alternates Pool and Spa, never Spillover
                self.spa = not self.spa
            if body == "KeyId=09&" and not self.stuck:
                self.lights = "S" if self.lights == "C" else "C"
            if self.press_times_out:
                raise AquaConnectError("timeout")
            return ""
        if self.blind:
            self.blind -= 1
            raise AquaConnectError("no reading")
        return page(*self.display(), f"{'E' if self.spa else 'T'}{'E' if self.pump else 'D'}{self.lights}{'T' if self.heater_auto and not self.resting else 'D'}4C33333{self.check}")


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
    monkeypatch.setattr(coordinator_mod, "WATER_SETTLE", 0)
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


async def setpoints(client):
    return [s.value for p in await client.read_menu("Settings") if (s := parse_setpoint(p))]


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


async def test_dropped_press_is_repeated_once(hass, entry, device):
    device.drop_equipment = 1
    await call(hass, "turn_on")
    assert len(device.presses) == 2 and device.lights == "S"
    device.stuck = True
    with pytest.raises(HomeAssistantError):
        await call(hass, "turn_off")
    assert len(device.presses) == 4


async def test_mode_select(hass, entry, device):
    entity = "select.aquaconnect_set_mode_pool_spa_spillover"

    async def select(option):
        await hass.services.async_call(
            "select", "select_option", {"entity_id": entity, "option": option}, blocking=True
        )

    assert hass.states.get(entity).state == "Pool"
    device.drop_equipment = 1
    await select("Spa")
    assert hass.states.get(entity).state == "Spa" and len(device.presses) == 2
    await select("Spa")
    assert len(device.presses) == 2
    assert hass.states.get(entity).attributes["options"] == ["Pool", "Spa"]
    keys = {k.name: k for k in entry.runtime_data.keys if k.shared}
    with pytest.raises(AquaConnectError, match="does not offer"):
        await entry.runtime_data.client.set_mode(list(keys.values()), keys["Spillover"])
    assert device.spa and len(device.presses) == 4  # came back to where it started


async def test_water_temperature_needs_flow_and_time(hass, entry, device, freezer, monkeypatch):
    monkeypatch.setattr(coordinator_mod, "WATER_SETTLE", 120)
    hass.config.units = US_CUSTOMARY_SYSTEM

    async def after(seconds, line1=None):
        if line1:
            device.lcd = (line1, "&nbsp;")
        freezer.tick(seconds)
        await hass.async_block_till_done(wait_background_tasks=True)
        device.menu = 0  # a due menu read may have run; the rotation then resumes
        await entry.runtime_data.async_refresh()
        await hass.async_block_till_done()
        return hass.states.get("sensor.aquaconnect_pool_temp")

    assert float((await after(121)).state) == 74
    device.pump = False
    pool = await after(2)  # still displayed, but no longer trustworthy
    assert pool.state == "unknown" and pool.attributes["last_reading"] == 74
    assert pool.attributes["last_measured"] is not None
    device.pump = True
    assert (await after(2, "Pool Temp 60&#176F")).state == "unknown"
    assert (await after(110)).state == "unknown"
    assert float((await after(12)).state) == 60
    device.spa = True
    assert (await after(2, "Spa Temp 61&#176F")).state == "unknown"
    assert hass.states.get("sensor.aquaconnect_spa_temp") is None
    assert (await after(121)).state == "unknown"
    assert float(hass.states.get("sensor.aquaconnect_spa_temp").state) == 61


@pytest.mark.parametrize(
    ("dropped", "blind", "presses", "error"),
    [
        ((), {}, 2, None),
        ((2, 3, 4), {}, 5, None),  # the way back is missed three times
        ((), {2: 6}, 2, None),  # readings fail after the way back
        ((), {1: 6}, 2, "may not"),  # readings fail after leaving: still returns
        ((1,), {}, 1, "may not"),  # never left
    ],
)
async def test_restart_spa_timer_always_ends_in_spa(
    hass, entry, device, dropped, blind, presses, error
):
    button = "button.aquaconnect_restart_spa_timer"

    async def press():
        await hass.services.async_call("button", "press", {"entity_id": button}, blocking=True)

    assert hass.states.get(button).state == "unavailable"  # in pool mode
    keys = [k for k in entry.runtime_data.keys if k.shared]
    with pytest.raises(AquaConnectError, match="Not in spa mode"):
        await entry.runtime_data.client.restart_spa(keys, keys[1])
    assert device.presses == []

    device.spa, device.drop_presses, device.blind_after = True, dropped, blind
    await entry.runtime_data.async_refresh()
    assert hass.states.get(button).state != "unavailable"
    if error:
        with pytest.raises(HomeAssistantError, match=error):
            await press()
    else:
        await press()
    assert device.spa and len(device.presses) == presses


async def test_heater_resting_at_temperature_is_still_on(hass, entry, device):
    hass.config.units = US_CUSTOMARY_SYSTEM
    heater, seen = "switch.aquaconnect_heater1", lambda: device.presses.count("KeyId=13&")

    async def show(*lcd):
        device.lcd = lcd
        await entry.runtime_data.async_refresh()
        pool = hass.states.get("climate.aquaconnect_pool_heater1")
        spa = hass.states.get("climate.aquaconnect_spa_heater1")
        return (hass.states.get(heater).state, pool.state, pool.attributes["hvac_action"],
                spa.attributes["hvac_action"])

    assert await show("Air Temp 58&#176F", "") == ("on", "heat", "heating", "idle")
    device.resting = True  # the light goes out at the set temperature
    assert await show("Air Temp 58&#176F", "") == ("on", "heat", "idle", "idle")
    await call(hass, "turn_on", heater)
    assert seen() == 0  # already enabled: nothing to press

    await call(hass, "turn_off", heater)  # must really disable it, although the light is out
    assert seen() == 1 and not device.heater_auto
    assert await show("Air Temp 58&#176F", "") == ("off", "off", "off", "off")
    await call(hass, "turn_off", heater)
    assert seen() == 1
    device.drop_equipment = 1
    await call(hass, "turn_on", heater)
    assert seen() == 3 and device.heater_auto
    assert await show("Air Temp 58&#176F", "") == ("on", "heat", "idle", "idle")


@pytest.mark.parametrize("believed", [True, False, None])
@pytest.mark.parametrize("auto", [True, False])
@pytest.mark.parametrize("want", [True, False])
async def test_heater_ends_as_asked_even_if_our_belief_is_wrong(entry, device, believed, auto, want):
    device.resting, device.heater_auto, device.lcd = True, auto, ("Salt Level", "3000 PPM")
    key = next(k for k in entry.runtime_data.keys if k.is_heater)
    status = await entry.runtime_data.client.set_heater(key, want, believed)
    if believed is not want:  # otherwise nothing is pressed, and the next page corrects us
        assert device.heater_auto is want and status.line1 == "Heater1"


async def test_check_system_ignores_short_flashes(hass, entry, device, freezer):
    async def state(check, seconds):
        device.check = check
        freezer.tick(seconds)
        await entry.runtime_data.async_refresh()
        return hass.states.get("binary_sensor.aquaconnect_check_system").state

    assert await state("3", 2) == "off"
    assert await state("5", 2) == "off"
    assert await state("5", 11) == "on"
    assert await state("3", 2) == "off"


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
    assert await setpoints(client) == [104, 86]
    device.drop = lost
    assert (await client.set_setpoint("Pool Heater1", 83)).value == 83
    assert device.heat == {"Spa Heater1": 104, "Pool Heater1": 83} and device.drop is None


@pytest.mark.parametrize("lost", [2, 15])
async def test_menu_is_left_even_if_exit_presses_are_lost(entry, device, lost):
    client = entry.runtime_data.client
    device.drop_menu = lost
    await client.read_menu("Settings")
    assert device.menu == (5 if lost == 2 else 1)  # 15 lost: stranded in Settings
    assert await setpoints(client) == [104, 86]  # not mistaken for a person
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


async def test_menus_schedule_and_mode(hass, entry, device, freezer):
    def state(name):
        return hass.states.get(f"sensor.aquaconnect_{name}")

    assert state("mode").state == "Pool"
    assert state("filter_schedule").state == "10:15 AM – 10:00 PM at 80%"
    assert state("spa_schedule").state == "Off"
    assert state("spa_next_change") is None
    assert state("chlorinator_status").state == "Chlorinator Off Percentage met"
    assert state("flow_switch").state == "Flow"
    assert state("super_chlorinate").state == "Off"
    assert float(state("super_chlorinate_duration").state) == 21
    assert float(state("spa_chlorinator").state) == 5
    assert float(state("instant_salt").state) == 0
    assert state("cell_temp") and state("controller_software").state == "4.47"
    assert state("filter_next_change").state == "unknown"  # clock not seen yet
    assert device.presses == []

    # The controller runs an hour ahead of us, so its 10:00 PM is our 9:00 PM.
    await hass.config.async_set_time_zone("America/Chicago")
    freezer.move_to("2026-12-30T17:18:40+00:00")  # Wednesday 11:18:40 AM in Chicago
    await hass.async_block_till_done(wait_background_tasks=True)
    device.menu = 0  # a due menu read may have run; the rotation then resumes
    device.lcd = ("Wednesday", "12:18P")
    await entry.runtime_data.async_refresh()
    change = state("filter_next_change")
    assert (change.state, change.attributes["action"]) == ("2026-12-31T03:00:00+00:00", "off")
    assert state("clock_offset").state == "60"
    device.lcd = ("Wednesday", "12:19P")  # one-minute jitter is ignored
    await entry.runtime_data.async_refresh()
    assert state("filter_next_change").state == change.state
    freezer.move_to("2026-12-31T03:00:05+00:00")
    await hass.async_block_till_done(wait_background_tasks=True)
    device.menu = 0  # a due menu read may have run; the rotation then resumes
    device.lcd = ("Salt Level", "2700 PPM")
    await entry.runtime_data.async_refresh()
    change = state("filter_next_change")
    assert (change.state, change.attributes["action"]) == ("2026-12-31T15:15:00+00:00", "on")


async def test_failed_menu_read_is_retried_soon_then_rarely(entry, freezer, monkeypatch):
    coordinator, reads = entry.runtime_data, []

    async def fail(menu):
        reads.append(menu)
        raise AquaConnectError("dropped")

    async def reads_after(seconds):
        reads.clear()
        freezer.tick(seconds)
        await coordinator.async_refresh_menus()
        return reads.count("Timers")

    monkeypatch.setattr(coordinator.client, "read_menu", fail)
    with pytest.raises(HomeAssistantError, match="Diagnostic, Settings, Timers"):
        await coordinator.async_reread_menus()
    assert await reads_after(30) == 0
    assert await reads_after(30) == 1
    assert await reads_after(60) == 0
    assert await reads_after(900) == 1


@pytest.mark.parametrize(("lost", "readable"), [(4, True), (5, False)])
async def test_several_lost_presses_in_a_row(entry, device, lost, readable):
    client = entry.runtime_data.client
    device.drop_right = lost
    if readable:
        assert len(parse_schedules(await client.read_menu("Timers"))["Filter"]) == 1
    else:
        with pytest.raises(AquaConnectError, match="no effect"):
            await client.read_menu("Timers")
    assert device.menu == 5  # the menus were left either way


async def test_command_interrupts_menu_reading(hass, entry, device, freezer):
    coordinator, items = entry.runtime_data, []
    refresh = hass.async_create_task(coordinator.async_reread_menus())
    while not (device.menu == 2 and device.item == 4):  # well into the Timers menu
        await client_mod.asyncio.sleep(0)
    command = hass.async_create_task(call(hass, "turn_on"))
    while not command.done():
        items.append((device.menu, device.item))
        await client_mod.asyncio.sleep(0)
    await command
    assert device.lights == "S" and len(device.presses) == 1
    assert max(i for m, i in items if m == 2) <= 6 and device.menu == 5  # stopped early, and left
    with pytest.raises(HomeAssistantError, match="Interrupted"):
        await refresh
    await coordinator.async_refresh_menus()  # too soon: more commands may follow
    assert "Timers" not in coordinator._menu_due
    freezer.tick(coordinator_mod.MENU_QUIET + 1)
    await coordinator.async_refresh_menus()
    assert coordinator._menu_due.keys() == coordinator_mod.MENU_REFRESH.keys()


async def test_menus_are_left_alone_while_someone_uses_them(entry, device):
    device.menu, device.item = 2, 2  # editing a filter time at the panel
    with pytest.raises(AquaConnectError, match="Someone"):
        await entry.runtime_data.client.read_menu("Settings")
    assert (device.menu, device.item) == (2, 2)


def test_next_change():
    night = Window("all", 22 * 60, 6 * 60)
    assert next_change([night], 23 * 60) == (7 * 60, False)
    assert next_change([night], 12 * 60) == (10 * 60, True)
    joined = [night, Window("all", 6 * 60, 8 * 60)]  # back to back: no change at 6:00
    assert next_change(joined, 23 * 60) == (9 * 60, False)
    assert next_change([Window("M-F", 0, 60)], 0) is None and next_change([], 0) is None
    pages = [parse_status(page("Aux1-M-F", "12:00A to 12:30P", "TEST4C333333"))]
    assert parse_schedules(pages) == {"Aux1": [Window("M-F", 0, 750)]}


def test_parsing():
    status = parse_status(page("Pool Temp 74&#176F", "&nbsp;", "TEST4C333336"))
    assert (status.line1, status.line2, status.leds[4], status.check_system) == ("Pool Temp 74°F", "", "on", True)
    assert not parse_status(page("a", "b", "TEST4C333333")).check_system
    assert parse_reading("Filter Speed", "80% Speed1")[1].value == 80
    assert parse_reading("Filter Speed", "Off")[1].value == 0
    assert parse_reading("Spa-CountDn", "3:45 remaining") == ("Spa Time Remaining", Reading(225, "min"))
    assert parse_cell(parse_status(page("-28.17V -2.99A", "76&#176F 3000 PPM", "TEST4C333333"))) == {
        "Cell Voltage": Reading(28.17, "V"), "Cell Current": Reading(2.99, "A"),
    }
    assert parse_reading("Wednesday", "10:18A") is None
    assert parse_message("Filter", "VSP Comm Error") == "Filter: VSP Comm Error"
    assert parse_message("Lights", "Turned On") is None
    with pytest.raises(AquaConnectError):
        parse_status("<html>nope</html>")
