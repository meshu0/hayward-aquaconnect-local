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
- **Pool / Spa / Spillover mode** sensors. One physical button cycles these, so they are not
  switches. A "Next Mode" button exists but is disabled by default, because it can move valves.
- **Readings** from the display: temperatures, salt, chlorinator, filter speed, heater status.
  Each appears the first time the controller shows it, usually within a minute.
- **Mode**: Pool, Spa or Spillover, as one sensor.
- **Schedules**: the programmed run times, for example "10:15 AM – 10:00 PM at 80%", and
  **Next Change**, the time it next switches (the `action` attribute says on or off).
- **Menu readings**: chlorinator status and spa percentage, super chlorinate, flow switch, cell
  temperature, instant salt, software version.
- **Check System** and **System Messages**, for example "Low Salt".

## Good to know

- The buttons are toggles. A switch reads the current state, presses once only if needed, and
  waits for the controller to confirm. If it does not confirm, you get an error, never a second press.
- A blinking indicator counts as on. The `indicator` attribute shows `on`, `off` or `blink`.
- A reading becomes unknown after 10 minutes off the display (pool temperature with the pump off).
- The heater switch enables or disables the heater; it does not mean the heater is firing.
- Settings and schedules are read at startup and every 6 hours, diagnostics every hour. The
  controller's display shows the menu meanwhile (10-30 seconds each), and commands wait their turn.
  Press **Refresh Settings and Schedules** after changing something at the panel.
- The flow switch and cell temperature are therefore up to an hour old.
- Next Change follows the controller's own clock, and is only known for every-day timers. It is what
  the schedule will do; it does not know about manual changes at the panel.
- Schedules and chlorinator percentages can be read, not changed.
- The box has no password. Never expose it to the internet.
- After changing equipment names or configuration on the controller, reload the integration.

## Tests

`pip install pytest-homeassistant-custom-component && pytest`
