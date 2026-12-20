"""Capteurs de Solar Advection Lab (totaux et par string)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    DEGREE,
    PERCENTAGE,
    UnitOfEnergy,
    UnitOfIrradiance,
    UnitOfPower,
    UnitOfSpeed,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import CONF_STRING_ID, CONF_STRING_NAME, CONF_STRINGS, DOMAIN
from .coordinator import SolarAdvectionConfigEntry, SolarAdvectionCoordinator


@dataclass(frozen=True, kw_only=True)
class SolarSensorDescription(SensorEntityDescription):
    """Description d'un capteur avec sa fonction de lecture."""

    value_fn: Callable[[dict[str, Any]], float | str | None]
    attrs_fn: Callable[[dict[str, Any]], dict[str, Any]] | None = None


STATUS_LABELS = {
    "ok": "actif",
    "wind_too_low": "vent trop faible",
    "night": "nuit",
    "unavailable": "indisponible",
    "disabled": "désactivé",
}


def _pct(value: float | None) -> int | None:
    """Indice de ciel (0 à 1) en pourcentage."""
    return None if value is None else round(value * 100)


# Capteurs communs : météo et totaux de tous les strings
GLOBAL_SENSORS: tuple[SolarSensorDescription, ...] = (
    SolarSensorDescription(
        key="arome_radiation",  # clé conservée pour ne pas orpheliner l'ancien capteur
        name="Rayonnement horizontal",
        native_unit_of_measurement=UnitOfIrradiance.WATTS_PER_SQUARE_METER,
        device_class=SensorDeviceClass.IRRADIANCE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        value_fn=lambda d: d["current"]["ghi"],
    ),
    SolarSensorDescription(
        key="power_now",
        name="Puissance estimée",
        native_unit_of_measurement=UnitOfPower.WATT,
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        value_fn=lambda d: d["total"]["power"],
        attrs_fn=lambda d: {"forecast": d["total"]["forecast"]},
    ),
    SolarSensorDescription(
        key="power_adv_now",
        name="Puissance estimée (advection)",
        native_unit_of_measurement=UnitOfPower.WATT,
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        value_fn=lambda d: d["total_adv"]["power"],
        attrs_fn=lambda d: {"forecast": d["total_adv"]["forecast"]},
    ),
    SolarSensorDescription(
        key="power_adv_1h",
        name="Puissance dans 1 h (advection)",
        native_unit_of_measurement=UnitOfPower.WATT,
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        value_fn=lambda d: d["total_adv"]["power_1h"],
    ),
    SolarSensorDescription(
        key="energy_remaining_adv",
        name="Production restante aujourd'hui (advection)",
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        device_class=SensorDeviceClass.ENERGY,
        suggested_display_precision=2,
        value_fn=lambda d: d["total_adv"]["energy_remaining_today"],
    ),
    SolarSensorDescription(
        key="sky_index_home",
        name="Indice de ciel observé (satellite)",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        value_fn=lambda d: _pct(d["advection"]["kt_home"]),
    ),
    SolarSensorDescription(
        key="sky_index_upwind",
        name="Indice de ciel au vent (satellite)",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        value_fn=lambda d: _pct(d["advection"]["kt_upwind"]),
    ),
    SolarSensorDescription(
        key="advection_status",
        name="Statut advection",
        value_fn=lambda d: STATUS_LABELS.get(
            d["advection"]["status"], d["advection"]["status"]
        ),
        attrs_fn=lambda d: {"points": d["advection"]["points"]},
    ),
    SolarSensorDescription(
        key="energy_today",
        name="Production prévue aujourd'hui",
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        device_class=SensorDeviceClass.ENERGY,
        suggested_display_precision=2,
        value_fn=lambda d: d["total"]["energy_today"],
    ),
    SolarSensorDescription(
        key="energy_remaining_today",
        name="Production restante aujourd'hui",
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        device_class=SensorDeviceClass.ENERGY,
        suggested_display_precision=2,
        value_fn=lambda d: d["total"]["energy_remaining_today"],
    ),
    SolarSensorDescription(
        key="energy_tomorrow",
        name="Production prévue demain",
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        device_class=SensorDeviceClass.ENERGY,
        suggested_display_precision=2,
        value_fn=lambda d: d["total"]["energy_tomorrow"],
    ),
    SolarSensorDescription(
        key="cloud_cover",
        name="Couverture nuageuse",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        value_fn=lambda d: d["current"]["cloud"],
    ),
    SolarSensorDescription(
        key="wind_speed",
        name="Vitesse du vent",
        native_unit_of_measurement=UnitOfSpeed.KILOMETERS_PER_HOUR,
        device_class=SensorDeviceClass.WIND_SPEED,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        value_fn=lambda d: d["current"]["wind_speed"],
    ),
    SolarSensorDescription(
        key="wind_direction",
        name="Direction du vent",
        native_unit_of_measurement=DEGREE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        value_fn=lambda d: d["current"]["wind_dir"],
    ),
)


