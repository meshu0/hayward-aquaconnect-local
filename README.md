# Hayward AquaConnect Local

Home Assistant integration for the discontinued Hayward AquaConnect Home Network box
(AQ-CO-HOMENET). It talks only to the box on your own network, never to Hayward's cloud.
Not affiliated with or endorsed by Hayward.

## Install

1. In HACS, open ⋮ → Custom repositories, add
   `https://github.com/meshu0/hayward-aquaconnect-local` as an **Integration**, then download it.
   (Without HACS: copy `custom_components/aquaconnect_local` into `config/custom_components`.)
2. Restart Home Assistant.
3. Settings → Devices & services → Add integration → **Hayward AquaConnect Local**.
4. Enter the box's IP address. Give it a DHCP reservation so the address does not change.

## What you get

Equipment is read from the box, so there is nothing to map.

- **Switches** for everything with its own button (Filter, Lights, Heater, Valve, Aux...).
- **Pool and spa thermostats** with current and target temperature. Off/Heat is the heater's own
  button, so if the pool and spa share a heater, turning one off turns off both.
- **Pool / Spa / Spillover mode** sensors, one for each.
- **Readings** from the display: temperatures, salt, chlorinator, filter speed, heater status.
  Each appears the first time the controller shows it, usually within a minute.
- **Set Mode**: choose Pool or Spa. The controller stops the pump while the valves move, and
  it can take a few minutes to settle.
- **Mode**: the current mode, as a sensor. In spa mode, **Spa Time Remaining** shows the
  controller's spa countdown.
- **Restart Spa Timer**: gives a spa session its full time again, by leaving spa mode for about a second.
  The pump and heater pause for about 35 seconds. Tested on one pool, where the pump stops while the valves
  turn ("Filter Off Valve Change" enabled); without that setting it could pump spa water into the pool.
- **Schedules**: the programmed run times, for example "10:15 AM – 10:00 PM at 80%", and
  **Next Change**, the time it next switches (the `action` attribute says on or off).
- **Menu readings**: chlorinator status, cell voltage and current, spa percentage, super chlorinate, flow switch, cell
  temperature, instant salt, software version.
- **Check System** and **System Messages**, for example "Low Salt".

## Good to know

- Requires Home Assistant 2026.12 or newer.
- The buttons are toggles, and the box ignores some presses. A switch reads the current state, presses
  only if needed, and waits for the controller to confirm. It presses once more only after 4 seconds
  without any change, then gives an error.
- Check System must stay lit for 10 seconds to count; the light can flash briefly without a message.
- A blinking indicator counts as on. The `indicator` attribute shows `on`, `off` or `blink`.
- One sensor in the pipe measures both pool and spa. Each temperature is therefore known only while the
  pump runs in that mode, starting 2 minutes after a change. The `last_reading` and `last_measured`
  attributes keep the previous good value.
- Other readings become unknown after 10 minutes off the display.
- The heater switch means enabled ("Auto Control") or not ("Manual Off"). An enabled heater rests at the
  set temperature; the thermostat then shows idle instead of heating. After a restart the switch can be
  unknown for a minute or two, until the controller's display shows the heater.
- Settings and schedules are read at startup and every 6 hours, diagnostics every hour. The
  controller's display shows the menu meanwhile (10-30 seconds each). A command interrupts this, and takes a few seconds longer.
  Press **Refresh Settings and Schedules** after changing something at the panel.
- The flow switch and cell temperature are therefore up to an hour old.
- Next Change follows the controller's own clock, and is only known for every-day timers. It is what
  the schedule will do; it does not know about manual changes at the panel.
- Schedules and chlorinator percentages can be read, not changed.
- The box has no password. Never expose it to the internet.
- After changing equipment names or configuration on the controller, reload the integration.

## Tests

`pip install pytest-homeassistant && pytest`
