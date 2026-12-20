"""Advection : corrige la prévision AROME avec le rayonnement satellite en amont.

Principe
--------
Le satellite (Open-Meteo, DWD / EUMETSAT) donne le rayonnement réellement observé.
On le compare au ciel clair pour obtenir un indice de ciel kt (1 = dégagé,
0 = très couvert), mesuré en plusieurs points placés au vent de chez soi.
Un nuage observé à la distance d, qui avance à la vitesse du vent v, arrivera
chez soi dans d / v (moins l'âge de l'observation, le satellite a un retard).

La prévision AROME est ensuite multipliée, créneau par créneau, par le rapport
entre l'indice de ciel attendu par l'advection et celui prévu par AROME, avec un
poids qui diminue quand on s'éloigne de la dernière observation disponible.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import logging
import math
from typing import Any

import aiohttp

from .calibration import daily_energies
from .const import (
    ADVECTION_DISTANCES_KM,
    MIN_WIND_KMH,
    SATELLITE_MODEL,
    SATELLITE_URL,
)

_LOGGER = logging.getLogger(__name__)

EARTH_RADIUS_KM = 6371.0
MIN_COS_ZENITH = 0.1  # soleil à plus de ~6° : en dessous l'indice est trop bruité
SLOT_SECONDS = 900  # prévision AROME en créneaux de 15 min
MAX_OBS_AGE_S = 3 * 3600  # observation plus vieille que 3 h : ignorée
RATIO_MIN, RATIO_MAX = 0.2, 8.0


# --------------------------------------------------------------------------- #
# Géométrie et ciel clair
# --------------------------------------------------------------------------- #
def cos_zenith(lat: float, lon: float, ts: float) -> float:
    """Cosinus de l'angle zénithal solaire (formules NOAA), ts en secondes UTC."""
    dt = datetime.fromtimestamp(ts, timezone.utc)
    day = dt.timetuple().tm_yday
    hour = dt.hour + dt.minute / 60 + dt.second / 3600
    g = 2 * math.pi / 365 * (day - 1 + (hour - 12) / 24)
    eqtime = 229.18 * (
        0.000075
        + 0.001868 * math.cos(g)
        - 0.032077 * math.sin(g)
        - 0.014615 * math.cos(2 * g)
        - 0.040849 * math.sin(2 * g)
    )
    decl = (
        0.006918
        - 0.399912 * math.cos(g)
        + 0.070257 * math.sin(g)
        - 0.006758 * math.cos(2 * g)
        + 0.000907 * math.sin(2 * g)
        - 0.002697 * math.cos(3 * g)
        + 0.00148 * math.sin(3 * g)
    )
    solar_minutes = hour * 60 + eqtime + 4 * lon
    hour_angle = math.radians(solar_minutes / 4 - 180)
    phi = math.radians(lat)
    return math.sin(phi) * math.sin(decl) + math.cos(phi) * math.cos(decl) * math.cos(
        hour_angle
    )


def clear_sky_ghi(cos_z: float) -> float:
    """Rayonnement horizontal par ciel clair (modèle de Haurwitz), en W/m²."""
    if cos_z <= 0:
        return 0.0
    return 1098.0 * cos_z * math.exp(-0.057 / cos_z)


def destination(
    lat: float, lon: float, bearing_deg: float, distance_km: float
) -> tuple[float, float]:
    """Point situé à distance_km de (lat, lon) dans la direction bearing_deg."""
    delta = distance_km / EARTH_RADIUS_KM
    theta = math.radians(bearing_deg)
    phi1, lam1 = math.radians(lat), math.radians(lon)
    phi2 = math.asin(
        math.sin(phi1) * math.cos(delta)
        + math.cos(phi1) * math.sin(delta) * math.cos(theta)
    )
    lam2 = lam1 + math.atan2(
        math.sin(theta) * math.sin(delta) * math.cos(phi1),
        math.cos(delta) - math.sin(phi1) * math.sin(phi2),
    )
    return math.degrees(phi2), (math.degrees(lam2) + 540) % 360 - 180


