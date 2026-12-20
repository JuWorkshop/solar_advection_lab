"""Prévision à la semaine (J+2 à J+7) avec le modèle ECMWF IFS d'Open-Meteo."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime, timezone
import logging
import math
from typing import Any

import aiohttp

from .const import WEEK_CLEAR_SCALE, WEEK_DAYS, WEEK_MIN_HOURS, WEEK_URLS

_LOGGER = logging.getLogger(__name__)


async def async_fetch_hourly_gti(
    session: Any, lat: float, lon: float, tilt: float, azimuth: float
) -> list[tuple[int, float | None]] | None:
    """Rayonnement sur panneaux horaire pour toute la semaine, ou None."""
    for url, extra in WEEK_URLS:
        params = {
            "latitude": round(lat, 4),
            "longitude": round(lon, 4),
            "hourly": "global_tilted_irradiance",
            "tilt": tilt,
            "azimuth": azimuth,
            "timezone": "auto",
            "timeformat": "unixtime",
            "forecast_days": WEEK_DAYS,
            **extra,
        }
        try:
            async with session.get(
                url, params=params, timeout=aiohttp.ClientTimeout(total=20)
            ) as response:
                if response.status != 200:
                    _LOGGER.debug("Semaine : HTTP %s sur %s", response.status, url)
                    continue
                payload = await response.json()
            hourly = payload["hourly"]
            return [
                (int(t), None if v is None else float(v))
                for t, v in zip(hourly["time"], hourly["global_tilted_irradiance"])
            ]
        except (aiohttp.ClientError, TimeoutError, KeyError, TypeError, ValueError) as err:
            _LOGGER.debug("Semaine : échec sur %s : %s", url, err)
    return None


def _sun(lat: float, lon: float, ts: float) -> tuple[float, float]:
    """(cosinus du zénith, azimut en degrés depuis le sud, + vers l'ouest), formules NOAA."""
    d = datetime.fromtimestamp(ts, timezone.utc)
    day = d.timetuple().tm_yday
    hour = d.hour + d.minute / 60 + d.second / 3600
    g = 2 * math.pi / 365 * (day - 1 + (hour - 12) / 24)
    eqt = 229.18 * (
        0.000075 + 0.001868 * math.cos(g) - 0.032077 * math.sin(g)
        - 0.014615 * math.cos(2 * g) - 0.040849 * math.sin(2 * g)
    )
    decl = (
        0.006918 - 0.399912 * math.cos(g) + 0.070257 * math.sin(g)
        - 0.006758 * math.cos(2 * g) + 0.000907 * math.sin(2 * g)
        - 0.002697 * math.cos(3 * g) + 0.00148 * math.sin(3 * g)
    )
    ha = math.radians((hour * 60 + eqt + 4 * lon) / 4 - 180)
    la = math.radians(lat)
    cz = math.sin(la) * math.sin(decl) + math.cos(la) * math.cos(decl) * math.cos(ha)
    az = math.atan2(
        math.sin(ha), math.cos(ha) * math.sin(la) - math.tan(decl) * math.cos(la)
    )
    return cz, math.degrees(az)


def clear_sky_gti(lat: float, lon: float, ts: float, tilt: float, azimuth: float) -> float:
    """Rayonnement sur panneaux par ciel clair (W/m²), modèle simplifié.

    Sert seulement d'étalon : on calcule le rapport « prévu / ciel clair » d'un jour
    pour savoir s'il est gris ou dégagé, jamais une production.
    """
    cz, sun_az = _sun(lat, lon, ts)
    if cz <= 0.02:
        return 0.0
    airmass = 1 / (cz + 0.50572 * (96.07995 - math.degrees(math.acos(cz))) ** -1.6364)
    dni = 1353 * 0.7 ** (airmass**0.678) * 0.97
    dhi = 0.1 * dni * cz + 30 * cz
    t, a = math.radians(tilt), math.radians(azimuth)
    z = math.acos(cz)
    cos_inc = cz * math.cos(t) + math.sin(z) * math.sin(t) * math.cos(
        math.radians(sun_az) - a
    )
    beam = dni * max(0.0, cos_inc)
    diffuse = dhi * (1 + math.cos(t)) / 2
    reflected = 0.2 * (dni * cz + dhi) * (1 - math.cos(t)) / 2
    return (beam + diffuse + reflected) * WEEK_CLEAR_SCALE


def daily_kwh(
    series_by_orientation: dict[tuple[float, float], list[tuple[int, float | None]]],
    strings: list[dict[str, Any]],
    loss: float,
    date_of: Callable[[int], date],
    *,
    key_tilt: str,
    key_azimuth: str,
    key_peak: str,
    transform: Callable[[int, float, float], float] | None = None,
) -> dict[date, float | None]:
    """Énergie (kWh) de tous les strings pour chaque jour, None si le jour est
    incomplet (moins de WEEK_MIN_HOURS heures renseignées).

    Avec `transform(horodatage, inclinaison, azimut)`, la valeur de chaque heure
    renseignée est remplacée par celle du transformateur (étalon ciel clair)."""
    totals: dict[date, float | None] = {}
    for string in strings:
        series = series_by_orientation.get(
            (float(string[key_tilt]), float(string[key_azimuth]))
        )
        if not series:
            return {}
        tilt, azim = float(string[key_tilt]), float(string[key_azimuth])
        factor = float(string[key_peak]) * loss / 1000 / 1000  # W/m² -> kWh sur 1 h
        sums: dict[date, float] = {}
        counts: dict[date, int] = {}
        for stamp, value in series:
            day = date_of(stamp)
            if value is None:
                continue
            if transform is not None:
                value = transform(stamp, tilt, azim)
            sums[day] = sums.get(day, 0.0) + value * factor
            counts[day] = counts.get(day, 0) + 1
        for day, count in counts.items():
            part = round(sums[day], 3) if count >= WEEK_MIN_HOURS else None
            if day not in totals:
                totals[day] = part
            elif totals[day] is None or part is None:
                totals[day] = None
            else:
                totals[day] += part
    return {d: (None if v is None else round(v, 2)) for d, v in totals.items()}