def _week_value(d: dict[str, Any], key: str) -> float | None:
    week = d.get("week")
    return None if not week else week.get(key)


def _week_attrs(d: dict[str, Any], key: str) -> dict[str, Any]:
    week = d.get("week") or {}
    return {
        "date": week.get(f"date_{key}"),
        "modele": week.get("model"),
        "prevision_brute_kwh": week.get(f"raw_{key}"),
        "indice_ciel_prevu": week.get(f"kt_{key}"),
        "facteur_applique": week.get(f"factor_{key}"),
    }


# Production calée sur le satellite, facteurs de calage et prévision à la semaine
EXTRA_SENSORS: tuple[SolarSensorDescription, ...] = (
    SolarSensorDescription(
        key="energy_today_adv",
        name="Production prévue aujourd'hui (calée)",
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        device_class=SensorDeviceClass.ENERGY,
        suggested_display_precision=2,
        value_fn=lambda d: d["total_adv"]["energy_today"],
    ),
    SolarSensorDescription(
        key="energy_tomorrow_adv",
        name="Production prévue demain (calée)",
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        device_class=SensorDeviceClass.ENERGY,
        suggested_display_precision=2,
        value_fn=lambda d: d["total_adv"]["energy_tomorrow"],
        attrs_fn=lambda d: d.get("tomorrow_check"),
    ),
    SolarSensorDescription(
        key="bias_today",
        name="Facteur de calage aujourd'hui",
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=2,
        value_fn=lambda d: d["calibration"]["today"],
        attrs_fn=lambda d: {
            "actif": d["calibration"]["enabled"],
            "jours": d["calibration"]["days"],
        },
    ),
    SolarSensorDescription(
        key="shading_now",
        name="Facteur d'ombre",
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=2,
        value_fn=lambda d: d["shading"]["now"],
        attrs_fn=lambda d: {
            "actif": d["shading"]["active"],
            "active_dans_les_reglages": d["shading"]["enabled"],
            "cellules_ombrees": d["shading"]["cells"],
            "completion_basse_active": d["shading"]["learning"]["fill"],
            "cellules_completees": d["shading"]["learning"]["cells_filled"],
            "apprentissage_actif": d["shading"]["learning"]["enabled"],
            "mesures_retenues": d["shading"]["learning"]["samples"],
            "cellules_mesurees": d["shading"]["learning"]["cells_learned"],
            "cellules_modifiees": d["shading"]["learning"]["cells_changed"],
        },
    ),
    SolarSensorDescription(
        key="efficiency_used",
        name="Rendement utilisé",
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=3,
        value_fn=lambda d: d["efficiency"]["used"],
        attrs_fn=lambda d: {
            "apprentissage_actif": d["efficiency"]["enabled"],
            "regle_manuellement": d["efficiency"]["configured"],
            "appris": d["efficiency"]["learned"],
            "rapport_brut_reel_sur_attendu": d["efficiency"]["raw"],
            "heures_retenues": d["efficiency"]["hours"],
            "jours": d["efficiency"]["days"],
            "entite_production": d["efficiency"]["entity"],
        },
    ),
    SolarSensorDescription(
        key="bias_tomorrow",
        name="Facteur de calage demain",
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=2,
        value_fn=lambda d: d["calibration"]["tomorrow"],
    ),
    *(
        SolarSensorDescription(
            key=f"week_j{k}",
            name=f"Production prévue J+{k}",
            native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
            device_class=SensorDeviceClass.ENERGY,
            suggested_display_precision=2,
            value_fn=lambda d, k=k: _week_value(d, f"j{k}"),
            attrs_fn=lambda d, k=k: _week_attrs(d, f"j{k}"),
        )
        for k in range(2, 8)
    ),
    SolarSensorDescription(
        key="week_total",
        name="Production prévue 7 jours (demain à J+7)",
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        device_class=SensorDeviceClass.ENERGY,
        suggested_display_precision=1,
        value_fn=lambda d: _week_value(d, "total"),
        attrs_fn=lambda d: {
            "jours_inclus": (d.get("week") or {}).get("days_included"),
            "modele": (d.get("week") or {}).get("model"),
            "correctif_appris": (d.get("week") or {}).get("bias"),
        },
    ),
)


