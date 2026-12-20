"""Ombres portées (maison, arbres…) : un coefficient par position du soleil.

Le masque est une grille « azimut × hauteur du soleil » (azimut 0 = sud, + = ouest)
qui donne la part de production restante quand le soleil est à cet endroit du ciel
(1 = aucune ombre). Il a été appris sur l'historique réel du champ.

L'ombre ne coupe que le rayonnement direct : sous un ciel couvert, il n'y a presque
plus d'ombre à perdre. On pondère donc l'effet par l'indice de ciel prévu
k = rayonnement prévu / rayonnement par ciel clair :
    facteur = 1 - (1 - masque) × s,   s = 0 (ciel gris, k ≤ 0,2) … 1 (dégagé, k ≥ 0,8)
"""

from __future__ import annotations

import json
import logging
import math
from typing import Any

from .const import SHADING_K_GRAY, SHADING_K_SUNNY, SHADING_MAX_DISTANCE_KM
from .week import _sun, clear_sky_gti

_LOGGER = logging.getLogger(__name__)

MAX_ELEVATION = 70.0  # au-dessus : aucune ombre connue


def _distance_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = (
        math.sin((p2 - p1) / 2) ** 2
        + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    )
    return 2 * 6371.0 * math.asin(math.sqrt(a))


def load_mask(path: str, lat: float, lon: float) -> dict[str, Any] | None:
    """Charge le masque s'il a été appris à moins de SHADING_MAX_DISTANCE_KM d'ici."""
    try:
        with open(path, encoding="utf-8") as handle:
            mask = json.load(handle)
        distance = _distance_km(lat, lon, float(mask["lat"]), float(mask["lon"]))
        if distance > SHADING_MAX_DISTANCE_KM:
            _LOGGER.debug("Masque d'ombres trop éloigné (%.1f km) : ignoré", distance)
            return None
        mask["cells"] = {str(k): float(v) for k, v in mask["cells"].items()}
        mask["az_step"] = float(mask["az_step"])
        mask["el_step"] = float(mask["el_step"])
        return mask
    except (OSError, ValueError, KeyError, TypeError) as err:
        _LOGGER.debug("Masque d'ombres non chargé : %s", err)
        return None


def _cell(mask: dict[str, Any], az_index: int, el_index: int) -> float:
    az_step, el_step = mask["az_step"], mask["el_step"]
    return mask["cells"].get(f"{int(az_index * az_step)}|{int(el_index * el_step)}", 1.0)


def coefficient(mask: dict[str, Any], azimuth: float, elevation: float) -> float:
    """Part de production restante pour une position du soleil (interpolation entre
    les centres des cellules voisines, pour éviter les marches d'escalier)."""
    if elevation <= 0 or elevation >= MAX_ELEVATION:
        return 1.0
    az_step, el_step = mask["az_step"], mask["el_step"]
    x = azimuth / az_step - 0.5  # position par rapport aux centres de cellules
    y = elevation / el_step - 0.5
    x0, y0 = math.floor(x), math.floor(y)
    fx, fy = x - x0, y - y0
    v00, v10 = _cell(mask, x0, y0), _cell(mask, x0 + 1, y0)
    v01, v11 = _cell(mask, x0, y0 + 1), _cell(mask, x0 + 1, y0 + 1)
    # sous la première ligne (y0 = -1) la cellule est hors grille : on recopie la ligne 0
    if y0 < 0:
        v00, v10 = v01, v11
    value = (v00 * (1 - fx) + v10 * fx) * (1 - fy) + (v01 * (1 - fx) + v11 * fx) * fy
    return max(0.0, min(1.0, value))


def factor(
    mask: dict[str, Any],
    lat: float,
    lon: float,
    stamp: float,
    gti: float | None,
    tilt: float,
    azimuth: float,
) -> float:
    """Facteur à appliquer à la production à l'instant `stamp` (1 = pas d'ombre)."""
    if gti is None or gti <= 0:
        return 1.0
    cos_zenith, sun_az = _sun(lat, lon, stamp)
    if cos_zenith <= 0.02:
        return 1.0
    elevation = math.degrees(math.asin(min(1.0, cos_zenith)))
    m = coefficient(mask, sun_az, elevation)
    if m >= 0.999:
        return 1.0
    clear = clear_sky_gti(lat, lon, stamp, tilt, azimuth)
    if clear <= 1.0:
        return 1.0
    k = gti / clear
    s = max(0.0, min(1.0, (k - SHADING_K_GRAY) / (SHADING_K_SUNNY - SHADING_K_GRAY)))
    return 1.0 - (1.0 - m) * s


def slot_factors(
    mask: dict[str, Any],
    lat: float,
    lon: float,
    times: list[int],
    gti: list[float | None],
    tilt: float,
    azimuth: float,
    half_slot: float,
) -> list[float]:
    """Facteur d'ombre de chaque créneau (l'horodatage est la fin du créneau)."""
    return [
        factor(mask, lat, lon, t - half_slot, g, tilt, azimuth)
        for t, g in zip(times, gti)
    ]


def shade_hourly(
    mask: dict[str, Any],
    lat: float,
    lon: float,
    series: list[tuple[int, float | None]],
    tilt: float,
    azimuth: float,
) -> list[tuple[int, float | None]]:
    """Série horaire (horodatage = fin de l'heure) avec les ombres appliquées."""
    return [
        (t, None if v is None else v * factor(mask, lat, lon, t - 1800, v, tilt, azimuth))
        for t, v in series
    ]
