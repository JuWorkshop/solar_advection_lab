"""Config flow et options flow (multi-string) de Solar Advection Lab."""

from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.core import callback
from homeassistant.helpers import selector

from .const import (
    CONF_ADVECTION,
    CONF_ADVECTION_HORIZON,
    CONF_AZIMUTH,
    CONF_CALIBRATION,
    CONF_SHADING,
    CONF_CHARGE_LIMIT_ENTITY,
    CONF_LEARN_EFFICIENCY,
    CONF_FILL_LOW_SUN,
    CONF_LEARN_SHADING,
    CONF_PV_ENTITY,
    CONF_SOC_ENTITY,
    CONF_LATITUDE,
    CONF_LONGITUDE,
    CONF_LOSS_FACTOR,
    CONF_PEAK_POWER,
    CONF_SCAN_INTERVAL,
    CONF_STRING,
    CONF_STRING_ID,
    CONF_STRING_NAME,
    CONF_STRINGS,
    CONF_TILT,
    DEFAULT_AZIMUTH,
    DEFAULT_PEAK_POWER,
    DEFAULT_TILT,
    DEFAULTS,
    DOMAIN,
    resolve_strings,
)

OPTIONAL_ENTITIES = (CONF_PV_ENTITY, CONF_SOC_ENTITY, CONF_CHARGE_LIMIT_ENTITY)

_Number = selector.NumberSelector
_NumberConfig = selector.NumberSelectorConfig
_Mode = selector.NumberSelectorMode


def _peak_selector() -> Any:
    return _Number(
        _NumberConfig(
            min=100, max=100000, step=10, mode=_Mode.BOX, unit_of_measurement="Wc"
        )
    )


def _tilt_selector() -> Any:
    return _Number(
        _NumberConfig(min=0, max=90, step=1, mode=_Mode.SLIDER, unit_of_measurement="°")
    )


def _azimuth_selector() -> Any:
    return _Number(
        _NumberConfig(
            min=-180, max=180, step=1, mode=_Mode.SLIDER, unit_of_measurement="°"
        )
    )


def _loss_selector() -> Any:
    return _Number(_NumberConfig(min=0.1, max=1.0, step=0.01, mode=_Mode.SLIDER))


def _scan_selector() -> Any:
    return _Number(
        _NumberConfig(
            min=60, max=3600, step=60, mode=_Mode.BOX, unit_of_measurement="s"
        )
    )


def _user_schema(defaults: dict[str, Any]) -> vol.Schema:
    """Première configuration : position, premier string et réglages généraux."""
    return vol.Schema(
        {
            vol.Required(CONF_LATITUDE, default=defaults[CONF_LATITUDE]): vol.Coerce(
                float
            ),
            vol.Required(CONF_LONGITUDE, default=defaults[CONF_LONGITUDE]): vol.Coerce(
                float
            ),
            vol.Required(
                CONF_PEAK_POWER, default=defaults[CONF_PEAK_POWER]
            ): _peak_selector(),
            vol.Required(CONF_TILT, default=defaults[CONF_TILT]): _tilt_selector(),
            vol.Required(
                CONF_AZIMUTH, default=defaults[CONF_AZIMUTH]
            ): _azimuth_selector(),
            vol.Required(
                CONF_LOSS_FACTOR, default=defaults[CONF_LOSS_FACTOR]
            ): _loss_selector(),
            vol.Required(
                CONF_SCAN_INTERVAL, default=defaults[CONF_SCAN_INTERVAL]
            ): _scan_selector(),
        }
    )


def _general_schema(defaults: dict[str, Any]) -> vol.Schema:
    """Réglages généraux modifiables."""
    return vol.Schema(
        {
            vol.Required(
                CONF_LOSS_FACTOR, default=defaults[CONF_LOSS_FACTOR]
            ): _loss_selector(),
            vol.Required(
                CONF_SCAN_INTERVAL, default=defaults[CONF_SCAN_INTERVAL]
            ): _scan_selector(),
            vol.Required(
                CONF_CALIBRATION, default=defaults[CONF_CALIBRATION]
            ): selector.BooleanSelector(),
            vol.Required(
                CONF_ADVECTION, default=defaults[CONF_ADVECTION]
            ): selector.BooleanSelector(),
            vol.Required(
                CONF_SHADING, default=defaults[CONF_SHADING]
            ): selector.BooleanSelector(),
            vol.Required(
                CONF_LEARN_EFFICIENCY, default=defaults[CONF_LEARN_EFFICIENCY]
            ): selector.BooleanSelector(),
            vol.Required(
                CONF_FILL_LOW_SUN, default=defaults[CONF_FILL_LOW_SUN]
            ): selector.BooleanSelector(),
            vol.Required(
                CONF_LEARN_SHADING, default=defaults[CONF_LEARN_SHADING]
            ): selector.BooleanSelector(),
            **{
                vol.Optional(
                    key, description={"suggested_value": defaults.get(key)}
                ): selector.EntitySelector(
                    selector.EntitySelectorConfig(domain="sensor")
                )
                for key in OPTIONAL_ENTITIES
            },
            vol.Required(
                CONF_ADVECTION_HORIZON, default=defaults[CONF_ADVECTION_HORIZON]
            ): _Number(
                _NumberConfig(
                    min=30,
                    max=180,
                    step=15,
                    mode=_Mode.SLIDER,
                    unit_of_measurement="min",
                )
            ),
        }
    )


