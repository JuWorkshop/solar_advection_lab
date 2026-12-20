"""Constantes de Solar Advection Lab."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

DOMAIN = "solar_advection_lab"

# Réglages généraux
CONF_LATITUDE = "latitude"
CONF_LONGITUDE = "longitude"
CONF_SCAN_INTERVAL = "scan_interval"
CONF_LOSS_FACTOR = "loss_factor"
CONF_ADVECTION = "advection_enabled"
CONF_ADVECTION_HORIZON = "advection_horizon"  # minutes
CONF_CALIBRATION = "calibration_enabled"
CONF_SHADING = "shading_enabled"
CONF_LEARN_EFFICIENCY = "learn_efficiency"  # rendement appris sur la production réelle
CONF_LEARN_SHADING = "learn_shading"  # masque d'ombres appris sur la production réelle
CONF_FILL_LOW_SUN = "fill_low_sun"  # complète le masque d'ombres à faible hauteur
CONF_PV_ENTITY = "pv_entity"  # puissance réelle de l'installation (W ou kW)
CONF_SOC_ENTITY = "soc_entity"  # niveau de la batterie (%), pour écarter les heures bridées
CONF_CHARGE_LIMIT_ENTITY = "charge_limit_entity"  # courant de charge maximal (A)

# Un « string » = un groupe de panneaux de même orientation
CONF_STRINGS = "strings"
CONF_STRING_ID = "id"
CONF_STRING_NAME = "name"
CONF_PEAK_POWER = "peak_power_wc"
CONF_TILT = "tilt"
CONF_AZIMUTH = "azimuth"
CONF_STRING = "string"  # champ de sélection d'un string dans les formulaires

DEFAULT_SCAN_INTERVAL = 900
DEFAULT_TILT = 30
DEFAULT_AZIMUTH = 0  # 0 = plein sud, -90 = est, +90 = ouest
DEFAULT_PEAK_POWER = 3000  # Wc, à adapter dans les options
DEFAULT_LOSS_FACTOR = 0.8
DEFAULT_STRING_NAME = "String 1"

# Valeurs par défaut (tilt / azimuth / peak servent aussi à lire l'ancienne
# configuration à un seul string)
DEFAULTS: dict[str, Any] = {
    CONF_SCAN_INTERVAL: DEFAULT_SCAN_INTERVAL,
    CONF_TILT: DEFAULT_TILT,
    CONF_AZIMUTH: DEFAULT_AZIMUTH,
    CONF_PEAK_POWER: DEFAULT_PEAK_POWER,
    CONF_LOSS_FACTOR: DEFAULT_LOSS_FACTOR,
    CONF_ADVECTION: True,
    CONF_ADVECTION_HORIZON: 120,
    CONF_CALIBRATION: True,
    CONF_SHADING: True,
    CONF_LEARN_EFFICIENCY: False,
    CONF_LEARN_SHADING: False,
    CONF_FILL_LOW_SUN: False,
}

# Advection : rayonnement satellite observé (Open-Meteo, DWD / EUMETSAT)
SATELLITE_URL = "https://satellite-api.open-meteo.com/v1/archive"
SATELLITE_MODEL = "satellite_radiation_seamless"
# Distances (km) des points d'observation placés au vent de chez soi
ADVECTION_DISTANCES_KM = (5, 10, 15, 20, 30, 40, 50, 60, 80)
MIN_WIND_KMH = 4.0  # en dessous, l'advection n'a pas de sens

# Calage automatique : compare le rayonnement satellite à celui prévu par AROME
CALIBRATION_CARRY = 0.7  # part de l'écart constaté reportée sur la suite
CALIBRATION_PRIOR_WH = 100.0  # poids (Wh/m²) de l'historique face aux mesures du jour
CALIBRATION_CARRY_NO_DATA = 0.25  # report de l'écart de la veille tant que le satellite n'a rien mesuré aujourd'hui
CALIBRATION_HISTORY_DAYS = 3  # nombre de jours récents utilisés

# Prévision à la semaine (J+2 à J+7) : ECMWF IFS 0.25° via Open-Meteo, en horaire
WEEK_URLS = (
    ("https://api.open-meteo.com/v1/forecast", {"models": "ecmwf_ifs025"}),
    ("https://api.open-meteo.com/v1/ecmwf", {}),  # repli si le premier est refusé
)
WEEK_DAYS = 8  # aujourd'hui + 7 jours
WEEK_REFRESH_S = 3600  # le modèle est mis à jour toutes les 6 h : 1 requête / heure
WEEK_MIN_HOURS = 22  # heures renseignées minimum pour accepter un jour

# Calage de la semaine : l'ECMWF surestime les jours gris. On mesure le ciel prévu
# par l'indice kt = énergie prévue / énergie par ciel clair, puis on applique un
# facteur qui vaut F_GRAY pour les jours gris et 1 pour les jours dégagés.
WEEK_CLEAR_SCALE = 1.45  # le modèle de ciel clair simplifié est ajusté sur un jour dégagé
WEEK_KT_GRAY = 0.30  # en dessous : jour gris
WEEK_KT_SUNNY = 0.50  # au-dessus : jour dégagé, aucune correction
WEEK_F_GRAY = 0.42  # facteur d'un jour gris (3 déc. : réel / ECMWF = 0,41)
WEEK_BIAS_CARRY = 0.5  # part de l'écart constaté reportée sur la suite
WEEK_BIAS_BOUNDS = (0.6, 1.6)
WEEK_HISTORY_DAYS = 3  # jours récents utilisés pour apprendre

API_URL = "https://api.open-meteo.com/v1/meteofrance"
# Le modèle HD ne fournit ni rayonnement ni nuages : on utilise AROME France
MODEL = "meteofrance_arome_france"
MINUTELY_VARIABLES = (
    "shortwave_radiation",
    "global_tilted_irradiance",
    "cloud_cover",
    "wind_speed_10m",
    "wind_direction_10m",
)

PLATFORMS = ["sensor"]


def resolve_strings(settings: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Retourne la liste des strings.

    Si aucune liste n'est enregistrée (ancienne configuration), on construit un
    unique string à partir des champs à plat puissance / inclinaison / azimut.
    """
    strings = settings.get(CONF_STRINGS)
    if strings:
        return [dict(s) for s in strings]
    return [
        {
            CONF_STRING_ID: "1",
            CONF_STRING_NAME: DEFAULT_STRING_NAME,
            CONF_PEAK_POWER: settings.get(CONF_PEAK_POWER, DEFAULT_PEAK_POWER),
            CONF_TILT: settings.get(CONF_TILT, DEFAULT_TILT),
            CONF_AZIMUTH: settings.get(CONF_AZIMUTH, DEFAULT_AZIMUTH),
        }
    ]

# Ombres portées : masque appris sur l'historique, fichier fourni avec l'intégration
SHADING_MASK_FILE = "shading_mask.json"
SHADING_MAX_DISTANCE_KM = 3.0  # le masque n'est appliqué que près du site où il a été appris
SHADING_K_GRAY = 0.2  # indice de ciel prévu en dessous duquel l'ombre ne compte plus
SHADING_K_SUNNY = 0.8  # au-dessus : l'ombre compte en entier

# Correction vers un ciel dégagé : quand le multiplicateur d'advection / de calage
# relève nettement la prévision, on repart du rayonnement par ciel clair sur les panneaux
ADV_BOOST_MIN = 1.15  # multiplicateur minimal pour déclencher la correction
ADV_KT_CAP = 1.05  # indice de ciel corrigé maximal
ADV_KT_GRAY = 0.35  # indice corrigé en dessous duquel on garde le multiplicateur
ADV_KT_SUNNY = 0.8  # au-dessus : on repart du ciel clair

# Garde-fou de demain : la prévision calée ne dépasse pas le plus haut des deux modèles
# (AROME, ECMWF calé) de plus de cette marge
TOMORROW_CAP_MARGIN = 1.15