def _plus(d: dict[str, Any], *keys: str) -> Any:
    """Valeur SAL+ (None si SAL+ n'a pas abouti à cette mise à jour)."""
    value: Any = d.get("plus")
    for key in keys:
        value = None if not isinstance(value, dict) else value.get(key)
    return value


def _plus_advection_attrs(d: dict[str, Any]) -> dict[str, Any]:
    wind = _plus(d, "wind") or {}
    return {
        "points": _plus(d, "advection", "points"),
        "vent_source": wind.get("source"),
        "vent_kmh": None if wind.get("speed") is None else round(wind["speed"], 1),
        "vent_direction": None if wind.get("dir") is None else round(wind["dir"]),
        "calage_aujourdhui": _plus(d, "calibration", "today"),
        "calage_demain": _plus(d, "calibration", "tomorrow"),
    }


# SAL+ : même calcul que la production calée, avec les correctifs (voir coordinator._PlusVariant)
PLUS_SENSORS: tuple[SolarSensorDescription, ...] = (
    SolarSensorDescription(
        key="power_plus_now",
        name="Puissance estimée (SAL+)",
        native_unit_of_measurement=UnitOfPower.WATT,
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        value_fn=lambda d: _plus(d, "total_adv", "power"),
        attrs_fn=lambda d: {"forecast": _plus(d, "total_adv", "forecast")},
    ),
    SolarSensorDescription(
        key="power_plus_1h",
        name="Puissance dans 1 h (SAL+)",
        native_unit_of_measurement=UnitOfPower.WATT,
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        value_fn=lambda d: _plus(d, "total_adv", "power_1h"),
    ),
    SolarSensorDescription(
        key="energy_today_plus",
        name="Production prévue aujourd'hui (SAL+)",
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        device_class=SensorDeviceClass.ENERGY,
        suggested_display_precision=2,
        value_fn=lambda d: _plus(d, "total_adv", "energy_today"),
    ),
    SolarSensorDescription(
        key="energy_remaining_plus",
        name="Production restante aujourd'hui (SAL+)",
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        device_class=SensorDeviceClass.ENERGY,
        suggested_display_precision=2,
        value_fn=lambda d: _plus(d, "total_adv", "energy_remaining_today"),
    ),
    SolarSensorDescription(
        key="energy_tomorrow_plus",
        name="Production prévue demain (SAL+)",
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        device_class=SensorDeviceClass.ENERGY,
        suggested_display_precision=2,
        value_fn=lambda d: _plus(d, "total_adv", "energy_tomorrow"),
        attrs_fn=lambda d: _plus(d, "tomorrow_check"),
    ),
    SolarSensorDescription(
        key="sky_index_upwind_plus",
        name="Indice de ciel au vent (SAL+)",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        value_fn=lambda d: _pct(_plus(d, "advection", "kt_upwind")),
    ),
    SolarSensorDescription(
        key="advection_plus_status",
        name="Statut advection (SAL+)",
        value_fn=lambda d: None
        if _plus(d, "advection", "status") is None
        else STATUS_LABELS.get(_plus(d, "advection", "status"), _plus(d, "advection", "status")),
        attrs_fn=_plus_advection_attrs,
    ),
)