# --------------------------------------------------------------------------- #
# Observations satellite
# --------------------------------------------------------------------------- #
async def _fetch_point(
    session: Any, lat: float, lon: float, now: float
) -> list[tuple[int, float | None]] | None:
    """Rayonnement satellite observé aujourd'hui (UTC) en un point, ou None."""
    day = datetime.fromtimestamp(now, timezone.utc).date().isoformat()
    params = {
        "latitude": round(lat, 4),
        "longitude": round(lon, 4),
        "hourly": "shortwave_radiation",
        "models": SATELLITE_MODEL,
        "temporal_resolution": "native",
        "start_date": day,
        "end_date": day,
        "timeformat": "unixtime",
    }
    try:
        async with session.get(
            SATELLITE_URL, params=params, timeout=aiohttp.ClientTimeout(total=15)
        ) as response:
            if response.status != 200:
                _LOGGER.debug("Satellite HTTP %s en (%s, %s)", response.status, lat, lon)
                return None
            payload = await response.json()
        hourly = payload["hourly"]
        return [
            (int(t), None if v is None else float(v))
            for t, v in zip(hourly["time"], hourly["shortwave_radiation"])
        ]
    except (aiohttp.ClientError, TimeoutError, KeyError, TypeError, ValueError) as err:
        _LOGGER.debug("Satellite indisponible en (%s, %s) : %s", lat, lon, err)
        return None


def _latest_kt(
    series: list[tuple[int, float | None]] | None,
    lat: float,
    lon: float,
    now: float,
) -> tuple[float | None, float | None]:
    """Dernier indice de ciel observé et horodatage (milieu de l'intervalle)."""
    if not series:
        return None, None
    valid = [(t, v) for t, v in series if v is not None]
    if not valid:
        return None, None
    stamp, value = valid[-1]
    diffs = [b[0] - a[0] for a, b in zip(series, series[1:]) if b[0] > a[0]]
    step = min(diffs) if diffs else 600
    mid = stamp - step / 2  # la valeur est une moyenne sur l'intervalle précédent
    if now - mid > MAX_OBS_AGE_S:
        return None, None
    cos_z = cos_zenith(lat, lon, mid)
    if cos_z < MIN_COS_ZENITH:
        return None, None
    kt = value / clear_sky_ghi(cos_z)
    return max(0.0, min(kt, 1.1)), mid


# --------------------------------------------------------------------------- #
# Calcul principal
# --------------------------------------------------------------------------- #
def neutral(status: str, slots: int, **extra: Any) -> dict[str, Any]:
    """Résultat sans correction (multiplicateur 1 partout, poids nul)."""
    return {
        "status": status,
        "multiplier": [1.0] * slots,
        "weight": [0.0] * slots,  # poids de l'advection créneau par créneau
        "ratio": [1.0] * slots,  # correction qu'elle appliquerait à poids plein
        "kt_home": None,
        "kt_upwind": None,
        "points": [],
        "energies": None,  # (Wh/m² satellite, Wh/m² AROME) pour le calage
        **extra,
    }


def _interp(curve: list[tuple[float, float]], t: float) -> float:
    """Interpolation linéaire de l'indice de ciel attendu à t minutes."""
    if t <= curve[0][0]:
        return curve[0][1]
    for (t0, k0), (t1, k1) in zip(curve, curve[1:]):
        if t <= t1:
            return k1 if t1 <= t0 else k0 + (k1 - k0) * (t - t0) / (t1 - t0)
    return curve[-1][1]