def _string_schema(defaults: dict[str, Any]) -> vol.Schema:
    """Caractéristiques d'un string."""
    return vol.Schema(
        {
            vol.Required(
                CONF_STRING_NAME, default=defaults[CONF_STRING_NAME]
            ): selector.TextSelector(),
            vol.Required(
                CONF_PEAK_POWER, default=defaults[CONF_PEAK_POWER]
            ): _peak_selector(),
            vol.Required(CONF_TILT, default=defaults[CONF_TILT]): _tilt_selector(),
            vol.Required(
                CONF_AZIMUTH, default=defaults[CONF_AZIMUTH]
            ): _azimuth_selector(),
        }
    )


def _string_picker_schema(strings: list[dict[str, Any]]) -> vol.Schema:
    """Liste déroulante pour choisir un string."""
    return vol.Schema(
        {
            vol.Required(CONF_STRING): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=[
                        selector.SelectOptionDict(
                            value=str(s[CONF_STRING_ID]), label=str(s[CONF_STRING_NAME])
                        )
                        for s in strings
                    ],
                    mode=selector.SelectSelectorMode.DROPDOWN,
                )
            )
        }
    )


class SolarAdvectionLabConfigFlow(ConfigFlow, domain=DOMAIN):
    """Configuration initiale."""

    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        """Retourne le flux d'options (bouton « Configurer »)."""
        return SolarAdvectionLabOptionsFlow()

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Première étape : position, premier string, réglages généraux."""
        if user_input is not None:
            return self.async_create_entry(title="Solar Advection Lab", data=user_input)

        defaults = {
            **DEFAULTS,
            CONF_LATITUDE: self.hass.config.latitude,
            CONF_LONGITUDE: self.hass.config.longitude,
        }
        return self.async_show_form(step_id="user", data_schema=_user_schema(defaults))


class SolarAdvectionLabOptionsFlow(OptionsFlow):
    """Menu d'options : réglages généraux et gestion des strings."""

    _edit_id: str | None = None

    def _current(self) -> dict[str, Any]:
        """Options complètes actuelles (strings déjà résolus)."""
        merged = {**DEFAULTS, **self.config_entry.data, **self.config_entry.options}
        return {
            CONF_SCAN_INTERVAL: merged[CONF_SCAN_INTERVAL],
            CONF_LOSS_FACTOR: merged[CONF_LOSS_FACTOR],
            CONF_ADVECTION: merged[CONF_ADVECTION],
            CONF_ADVECTION_HORIZON: merged[CONF_ADVECTION_HORIZON],
            CONF_CALIBRATION: merged[CONF_CALIBRATION],
            CONF_SHADING: merged[CONF_SHADING],
            CONF_LEARN_EFFICIENCY: merged[CONF_LEARN_EFFICIENCY],
            CONF_FILL_LOW_SUN: merged[CONF_FILL_LOW_SUN],
            CONF_LEARN_SHADING: merged[CONF_LEARN_SHADING],
            **{k: merged[k] for k in OPTIONAL_ENTITIES if merged.get(k)},
            CONF_STRINGS: resolve_strings(merged),
        }

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Menu principal."""
        return self.async_show_menu(
            step_id="init",
            menu_options=["general", "add_string", "edit_string", "remove_string"],
        )

    async def async_step_general(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Réglages généraux."""
        current = self._current()
        if user_input is not None:
            current.update(user_input)
            # Une entité effacée dans le formulaire n'est pas renvoyée : on la retire
            for key in OPTIONAL_ENTITIES:
                if not user_input.get(key):
                    current.pop(key, None)
            return self.async_create_entry(data=current)
        return self.async_show_form(
            step_id="general", data_schema=_general_schema(current)
        )

    async def async_step_add_string(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ajoute un string."""
        current = self._current()
        strings = current[CONF_STRINGS]
        if user_input is not None:
            next_id = str(max((int(s[CONF_STRING_ID]) for s in strings), default=0) + 1)
            strings.append({CONF_STRING_ID: next_id, **user_input})
            return self.async_create_entry(data=current)

        defaults = {
            CONF_STRING_NAME: f"String {len(strings) + 1}",
            CONF_PEAK_POWER: DEFAULT_PEAK_POWER,
            CONF_TILT: DEFAULT_TILT,
            CONF_AZIMUTH: DEFAULT_AZIMUTH,
        }
        return self.async_show_form(
            step_id="add_string", data_schema=_string_schema(defaults)
        )

    async def async_step_edit_string(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choix du string à modifier."""
        current = self._current()
        if user_input is not None:
            self._edit_id = str(user_input[CONF_STRING])
            return await self.async_step_edit_string_details()
        return self.async_show_form(
            step_id="edit_string",
            data_schema=_string_picker_schema(current[CONF_STRINGS]),
        )

    async def async_step_edit_string_details(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Modification des caractéristiques du string choisi."""
        current = self._current()
        target = next(
            (s for s in current[CONF_STRINGS] if str(s[CONF_STRING_ID]) == self._edit_id),
            None,
        )
        if target is None:
            return self.async_abort(reason="unknown_string")
        if user_input is not None:
            target.update(user_input)
            return self.async_create_entry(data=current)
        return self.async_show_form(
            step_id="edit_string_details", data_schema=_string_schema(target)
        )

    async def async_step_remove_string(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Supprime un string (il en faut toujours au moins un)."""
        current = self._current()
        strings = current[CONF_STRINGS]
        if len(strings) <= 1:
            return self.async_abort(reason="last_string")
        if user_input is not None:
            removed = str(user_input[CONF_STRING])
            current[CONF_STRINGS] = [
                s for s in strings if str(s[CONF_STRING_ID]) != removed
            ]
            return self.async_create_entry(data=current)
        return self.async_show_form(
            step_id="remove_string", data_schema=_string_picker_schema(strings)
        )
