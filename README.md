# Hayward AquaConnect Local

Home Assistant integration for the discontinued Hayward AquaConnect Home Network box
(AQ-CO-HOMENET). It talks only to the box on your own network, never to Hayward's cloud.

## Install

1. Copy `custom_components/aquaconnect_local` into your Home Assistant `config/custom_components`.
   (HACS cannot install from a private repository. If this one is made public, add it under
   HACS → ⋮ → Custom repositories as an **Integration** instead.)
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
- **Check System** and **System Messages**, for example "Low Salt".

## Good to know

- The buttons are toggles. A switch reads the current state, presses once only if needed, and
  waits for the controller to confirm. If it does not confirm, you get an error, never a second press.
- A blinking indicator counts as on. The `indicator` attribute shows `on`, `off` or `blink`.
- A reading becomes unknown after 10 minutes off the display (pool temperature with the pump off).
- The heater switch enables or disables the heater; it does not mean the heater is firing.
- Target temperatures live in the Settings menu. They are read at startup and every 6 hours, and
  changing one takes a few seconds per visit; the controller's display shows the menu meanwhile.
- Not included: chlorinator percentage and schedules.
- The box has no password. Never expose it to the internet.
- After changing equipment names or configuration on the controller, reload the integration.

## Tests

`pip install pytest-homeassistant-custom-component && pytest`