async def async_compute(
    session: Any,
    *,
    lat: float,
    lon: float,
    wind_speed: float | None,
    wind_dir: float | None,
    times: list[int],
    ghi: list[float | None],
    now: float,
    horizon_min: float,
) -> dict[str, Any]:
    """Calcule le multiplicateur de correction de chaque créneau de prévision.

    wind_speed en km/h, wind_dir = direction d'où vient le vent (degrés),
    times = horodatages (fin d'intervalle) des créneaux AROME de 15 min,
    ghi = rayonnement horizontal prévu par AROME sur ces créneaux.
    """
    slots = len(times)
    if cos_zenith(lat, lon, now) < MIN_COS_ZENITH:
        return neutral("night", slots)
    wind_ok = (
        wind_speed is not None and wind_dir is not None and wind_speed >= MIN_WIND_KMH
    )

    # Points au vent dont les nuages arriveront dans l'horizon demandé
    candidates: list[tuple[float, float, float]] = []
    if wind_ok:
        for dist in ADVECTION_DISTANCES_KM:
            nominal = dist / wind_speed * 60
            if 15 <= nominal <= horizon_min + 30:
                p_lat, p_lon = destination(lat, lon, wind_dir, dist)
                candidates.append((dist, p_lat, p_lon))

    # Le point de chez soi sert toujours : indice de ciel et calage d'AROME
    fetched = await asyncio.gather(
        _fetch_point(session, lat, lon, now),
        *(_fetch_point(session, c[1], c[2], now) for c in candidates),
        return_exceptions=True,
    )
    fetched = [None if isinstance(f, BaseException) else f for f in fetched]

    kt_home, _ = _latest_kt(fetched[0], lat, lon, now)
    energies = daily_energies(fetched[0], times, ghi, now)
    if not wind_ok:
        return neutral("wind_too_low", slots, kt_home=kt_home, energies=energies)
    points: list[dict[str, Any]] = []
    for (dist, p_lat, p_lon), series in zip(candidates, fetched[1:]):
        kt, obs_ts = _latest_kt(series, p_lat, p_lon, now)
        if kt is None or obs_ts is None:
            continue
        # Le nuage vu à `dist` km il y a `age` minutes arrive dans dist/v - age
        lead = dist / wind_speed * 60 - (now - obs_ts) / 60
        if 0 < lead <= horizon_min:
            points.append(
                {
                    "distance_km": dist,
                    "lead_min": round(lead, 1),
                    "kt": round(kt, 3),
                    "lat": round(p_lat, 4),
                    "lon": round(p_lon, 4),
                }
            )
    points.sort(key=lambda p: p["lead_min"])

    if not points or points[-1]["lead_min"] < 10:
        return neutral("unavailable", slots, kt_home=kt_home, energies=energies)

    curve = [(0.0, kt_home)] if kt_home is not None else []
    curve += [(p["lead_min"], p["kt"]) for p in points]
    last_lead = curve[-1][0]
    half = last_lead / 2

    near = [p["kt"] for p in points if p["lead_min"] <= 60] or [
        p["kt"] for p in points
    ]
    kt_upwind = sum(near) / len(near)

    multiplier: list[float] = []
    weights: list[float] = []
    ratios: list[float] = []
    for i, stamp in enumerate(times):
        mid = stamp - SLOT_SECONDS / 2
        value = ghi[i] if i < len(ghi) else None
        cos_z = cos_zenith(lat, lon, mid)
        if stamp < now or value is None or cos_z < MIN_COS_ZENITH:
            multiplier.append(1.0)
            weights.append(0.0)
            ratios.append(1.0)
            continue
        t = max(0.0, (mid - now) / 60)
        # Poids 1 jusqu'à la moitié de la portée, puis décroissance jusqu'à 0
        weight = 1.0 if t <= half else max(0.0, 1 - (t - half) / half)
        if weight == 0:
            multiplier.append(1.0)
            weights.append(0.0)
            ratios.append(1.0)
            continue
        kt_model = value / clear_sky_ghi(cos_z)
        ratio = _interp(curve, t) / max(kt_model, 0.05)
        ratio = max(RATIO_MIN, min(ratio, RATIO_MAX))
        multiplier.append(round(1 + weight * (ratio - 1), 3))
        weights.append(round(weight, 3))
        ratios.append(round(ratio, 3))

    return {
        "status": "ok",
        "multiplier": multiplier,
        "weight": weights,
        "ratio": ratios,
        "kt_home": kt_home,
        "kt_upwind": kt_upwind,
        "points": points,
        "energies": energies,
    }
