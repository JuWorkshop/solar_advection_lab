"""Intégration Solar Advection Lab."""

from __future__ import annotations

from typing import Any

from homeassistant.core import HomeAssistant

from .const import CONF_STRINGS, DEFAULTS, PLATFORMS, resolve_strings
from .coordinator import SolarAdvectionConfigEntry, SolarAdvectionCoordinator


def _settings(entry: SolarAdvectionConfigEntry) -> dict[str, Any]:
    """Fusionne défauts, données initiales et options (les options gagnent)."""
    merged: dict[str, Any] = {**DEFAULTS, **entry.data, **entry.options}
    merged[CONF_STRINGS] = resolve_strings(merged)
    return merged


async def async_setup_entry(
    hass: HomeAssistant, entry: SolarAdvectionConfigEntry
) -> bool:
    """Mise en route depuis une config entry."""
    coordinator = SolarAdvectionCoordinator(hass, entry, _settings(entry))
    await coordinator.async_config_entry_first_refresh()

    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    # Recharge l'intégration quand les options sont modifiées
    entry.async_on_unload(entry.add_update_listener(_async_options_updated))
    return True


async def _async_options_updated(
    hass: HomeAssistant, entry: SolarAdvectionConfigEntry
) -> None:
    """Applique les nouvelles options en rechargeant l'entrée."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(
    hass: HomeAssistant, entry: SolarAdvectionConfigEntry
) -> bool:
    """Décharge l'entrée."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
