"""Config flow: one entry for each gateway, one subentry for each lamp."""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    ConfigSubentryData,
    ConfigSubentryFlow,
    SubentryFlowResult,
)
from homeassistant.const import (
    CONF_HOST,
    CONF_LIGHTS,
    CONF_NAME,
    CONF_PORT,
    CONF_SCAN_INTERVAL,
    CONF_SLAVE,
    CONF_TIMEOUT,
    CONF_UNIQUE_ID,
)
from homeassistant.core import callback
from homeassistant.helpers import config_validation as cv, selector
import voluptuous as vol

from .const import (
    CONF_ADDRESS,
    CONF_COLOR_MODE,
    CONF_FORCED_DEVICE_TYPE,
    CONF_MAX_KELVIN,
    CONF_MIN_KELVIN,
    CONF_SWITCH_CONSTRAINT,
    DEFAULT_MAX_KELVIN,
    DEFAULT_MIN_KELVIN,
    DEFAULT_NAME,
    DEFAULT_PORT,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    LEGACY_MAX_KELVIN,
    LEGACY_MIN_KELVIN,
    MAX_ADDRESS,
    MIN_SCAN_INTERVAL,
    SUBENTRY_LAMP,
    SUPPORTED_COLOR_MODES,
)
from .resi_client import ResiClient, ResiCommandError, ResiConnectionError
from .resi_gateway import ResiGateway

_LOGGER = logging.getLogger(__name__)

GATEWAY_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_NAME, default=DEFAULT_NAME): cv.string,
        vol.Required(CONF_HOST): cv.string,
        vol.Required(CONF_PORT, default=DEFAULT_PORT): cv.port,
    }
)


def _number(minimum: int, maximum: int, unit: str | None = None) -> vol.All:
    config = selector.NumberSelectorConfig(
        min=minimum, max=maximum, step=1, mode=selector.NumberSelectorMode.BOX
    )
    if unit:
        config["unit_of_measurement"] = unit
    return vol.All(selector.NumberSelector(config), vol.Coerce(int))


LAMP_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_NAME): cv.string,
        vol.Required(CONF_ADDRESS): _number(0, MAX_ADDRESS),
        vol.Required(CONF_COLOR_MODE, default="brightness"): selector.SelectSelector(
            selector.SelectSelectorConfig(
                options=list(SUPPORTED_COLOR_MODES),
                mode=selector.SelectSelectorMode.DROPDOWN,
                translation_key=CONF_COLOR_MODE,
            )
        ),
        vol.Required(CONF_MIN_KELVIN, default=DEFAULT_MIN_KELVIN): _number(
            1000, 20000, "K"
        ),
        vol.Required(CONF_MAX_KELVIN, default=DEFAULT_MAX_KELVIN): _number(
            1000, 20000, "K"
        ),
        vol.Required(CONF_SCAN_INTERVAL, default=DEFAULT_SCAN_INTERVAL): _number(
            MIN_SCAN_INTERVAL, 3600, "s"
        ),
        vol.Optional(CONF_SWITCH_CONSTRAINT): selector.EntitySelector(
            selector.EntitySelectorConfig(
                domain=["switch", "input_boolean", "binary_sensor", "light"]
            )
        ),
        vol.Optional(CONF_FORCED_DEVICE_TYPE): _number(0, 255),
    }
)


async def _async_check_gateway(host: str, port: int) -> str | None:
    """Return the error key, or None when a RESI gateway replies."""
    client = ResiClient(host, port)
    try:
        await client.connect()
    except ResiConnectionError:
        return "cannot_connect"
    try:
        await ResiGateway(client).version()
    except ResiConnectionError:
        return "no_reply"
    except ResiCommandError:
        # It does not know the command, but it speaks the protocol.
        return None
    finally:
        await client.close()
    return None


