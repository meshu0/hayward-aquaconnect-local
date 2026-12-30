"""Setup: one field, the device's address."""

from __future__ import annotations

import re
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_HOST
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .client import AquaConnectClient, AquaConnectError
from .coordinator import DOMAIN


class AquaConnectConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def _check(self, host: str) -> str | None:
        """Return an error key, or None if an AquaConnect answers at this address."""
        if not re.fullmatch(r"[A-Za-z0-9._-]+(:\d{1,5})?", host):
            return "invalid_host"
        client = AquaConnectClient(async_get_clientsession(self.hass), host)
        try:
            keys = await client.keys()
            if keys:
                await client.status()
        except AquaConnectError:
            return "cannot_connect"
        return None if keys else "not_aquaconnect"

    async def _form(self, step_id: str, user_input: dict[str, Any] | None):
        errors = {}
        host = ""
        if user_input is not None:
            host = re.sub(r"^https?://", "", user_input[CONF_HOST].strip(), flags=re.I)
            host = host.split("/")[0].lower()
            self._async_abort_entries_match({CONF_HOST: host})
            if not (error := await self._check(host)):
                return host, None
            errors["base"] = error
        elif step_id == "reconfigure":
            host = self._get_reconfigure_entry().data[CONF_HOST]
        return host, self.async_show_form(
            step_id=step_id,
            data_schema=vol.Schema({vol.Required(CONF_HOST, default=host or vol.UNDEFINED): str}),
            errors=errors,
        )

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        host, form = await self._form("user", user_input)
        return form or self.async_create_entry(title="AquaConnect", data={CONF_HOST: host})

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        host, form = await self._form("reconfigure", user_input)
        return form or self.async_update_reload_and_abort(
            self._get_reconfigure_entry(), data_updates={CONF_HOST: host}
        )