def _string_descriptions(
    strings: list[dict[str, Any]],
) -> list[SolarSensorDescription]:
    """Quatre capteurs par string : rayonnement, puissance, énergie jour et demain."""
    descriptions: list[SolarSensorDescription] = []
    for s in strings:
        sid = str(s[CONF_STRING_ID])
        name = str(s[CONF_STRING_NAME])
        descriptions += [
            SolarSensorDescription(
                key=f"string_{sid}_gti",
                name=f"{name} rayonnement",
                native_unit_of_measurement=UnitOfIrradiance.WATTS_PER_SQUARE_METER,
                device_class=SensorDeviceClass.IRRADIANCE,
                state_class=SensorStateClass.MEASUREMENT,
                suggested_display_precision=0,
                value_fn=lambda d, sid=sid: d["strings"][sid]["gti"],
            ),
            SolarSensorDescription(
                key=f"string_{sid}_power",
                name=f"{name} puissance estimée",
                native_unit_of_measurement=UnitOfPower.WATT,
                device_class=SensorDeviceClass.POWER,
                state_class=SensorStateClass.MEASUREMENT,
                suggested_display_precision=0,
                value_fn=lambda d, sid=sid: d["strings"][sid]["power"],
                attrs_fn=lambda d, sid=sid: {
                    "forecast": d["strings"][sid]["forecast"]
                },
            ),
            SolarSensorDescription(
                key=f"string_{sid}_energy_today",
                name=f"{name} production prévue aujourd'hui",
                native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
                device_class=SensorDeviceClass.ENERGY,
                suggested_display_precision=2,
                value_fn=lambda d, sid=sid: d["strings"][sid]["energy_today"],
            ),
            SolarSensorDescription(
                key=f"string_{sid}_energy_tomorrow",
                name=f"{name} production prévue demain",
                native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
                device_class=SensorDeviceClass.ENERGY,
                suggested_display_precision=2,
                value_fn=lambda d, sid=sid: d["strings"][sid]["energy_tomorrow"],
            ),
        ]
    return descriptions


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SolarAdvectionConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Crée les capteurs et retire ceux des strings supprimés."""
    coordinator = entry.runtime_data
    descriptions = [
        *GLOBAL_SENSORS,
        *EXTRA_SENSORS,
        *PLUS_SENSORS,
        *_string_descriptions(coordinator.settings[CONF_STRINGS]),
    ]

    # Supprime les capteurs devenus orphelins (string supprimé, ancien capteur)
    expected = {f"{entry.entry_id}_{d.key}" for d in descriptions}
    registry = er.async_get(hass)
    for registered in er.async_entries_for_config_entry(registry, entry.entry_id):
        if registered.unique_id not in expected:
            registry.async_remove(registered.entity_id)

    async_add_entities(
        SolarAdvectionSensor(coordinator, entry, description)
        for description in descriptions
    )


class SolarAdvectionSensor(CoordinatorEntity[SolarAdvectionCoordinator], SensorEntity):
    """Capteur générique piloté par une description."""

    entity_description: SolarSensorDescription
    _attr_has_entity_name = True
    # La série de prévision est volumineuse : on ne la stocke pas dans l'historique
    _unrecorded_attributes = frozenset({"forecast"})

    def __init__(
        self,
        coordinator: SolarAdvectionCoordinator,
        entry: SolarAdvectionConfigEntry,
        description: SolarSensorDescription,
    ) -> None:
        super().__init__(coordinator)
        self.entity_description = description
        self._attr_unique_id = f"{entry.entry_id}_{description.key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name="Solar Advection Lab",
            manufacturer="Open-Meteo / Météo-France AROME",
            entry_type=DeviceEntryType.SERVICE,
        )

    @property
    def native_value(self) -> float | str | None:
        """Valeur courante."""
        if not self.coordinator.data:
            return None
        try:
            return self.entity_description.value_fn(self.coordinator.data)
        except (KeyError, TypeError):
            return None

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Série de prévision (capteurs de puissance) ou points d'observation."""
        attrs_fn = self.entity_description.attrs_fn
        if attrs_fn is None or not self.coordinator.data:
            return None
        try:
            return attrs_fn(self.coordinator.data)
        except (KeyError, TypeError):
            return None