class DaliConfigFlow(ConfigFlow, domain=DOMAIN):
    """Add or change a gateway."""

    VERSION = 1

    @classmethod
    @callback
    def async_get_supported_subentry_types(
        cls, config_entry: ConfigEntry
    ) -> dict[str, type[ConfigSubentryFlow]]:
        """Return the subentries of a gateway."""
        return {SUBENTRY_LAMP: LampSubentryFlow}

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Add a gateway."""
        errors: dict[str, str] = {}
        if user_input is not None:
            host, port = user_input[CONF_HOST].strip().lower(), user_input[CONF_PORT]
            await self.async_set_unique_id(f"{host}:{port}")
            self._abort_if_unique_id_configured()
            if error := await _async_check_gateway(host, port):
                errors["base"] = error
            else:
                return self.async_create_entry(
                    title=user_input[CONF_NAME],
                    data={CONF_HOST: host, CONF_PORT: port},
                )
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(GATEWAY_SCHEMA, user_input),
            errors=errors,
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Change name or network address of a gateway."""
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            host, port = user_input[CONF_HOST].strip().lower(), user_input[CONF_PORT]
            unique_id = f"{host}:{port}"
            if unique_id != entry.unique_id:
                await self.async_set_unique_id(unique_id)
                self._abort_if_unique_id_configured()
            # The gateway may accept a single client: free it for the check.
            if runtime := getattr(entry, "runtime_data", None):
                await runtime.gateway.client.close()
            if error := await _async_check_gateway(host, port):
                errors["base"] = error
            else:
                self.hass.config_entries.async_update_entry(
                    entry,
                    title=user_input[CONF_NAME],
                    unique_id=unique_id,
                    data={**entry.data, CONF_HOST: host, CONF_PORT: port},
                )
                return self.async_abort(reason="reconfigure_successful")
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(
                GATEWAY_SCHEMA, user_input or {CONF_NAME: entry.title, **entry.data}
            ),
            errors=errors,
        )

    async def async_step_import(self, import_data: dict[str, Any]) -> ConfigFlowResult:
        """Import a gateway and its lamps from the version 1 YAML."""
        host, port = import_data[CONF_HOST].lower(), import_data[CONF_PORT]
        await self.async_set_unique_id(f"{host}:{port}")
        self._abort_if_unique_id_configured()
        lamps: dict[str, ConfigSubentryData] = {}
        for light in import_data[CONF_LIGHTS]:
            lamp = _import_lamp(light)
            if (unique_id := str(lamp["unique_id"])) in lamps:
                _LOGGER.error(
                    "Lamp %s not imported: unique_id %s is used twice",
                    light[CONF_NAME],
                    unique_id,
                )
                continue
            lamps[unique_id] = lamp
        return self.async_create_entry(
            title=import_data[CONF_NAME],
            data={
                CONF_HOST: host,
                CONF_PORT: port,
                CONF_TIMEOUT: import_data[CONF_TIMEOUT],
            },
            subentries=list(lamps.values()),
        )


def _import_lamp(light: dict[str, Any]) -> ConfigSubentryData:
    """Convert a YAML lamp, keeping the unique_id that version 1 gave it."""
    color_mode = light[CONF_COLOR_MODE]
    if color_mode not in SUPPORTED_COLOR_MODES:
        _LOGGER.warning(
            "Lamp %s: color mode %s was never implemented, using brightness",
            light[CONF_NAME],
            color_mode,
        )
        color_mode = "brightness"
    data = {
        CONF_ADDRESS: light[CONF_SLAVE],
        CONF_COLOR_MODE: color_mode,
        CONF_MIN_KELVIN: LEGACY_MIN_KELVIN,
        CONF_MAX_KELVIN: LEGACY_MAX_KELVIN,
        CONF_SCAN_INTERVAL: max(light[CONF_SCAN_INTERVAL], MIN_SCAN_INTERVAL),
    }
    for key in (CONF_SWITCH_CONSTRAINT, CONF_FORCED_DEVICE_TYPE):
        if light.get(key) is not None:
            data[key] = light[key]
    legacy_id = f"{light[CONF_NAME]}_{light[CONF_SLAVE]}".lower().replace(" ", "_")
    return ConfigSubentryData(
        data=data,
        subentry_type=SUBENTRY_LAMP,
        title=light[CONF_NAME],
        unique_id=light.get(CONF_UNIQUE_ID, legacy_id),
    )


class LampSubentryFlow(ConfigSubentryFlow):
    """Add or change a lamp."""

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Add a lamp."""
        entry = self._get_entry()
        errors = self._validate(user_input)
        if user_input is not None and not errors:
            data = dict(user_input)
            name, address = data.pop(CONF_NAME), data[CONF_ADDRESS]
            used = {subentry.unique_id for subentry in entry.subentries.values()}
            unique_id, suffix = f"{entry.entry_id}_{address}", 1
            while unique_id in used:
                # A lamp created here was later moved to another address.
                suffix += 1
                unique_id = f"{entry.entry_id}_{address}_{suffix}"
            return self.async_create_entry(title=name, data=data, unique_id=unique_id)
        return self._show_form("user", user_input, errors)

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Change a lamp; the entity stays the same."""
        subentry = self._get_reconfigure_subentry()
        errors = self._validate(user_input, subentry.subentry_id)
        if user_input is not None and not errors:
            data = dict(user_input)
            name = data.pop(CONF_NAME)
            return self.async_update_and_abort(
                self._get_entry(), subentry, title=name, data=data
            )
        return self._show_form(
            "reconfigure",
            user_input or {CONF_NAME: subentry.title, **subentry.data},
            errors,
        )

    def _validate(
        self, user_input: dict[str, Any] | None, current: str | None = None
    ) -> dict[str, str]:
        if user_input is None:
            return {}
        errors: dict[str, str] = {}
        if any(
            subentry.data[CONF_ADDRESS] == user_input[CONF_ADDRESS]
            for subentry in self._get_entry().subentries.values()
            if subentry.subentry_id != current
        ):
            errors[CONF_ADDRESS] = "address_in_use"
        if user_input[CONF_MIN_KELVIN] >= user_input[CONF_MAX_KELVIN]:
            errors[CONF_MAX_KELVIN] = "invalid_kelvin_range"
        return errors

    def _show_form(
        self, step_id: str, values: dict[str, Any] | None, errors: dict[str, str]
    ) -> SubentryFlowResult:
        return self.async_show_form(
            step_id=step_id,
            data_schema=self.add_suggested_values_to_schema(LAMP_SCHEMA, values),
            errors=errors,
        )
