"""Config flow: gateways are only imported from the YAML configuration."""

from __future__ import annotations

from typing import Any

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_HOST, CONF_NAME, CONF_PORT

from .const import DOMAIN


class DaliConfigFlow(ConfigFlow, domain=DOMAIN):
    """Create the config entry of a gateway found in the YAML."""

    VERSION = 2

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Explain that the configuration is in the YAML."""
        return self.async_abort(
            reason="yaml_only", description_placeholders={"domain": DOMAIN}
        )

    async def async_step_import(self, import_data: dict[str, Any]) -> ConfigFlowResult:
        """Create the entry of a new gateway."""
        await self.async_set_unique_id(
            f"{import_data[CONF_HOST]}:{import_data[CONF_PORT]}"
        )
        self._abort_if_unique_id_configured()
        return self.async_create_entry(title=import_data[CONF_NAME], data=import_data)
