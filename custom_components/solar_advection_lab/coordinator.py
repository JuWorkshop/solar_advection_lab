"""Coordinator : prévisions Open-Meteo AROME pour plusieurs strings.

Deux calculs à partir des mêmes données AROME et ECMWF :
  - SAL  : le calcul d'origine (inchangé) ;
  - SAL+ : le même enchaînement avec quatre correctifs (voir _PlusVariant), publié à part sous
           data["plus"]. Il ne fait jamais échouer la mise à jour.
"""

from __future__ import annotations

import asyncio
import os
from datetime import date, datetime, timedelta, timezone
import logging
import math
import time
from typing import Any

import aiohttp

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from homeassistant.helpers.storage import Store

from . import advection, calibration, efficiency, shadelearn, shading, week, weekcal
from .const import (
    API_URL,
    CONF_ADVECTION,
    CONF_ADVECTION_HORIZON,
    CONF_AZIMUTH,
    CONF_CALIBRATION,
    CONF_CHARGE_LIMIT_ENTITY,
    CONF_LEARN_EFFICIENCY,
    CONF_FILL_LOW_SUN,
    CONF_LEARN_SHADING,
    CONF_PV_ENTITY,
    CONF_SOC_ENTITY,
    CONF_SHADING,
    SHADING_MASK_FILE,
    ADV_BOOST_MIN,
    ADV_KT_CAP,
    ADV_KT_GRAY,
    ADV_KT_SUNNY,
    TOMORROW_CAP_MARGIN,
    DOMAIN,
    WEEK_REFRESH_S,
    CONF_LATITUDE,
    CONF_LONGITUDE,
    CONF_LOSS_FACTOR,
    CONF_PEAK_POWER,
    CONF_SCAN_INTERVAL,
    CONF_STRING_ID,
    CONF_STRING_NAME,
    CONF_STRINGS,
    CONF_TILT,
    MINUTELY_VARIABLES,
    MODEL,
    ADVECTION_DISTANCES_KM,
    MIN_WIND_KMH,
    SHADING_K_GRAY,
    SHADING_K_SUNNY,
)

_LOGGER = logging.getLogger(__name__)

SLOT_HOURS = 0.25  # pas de 15 minutes
SLOT_SECONDS = 900
GTI_ONLY = ("global_tilted_irradiance",)

# SAL+ : réglages des correctifs
PLUS_LINKE = 3.3  # trouble de Linke (ciel clair d'Ineichen)
PLUS_ALTITUDE = 0.0  # m
PLUS_WIND_LEVEL = 850  # hPa
PLUS_CONE_DEG = 15.0  # rayons à ± cet angle au-delà de PLUS_CONE_MIN_KM
PLUS_CONE_MIN_KM = 20
PLUS_ALBEDO = 0.2
PLUS_WIND_MODELS = ("meteofrance_arome_france", "meteofrance_arpege_europe")


def _corrected_gti(
    lat: float,
    lon: float,
    stamp: float,
    ghi: float | None,
    gti: float | None,
    mult: float,
    tilt: float,
    azimuth: float,
) -> float | None:
    """Rayonnement sur panneaux après correction (advection ou calage).

    Le multiplicateur sert à corriger le rayonnement horizontal. Quand AROME prévoit
    un ciel couvert alors qu'il est dégagé, le rayonnement sur panneaux d'AROME est
    surtout du diffus ; le multiplier n'est alors plus juste, car sur un panneau très
    incliné et par ciel clair le direct pèse bien plus en hiver. Pour un ciel corrigé
    dégagé, on repart donc du rayonnement par ciel clair sur les panneaux, pondéré par
    l'indice de ciel corrigé. Pour un ciel corrigé gris, on garde le multiplicateur.
    """
    if gti is None:
        return None
    scaled = gti * mult
    if mult < ADV_BOOST_MIN or ghi is None:
        return scaled
    cz = advection.cos_zenith(lat, lon, stamp)
    if cz <= advection.MIN_COS_ZENITH:
        return scaled
    kt_model = max(ghi / max(advection.clear_sky_ghi(cz), 1.0), 0.05)
    kt_target = min(ADV_KT_CAP, kt_model * mult)
    sunny = max(0.0, min(1.0, (kt_target - ADV_KT_GRAY) / (ADV_KT_SUNNY - ADV_KT_GRAY)))
    if sunny <= 0.0:
        return scaled
    clear = week.clear_sky_gti(lat, lon, stamp, tilt, azimuth)
    return scaled + sunny * max(0.0, kt_target * clear - scaled)


def _floats(values: Any) -> list[float | None]:
    """Convertit en float, en gardant None pour les trous (pas de faux zéros)."""
    if not isinstance(values, list):
        return []
    out: list[float | None] = []
    for item in values:
        try:
            out.append(None if item is None else float(item))
        except (TypeError, ValueError):
            out.append(None)
    return out


def _at(series: list[float | None], index: int) -> float | None:
    """Valeur à l'index donné, ou None si absente."""
    return series[index] if 0 <= index < len(series) else None


def _current_index(times: list[int]) -> int:
    """Index du créneau de 15 min qui contient « maintenant ».

    Open-Meteo donne la moyenne des 15 min qui précèdent l'horodatage,
    donc le créneau en cours est le premier dont l'horodatage est >= maintenant.
    """
    now = time.time()
    for i, stamp in enumerate(times):
        if stamp >= now:
            return i
    return max(len(times) - 1, 0)


def _sum_series(series_list: list[list[float | None]]) -> list[float | None]:
    """Somme créneau par créneau ; None si un des strings n'a pas de donnée."""
    out: list[float | None] = []
    for values in zip(*series_list):
        if any(v is None for v in values):
            out.append(None)
        else:
            out.append(round(sum(v for v in values if v is not None), 1))
    return out


def _summarize(
    times: list[int],
    local_times: list[datetime],
    power: list[float | None],
    now: float,
    today: date,
    tomorrow: date,
) -> dict[str, Any]:
    """Énergies (kWh) et série de prévision à partir d'une série de puissance (W)."""
    energy_today = energy_remaining = energy_tomorrow = 0.0
    forecast: list[dict[str, Any]] = []
    for stamp, local, p in zip(times, local_times, power):
        forecast.append({"datetime": local.isoformat(), "power_w": p})
        if p is None:
            continue
        kwh = p * SLOT_HOURS / 1000
        day = local.date()
        if day == today:
            energy_today += kwh
            if stamp >= now:
                energy_remaining += kwh
        elif day == tomorrow:
            energy_tomorrow += kwh
    return {
        "energy_today": round(energy_today, 2),
        "energy_remaining_today": round(energy_remaining, 2),
        "energy_tomorrow": round(energy_tomorrow, 2),
        "forecast": forecast,
    }


# =========================================================================== SAL+ : rayonnement
def _extra_radiation(ts: float) -> float:
    """Rayonnement hors atmosphère (W/m²), formule de Spencer."""
    doy = datetime.fromtimestamp(ts, timezone.utc).timetuple().tm_yday
    b = 2 * math.pi * doy / 365.0
    return 1366.1 * (
        1.00011
        + 0.034221 * math.cos(b)
        + 0.00128 * math.sin(b)
        + 0.000719 * math.cos(2 * b)
        + 0.000077 * math.sin(2 * b)
    )


def _ineichen(cz: float, ts: float, linke: float, altitude: float) -> tuple[float, float, float]:
    """(GHI, DNI, DHI) par ciel clair, Ineichen-Perez (formulation et options par défaut de pvlib)."""
    if cz <= 0.02:
        return 0.0, 0.0, 0.0
    zen = math.degrees(math.acos(min(1.0, cz)))
    am = 1.0 / (cz + 0.50572 * (6.07995 + (90 - zen)) ** -1.6364)  # Kasten-Young 1989
    pressure = 101325.0 * (1 - 2.25577e-5 * altitude) ** 5.25588
    ama = am * pressure / 101325.0
    i0 = _extra_radiation(ts)
    tl = linke
    fh1 = math.exp(-altitude / 8000.0)
    fh2 = math.exp(-altitude / 1250.0)
    cg1 = 5.09e-05 * altitude + 0.868
    cg2 = 3.92e-05 * altitude + 0.0387
    ghi = math.exp(-cg2 * ama * (fh1 + fh2 * (tl - 1)))
    ghi = cg1 * i0 * cz * max(ghi, 0.0)
    b = 0.664 + 0.163 / fh1
    bnci = i0 * max(b * math.exp(-0.09 * ama * (tl - 1)), 0.0)
    bnci_2 = ghi * min(max((1 - (0.1 - 0.2 * math.exp(-tl)) / (0.1 + 0.882 / fh1)) / cz, 0.0), 1e20)
    dni = min(bnci, bnci_2)
    return ghi, dni, ghi - dni * cz


def _transpose(
    cz: float, sun_az: float, tilt: float, azimuth: float, ghi: float, dni: float, dhi: float
) -> float:
    """Rayonnement sur panneaux, modèle isotrope (azimuts depuis le sud, + vers l'ouest)."""
    t, z = math.radians(tilt), math.acos(min(1.0, cz))
    cos_inc = cz * math.cos(t) + math.sin(z) * math.sin(t) * math.cos(math.radians(sun_az - azimuth))
    return (
        dni * max(0.0, cos_inc)
        + dhi * (1 + math.cos(t)) / 2
        + ghi * PLUS_ALBEDO * (1 - math.cos(t)) / 2
    )


def _erbs(ghi: float, cz: float, ts: float) -> tuple[float, float]:
    """(DNI, DHI) à partir du rayonnement horizontal, décomposition d'Erbs."""
    cz = max(cz, 0.065)
    kt = min(max(ghi / (_extra_radiation(ts) * cz), 0.0), 1.0)
    if kt <= 0.22:
        kd = 1.0 - 0.09 * kt
    elif kt <= 0.8:
        kd = 0.9511 - 0.1604 * kt + 4.388 * kt**2 - 16.638 * kt**3 + 12.336 * kt**4
    else:
        kd = 0.165
    dhi = kd * ghi
    return (ghi - dhi) / cz, dhi


def _clear_poa(lat: float, lon: float, ts: float, tilt: float, azimuth: float) -> float:
    """Rayonnement sur panneaux par ciel clair (Ineichen + transposition isotrope)."""
    cz, sun_az = week._sun(lat, lon, ts)
    if cz <= 0.02:
        return 0.0
    ghi, dni, dhi = _ineichen(cz, ts, PLUS_LINKE, PLUS_ALTITUDE)
    return _transpose(cz, sun_az, tilt, azimuth, ghi, dni, dhi)


# =========================================================================== SAL+ : advection en cône
async def _compute_plus(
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
    cone: float,
) -> dict[str, Any]:
    """advection.async_compute avec plusieurs rayons par distance (moyenne de l'indice de ciel).

    Seule la recherche des points change ; la courbe, les poids et les rapports sont les mêmes."""
    slots = len(times)
    if advection.cos_zenith(lat, lon, now) < advection.MIN_COS_ZENITH:
        return advection.neutral("night", slots)
    wind_ok = wind_speed is not None and wind_dir is not None and wind_speed >= MIN_WIND_KMH

    candidates: list[tuple[float, list[tuple[float, float]]]] = []
    if wind_ok:
        for dist in ADVECTION_DISTANCES_KM:
            nominal = dist / wind_speed * 60
            if 15 <= nominal <= horizon_min + 30:
                offsets = (-cone, 0.0, cone) if cone > 0 and dist >= PLUS_CONE_MIN_KM else (0.0,)
                candidates.append(
                    (dist, [advection.destination(lat, lon, wind_dir + o, dist) for o in offsets])
                )
    rays = [p for _, pts in candidates for p in pts]

    fetched = await asyncio.gather(
        advection._fetch_point(session, lat, lon, now),
        *(advection._fetch_point(session, p[0], p[1], now) for p in rays),
        return_exceptions=True,
    )
    fetched = [None if isinstance(f, BaseException) else f for f in fetched]

    kt_home, _ = advection._latest_kt(fetched[0], lat, lon, now)
    energies = calibration.daily_energies(fetched[0], times, ghi, now)
    if not wind_ok:
        return advection.neutral("wind_too_low", slots, kt_home=kt_home, energies=energies)
    points: list[dict[str, Any]] = []
    k = 1
    for dist, pts in candidates:
        kts: list[float] = []
        stamps: list[float] = []
        for p_lat, p_lon in pts:
            kt, obs_ts = advection._latest_kt(fetched[k], p_lat, p_lon, now)
            k += 1
            if kt is not None and obs_ts is not None:
                kts.append(kt)
                stamps.append(obs_ts)
        if not kts:
            continue
        kt = sum(kts) / len(kts)
        obs_ts = sum(stamps) / len(stamps)
        lead = dist / wind_speed * 60 - (now - obs_ts) / 60
        if 0 < lead <= horizon_min:
            c_lat, c_lon = pts[len(pts) // 2]
            points.append(
                {
                    "distance_km": dist,
                    "lead_min": round(lead, 1),
                    "kt": round(kt, 3),
                    "lat": round(c_lat, 4),
                    "lon": round(c_lon, 4),
                    "rays": len(kts),
                }
            )
    points.sort(key=lambda p: p["lead_min"])

    # --- à partir d'ici : identique à advection.async_compute
    if not points or points[-1]["lead_min"] < 10:
        return advection.neutral("unavailable", slots, kt_home=kt_home, energies=energies)

    curve = [(0.0, kt_home)] if kt_home is not None else []
    curve += [(p["lead_min"], p["kt"]) for p in points]
    last_lead = curve[-1][0]
    half = last_lead / 2

    near = [p["kt"] for p in points if p["lead_min"] <= 60] or [p["kt"] for p in points]
    kt_upwind = sum(near) / len(near)

    multiplier: list[float] = []
    weights: list[float] = []
    ratios: list[float] = []
    for i, stamp in enumerate(times):
        mid = stamp - SLOT_SECONDS / 2
        value = ghi[i] if i < len(ghi) else None
        cos_z = advection.cos_zenith(lat, lon, mid)
        if stamp < now or value is None or cos_z < advection.MIN_COS_ZENITH:
            multiplier.append(1.0)
            weights.append(0.0)
            ratios.append(1.0)
            continue
        t = max(0.0, (mid - now) / 60)
        weight = 1.0 if t <= half else max(0.0, 1 - (t - half) / half)
        if weight == 0:
            multiplier.append(1.0)
            weights.append(0.0)
            ratios.append(1.0)
            continue
        kt_model = value / advection.clear_sky_ghi(cos_z)
        ratio = advection._interp(curve, t) / max(kt_model, 0.05)
        ratio = max(advection.RATIO_MIN, min(ratio, advection.RATIO_MAX))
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


# =========================================================================== variantes SAL / SAL+
class _SalVariant:
    """Le calcul d'origine : fonctions des modules de l'intégration, historique d'origine."""

    name = "SAL"
    store_suffix = "calibration"

    def __init__(self, coordinator: SolarAdvectionCoordinator) -> None:
        self.c = coordinator
        self.store: Any = None
        self.history: dict[str, dict[str, float]] | None = None
        self.wind: dict[str, Any] | None = None

    # ---- historique du calage (conservé entre deux redémarrages)
    async def load_history(self) -> dict[str, dict[str, float]]:
        if self.history is None:
            self.history = {}
            try:
                self.store = Store(
                    self.c.hass, 1, f"{DOMAIN}_{self.c._entry_id}_{self.store_suffix}"
                )
                saved = await self.store.async_load()
                if isinstance(saved, dict) and isinstance(saved.get("days"), dict):
                    self.history = {
                        str(day): {
                            str(k): float(x)
                            for k, x in v.items()
                            if isinstance(x, (int, float))
                        }
                        for day, v in saved["days"].items()
                        if isinstance(v, dict)
                    }
            except Exception as err:  # noqa: BLE001 - sans stockage, on reste en mémoire
                _LOGGER.debug("Historique du calage %s non lu : %s", self.name, err)
        return self.history

    def save_history(self) -> None:
        if self.store is None or self.history is None:
            return
        try:
            self.store.async_delay_save(lambda: {"days": self.history}, 60)
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug("Historique du calage %s non enregistré : %s", self.name, err)

    # ---- ombres et correction
    def slot_factors(self, mask, lat, lon, times, gti, tilt, azimuth) -> list[float]:
        return shading.slot_factors(mask, lat, lon, times, gti, tilt, azimuth, SLOT_SECONDS / 2)

    def shade_factor(self, mask, lat, lon, stamp, gti, tilt, azimuth) -> float:
        return shading.factor(mask, lat, lon, stamp, gti, tilt, azimuth)

    def shade_hourly(self, mask, lat, lon, series, tilt, azimuth):
        return shading.shade_hourly(mask, lat, lon, series, tilt, azimuth)

    def corrected(self, lat, lon, stamp, ghi, gti, mult, tilt, azimuth) -> float | None:
        return _corrected_gti(lat, lon, stamp, ghi, gti, mult, tilt, azimuth)

    # ---- advection
    async def advection(self, times, ghi, wind_speed, wind_dir, now) -> dict[str, Any]:
        return await self.c._async_advection(times, ghi, wind_speed, wind_dir, now)


class _PlusVariant(_SalVariant):
    """SAL+ : quatre correctifs.

    1. le calage continue quand l'advection est coupée ou échoue ;
    2. ciel clair sur panneaux d'Ineichen (au lieu de clear_sky_gti × 1,45) pour la correction vers
       le ciel dégagé et pour l'indice des ombres ; le calage de la semaine garde l'étalon d'origine ;
    3. quand la correction baisse la prévision, perte du direct sur les panneaux (Erbs + transposition) ;
    4. vent à 850 hPa (AROME, sinon ARPEGE, sinon 10 m) et trois rayons à ±15° au-delà de 20 km.
    """

    name = "SAL+"
    store_suffix = "calibration_plus"

    async def load_history(self) -> dict[str, dict[str, float]]:
        """Historique propre à SAL+ ; au premier lancement, repris de celui de SAL (pas de jours de chauffe)."""
        first = self.history is None
        history = await super().load_history()
        if first and not history:
            base = await self.c._sal.load_history()
            history.update({day: dict(v) for day, v in base.items()})
            if history:
                self.save_history()
        return history

    # ---- 2. ombres avec le ciel clair corrigé
    def shade_factor(self, mask, lat, lon, stamp, gti, tilt, azimuth) -> float:
        if gti is None or gti <= 0:
            return 1.0
        cos_zenith, sun_az = week._sun(lat, lon, stamp)
        if cos_zenith <= 0.02:
            return 1.0
        elevation = math.degrees(math.asin(min(1.0, cos_zenith)))
        m = shading.coefficient(mask, sun_az, elevation)
        if m >= 0.999:
            return 1.0
        clear = _clear_poa(lat, lon, stamp, tilt, azimuth)
        if clear <= 1.0:
            return 1.0
        k = gti / clear
        s = max(0.0, min(1.0, (k - SHADING_K_GRAY) / (SHADING_K_SUNNY - SHADING_K_GRAY)))
        return 1.0 - (1.0 - m) * s

    def slot_factors(self, mask, lat, lon, times, gti, tilt, azimuth) -> list[float]:
        return [
            self.shade_factor(mask, lat, lon, t - SLOT_SECONDS / 2, g, tilt, azimuth)
            for t, g in zip(times, gti)
        ]

    def shade_hourly(self, mask, lat, lon, series, tilt, azimuth):
        return [
            (t, None if v is None else v * self.shade_factor(mask, lat, lon, t - 1800, v, tilt, azimuth))
            for t, v in series
        ]

    # ---- 2. et 3. correction du rayonnement sur panneaux
    @staticmethod
    def _gti_ratio(lat, lon, stamp, ghi, mult, tilt, azimuth) -> float | None:
        cz, sun_az = week._sun(lat, lon, stamp)
        if cz <= advection.MIN_COS_ZENITH:
            return None
        clear_h = advection.clear_sky_ghi(cz)
        kt_model = max(ghi / max(clear_h, 1.0), 0.05)
        p = []
        for g in (kt_model * clear_h, kt_model * mult * clear_h):
            dni, dhi = _erbs(g, cz, stamp)
            p.append(_transpose(cz, sun_az, tilt, azimuth, g, dni, dhi))
        if p[0] < 1.0:
            return None
        return max(0.0, min(1.0, p[1] / p[0]))

    def corrected(self, lat, lon, stamp, ghi, gti, mult, tilt, azimuth) -> float | None:
        if gti is None:
            return None
        if mult < 1.0 and ghi is not None:
            r = self._gti_ratio(lat, lon, stamp, ghi, mult, tilt, azimuth)
            if r is not None:
                return gti * r
        scaled = gti * mult
        if mult < ADV_BOOST_MIN or ghi is None:
            return scaled
        cz = advection.cos_zenith(lat, lon, stamp)
        if cz <= advection.MIN_COS_ZENITH:
            return scaled
        kt_model = max(ghi / max(advection.clear_sky_ghi(cz), 1.0), 0.05)
        kt_target = min(ADV_KT_CAP, kt_model * mult)
        sunny = max(0.0, min(1.0, (kt_target - ADV_KT_GRAY) / (ADV_KT_SUNNY - ADV_KT_GRAY)))
        if sunny <= 0.0:
            return scaled
        clear = _clear_poa(lat, lon, stamp, tilt, azimuth)
        return scaled + sunny * max(0.0, kt_target * clear - scaled)

    # ---- 4. vent en altitude
    async def _wind_aloft(self, session, lat, lon, now) -> tuple[float, float, str] | None:
        sp_key = f"wind_speed_{PLUS_WIND_LEVEL}hPa"
        dir_key = f"wind_direction_{PLUS_WIND_LEVEL}hPa"
        for model in PLUS_WIND_MODELS:
            params = {
                "latitude": lat,
                "longitude": lon,
                "hourly": f"{sp_key},{dir_key}",
                "models": model,
                "timeformat": "unixtime",
                "forecast_days": 2,
            }
            try:
                async with session.get(
                    API_URL, params=params, timeout=aiohttp.ClientTimeout(total=15)
                ) as response:
                    if response.status != 200:
                        _LOGGER.debug("SAL+ : vent %s HTTP %s", model, response.status)
                        continue
                    payload = await response.json()
                hourly = payload["hourly"]
                stamps, speeds, dirs = hourly["time"], hourly[sp_key], hourly[dir_key]
                i = min(range(len(stamps)), key=lambda j: abs(float(stamps[j]) - now))
                if abs(float(stamps[i]) - now) <= 5400 and speeds[i] is not None and dirs[i] is not None:
                    return float(speeds[i]), float(dirs[i]), model
            except (aiohttp.ClientError, TimeoutError, KeyError, TypeError, ValueError) as err:
                _LOGGER.debug("SAL+ : vent %s : %s", model, err)
        return None

    # ---- 1. et 4. advection
    async def _home_energies(self, session, lat, lon, times, ghi, now):
        if advection.cos_zenith(lat, lon, now) < advection.MIN_COS_ZENITH:
            return None
        series = await advection._fetch_point(session, lat, lon, now)
        return calibration.daily_energies(series, times, ghi, now)

    async def advection(self, times, ghi, wind_speed, wind_dir, now) -> dict[str, Any]:
        s = self.c.settings
        lat, lon = float(s[CONF_LATITUDE]), float(s[CONF_LONGITUDE])
        session = async_get_clientsession(self.c.hass)
        calibrated = bool(s.get(CONF_CALIBRATION, True))
        self.wind = {"source": "10 m", "speed": wind_speed, "dir": wind_dir}
        if not s.get(CONF_ADVECTION, True):
            res = advection.neutral("disabled", len(times))
            if calibrated:
                res["energies"] = await self._home_energies(session, lat, lon, times, ghi, now)
            return res
        aloft = await self._wind_aloft(session, lat, lon, now)
        if aloft is not None:
            wind_speed, wind_dir = aloft[0], aloft[1]
            self.wind = {
                "source": f"{PLUS_WIND_LEVEL} hPa {aloft[2].replace('meteofrance_', '')}",
                "speed": wind_speed,
                "dir": wind_dir,
            }
        try:
            return await _compute_plus(
                session,
                lat=lat,
                lon=lon,
                wind_speed=wind_speed,
                wind_dir=wind_dir,
                times=times,
                ghi=ghi,
                now=now,
                horizon_min=float(s.get(CONF_ADVECTION_HORIZON, 120)),
                cone=PLUS_CONE_DEG,
            )
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("Advection SAL+ indisponible : %s", err)
            res = advection.neutral("unavailable", len(times))
            if calibrated:
                try:
                    res["energies"] = await self._home_energies(session, lat, lon, times, ghi, now)
                except Exception as err2:  # noqa: BLE001
                    _LOGGER.debug("SAL+ : calage sans advection : %s", err2)
            return res


class SolarAdvectionCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Prévisions solaires et vent depuis Open-Meteo (AROME France)."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        settings: dict[str, Any],
    ) -> None:
        self.settings = settings
        self._entry_id = getattr(entry, "entry_id", "entry")
        self._sal = _SalVariant(self)
        self._plus = _PlusVariant(self)
        self._week_series: dict[tuple[float, float], list[tuple[int, float | None]]] = {}
        self._week_fetched = 0.0
        self._mask: dict[str, Any] | None = None
        self._mask_loaded = False
        self._eff_state: dict[str, Any] | None = None
        self._eff_store: Any = None
        self._eff_sat: dict[tuple[float, float], list[tuple[int, float | None]]] = {}
        self._eff_sat_fetched = 0.0
        self._shd_state: dict[str, Any] | None = None
        self._shd_store: Any = None
        self._mask_eff: dict[str, Any] | None = None
        self._mask_eff_key: tuple[bool, bool, int] | None = None
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name="Solar Advection Lab",
            update_interval=timedelta(seconds=int(settings[CONF_SCAN_INTERVAL])),
        )

    # ------------------------------------------------------------------ ombres
    async def _async_mask(self) -> dict[str, Any] | None:
        """Masque d'ombres, chargé une fois (None si désactivé ou hors du site)."""
        if self._mask_loaded:
            return self._mask
        self._mask_loaded = True
        if not self.settings.get(CONF_SHADING, True):
            return None
        path = os.path.join(os.path.dirname(__file__), SHADING_MASK_FILE)
        try:
            self._mask = await asyncio.get_running_loop().run_in_executor(
                None,
                shading.load_mask,
                path,
                float(self.settings[CONF_LATITUDE]),
                float(self.settings[CONF_LONGITUDE]),
            )
        except Exception as err:  # noqa: BLE001 - sans masque, on prévoit sans ombre
            _LOGGER.debug("Masque d'ombres indisponible : %s", err)
        return self._mask

    # ---------------------------------------------------------------- rendement
    def _efficiency_enabled(self) -> bool:
        return bool(
            self.settings.get(CONF_LEARN_EFFICIENCY, False)
            and self.settings.get(CONF_PV_ENTITY)
        )

    def _shading_learning_enabled(self) -> bool:
        return bool(
            self.settings.get(CONF_LEARN_SHADING, False)
            and self.settings.get(CONF_SHADING, True)
            and self.settings.get(CONF_PV_ENTITY)
        )

    def _shading_fill_enabled(self) -> bool:
        return bool(
            self.settings.get(CONF_FILL_LOW_SUN, False)
            and self.settings.get(CONF_SHADING, True)
        )

    def _shading_learning_info(self, base: dict[str, Any] | None = None) -> dict[str, Any]:
        """Résumé de la complétion et de l'apprentissage du masque (pour le capteur)."""
        info: dict[str, Any] = {
            "enabled": self._shading_learning_enabled(),
            "fill": self._shading_fill_enabled(),
            "samples": 0,
            "cells_learned": 0,
            "cells_filled": 0,
            "cells_changed": 0,
        }
        if base is None:
            return info
        try:
            if info["fill"]:
                info["cells_filled"] = len(shadelearn.fill_low_cells(base)["cells"]) - len(
                    base["cells"]
                )
            if info["enabled"] and self._shd_state is not None:
                info["samples"] = self._shd_state["kept"]
                info["cells_learned"] = len(self._shd_state["cells"])
            if self._mask_eff is not None and (info["fill"] or info["enabled"]):
                info["cells_changed"] = shadelearn.changed_cells(base, self._mask_eff)
        except Exception as err:  # noqa: BLE001 - simple information
            _LOGGER.debug("Résumé du masque ignoré : %s", err)
        return info

    async def _async_shd_state(self) -> dict[str, Any]:
        """État du masque appris, conservé entre deux redémarrages."""
        if self._shd_state is None:
            self._shd_state = shadelearn.new_state()
            try:
                self._shd_store = Store(self.hass, 1, f"{DOMAIN}_{self._entry_id}_shading_learned")
                self._shd_state = shadelearn.load_state(await self._shd_store.async_load())
            except Exception as err:  # noqa: BLE001 - sans stockage, on reste en mémoire
                _LOGGER.debug("Masque appris non lu : %s", err)
        return self._shd_state

    async def _async_effective_mask(
        self, base: dict[str, Any] | None
    ) -> dict[str, Any] | None:
        """Masque d'origine, complété puis corrigé par l'apprentissage si les options sont actives.

        Le masque d'origine n'est jamais modifié : sans option, on le rend tel quel.
        """
        if base is None:
            return None
        fill = self._shading_fill_enabled()
        learn = self._shading_learning_enabled()
        if not (fill or learn):
            self._mask_eff = None
            return base
        try:
            state = await self._async_shd_state() if learn else None
            key = (fill, learn, state["kept"] if state else -1)
            if self._mask_eff is None or self._mask_eff_key != key:
                mask = shadelearn.fill_low_cells(base) if fill else base
                if state is not None:
                    mask = shadelearn.merged_mask(mask, state)
                self._mask_eff = mask
                self._mask_eff_key = key
            return self._mask_eff
        except Exception as err:  # noqa: BLE001 - on retombe sur le masque d'origine
            _LOGGER.debug("Masque complété / appris ignoré : %s", err)
            return base

    async def _async_eff_state(self) -> dict[str, Any]:
        """État du rendement appris, conservé entre deux redémarrages."""
        if self._eff_state is None:
            self._eff_state = efficiency.new_state()
            try:
                self._eff_store = Store(self.hass, 1, f"{DOMAIN}_{self._entry_id}_efficiency")
                self._eff_state = efficiency.load_state(await self._eff_store.async_load())
            except Exception as err:  # noqa: BLE001 - sans stockage, on reste en mémoire
                _LOGGER.debug("Rendement appris non lu : %s", err)
        return self._eff_state

    def _read_entity(self, entity_id: Any, power: bool = False) -> float | None:
        """Valeur numérique d'une entité (None si absente ou indisponible)."""
        if not entity_id:
            return None
        state = self.hass.states.get(str(entity_id))
        if state is None or state.state in ("unknown", "unavailable", ""):
            return None
        if power:
            return efficiency.power_watts(
                state.state, state.attributes.get("unit_of_measurement")
            )
        try:
            return float(state.state)
        except (TypeError, ValueError):
            return None

    async def _async_efficiency(
        self,
        strings: list[dict[str, Any]],
        orientations: list[tuple[float, float]],
        mask: dict[str, Any] | None,
        lat: float,
        lon: float,
        now: float,
        loss_cfg: float,
    ) -> dict[str, Any]:
        """Apprend le rendement réel ; ne fait jamais échouer la mise à jour."""
        wc_total = sum(float(s[CONF_PEAK_POWER]) for s in strings)
        info: dict[str, Any] = {
            "enabled": self._efficiency_enabled(),
            "configured": loss_cfg,
            "learned": None,
            "raw": None,
            "hours": 0,
            "days": 0,
            "used": loss_cfg,
            "entity": self.settings.get(CONF_PV_ENTITY),
        }
        learn_shading = self._shading_learning_enabled()
        if not (info["enabled"] or learn_shading):
            return info
        try:
            state = await self._async_eff_state()
            changed = False
            power_w = self._read_entity(self.settings.get(CONF_PV_ENTITY), power=True)
            if power_w is not None:
                changed = efficiency.record_sample(
                    state,
                    now,
                    power_w,
                    self._read_entity(self.settings.get(CONF_SOC_ENTITY)),
                    self._read_entity(self.settings.get(CONF_CHARGE_LIMIT_ENTITY)),
                )
            # Heures écoulées à comparer au satellite (une requête par heure au plus)
            due = any(
                int(k) + efficiency.HOUR <= now - efficiency.SAT_DELAY_S
                for k in state["bins"]
            )
            if due and now - self._eff_sat_fetched > 3000:
                session = async_get_clientsession(self.hass)
                results = await asyncio.gather(
                    *(
                        efficiency.async_fetch_sat_gti(session, lat, lon, t, a, now)
                        for t, a in orientations
                    ),
                    return_exceptions=True,
                )
                self._eff_sat_fetched = now
                self._eff_sat = {
                    o: r
                    for o, r in zip(orientations, results)
                    if r and not isinstance(r, BaseException)
                }
            if learn_shading and self._mask is not None:
                shd = await self._async_shd_state()
                if power_w is not None:
                    shadelearn.record_sample(
                        shd,
                        now,
                        power_w,
                        efficiency.is_bad(
                            state,
                            self._read_entity(self.settings.get(CONF_SOC_ENTITY)),
                            self._read_entity(self.settings.get(CONF_CHARGE_LIMIT_ENTITY)),
                        ),
                    )
                if due and self._eff_sat:
                    shd_counts = shadelearn.finalize(
                        shd,
                        now,
                        self._eff_sat,
                        strings,
                        self._mask,
                        lat,
                        lon,
                        loss_cfg,
                        key_tilt=CONF_TILT,
                        key_azimuth=CONF_AZIMUTH,
                        key_peak=CONF_PEAK_POWER,
                        sun_fn=week._sun,
                        clear_fn=week.clear_sky_gti,
                    )
                    if shd_counts["kept"] and self._shd_store is not None:
                        self._shd_store.async_delay_save(lambda: shd, 60)
            if due and self._eff_sat:
                scan = float(self.settings[CONF_SCAN_INTERVAL])
                counts = efficiency.finalize(
                    state,
                    now,
                    self._eff_sat,
                    strings,
                    lat,
                    lon,
                    (
                        (lambda stamp, g, tilt, az: shading.factor(
                            mask, lat, lon, stamp, g, tilt, az
                        ))
                        if mask
                        else None
                    ),
                    max(2, int(0.5 * efficiency.HOUR / scan)),
                    lambda ts: dt_util.as_local(dt_util.utc_from_timestamp(ts)).date().isoformat(),
                    key_tilt=CONF_TILT,
                    key_azimuth=CONF_AZIMUTH,
                    key_peak=CONF_PEAK_POWER,
                    sun_fn=advection.cos_zenith,
                )
                changed = changed or counts["kept"] > 0 or counts["dropped"] > 0
            if changed and self._eff_store is not None:
                self._eff_store.async_delay_save(lambda: state, 60)
            today = dt_util.now().date().isoformat()
            res = efficiency.learned(state, today, wc_total, loss_cfg)
            info.update(
                learned=res["value"],
                raw=res["raw"],
                hours=res["hours"],
                days=res["days"],
                exp_hours=res["exp_hours"],
                used=res["value"] if (info["enabled"] and res["value"] is not None) else loss_cfg,
            )
        except Exception as err:  # noqa: BLE001 - le rendement appris est un bonus
            _LOGGER.debug("Rendement appris ignoré : %s", err)
        return info

    # ----------------------------------------------------------------- semaine
    async def _async_week(
        self, orientations: list[tuple[float, float]], now: float
    ) -> dict[tuple[float, float], list[tuple[int, float | None]]]:
        """Séries horaires de la semaine, rafraîchies au plus une fois par heure."""
        fresh = now - self._week_fetched < WEEK_REFRESH_S
        if fresh and all(o in self._week_series for o in orientations):
            return self._week_series
        session = async_get_clientsession(self.hass)
        results = await asyncio.gather(
            *(
                week.async_fetch_hourly_gti(
                    session,
                    float(self.settings[CONF_LATITUDE]),
                    float(self.settings[CONF_LONGITUDE]),
                    tilt,
                    azimuth,
                )
                for tilt, azimuth in orientations
            ),
            return_exceptions=True,
        )
        new = {
            o: r
            for o, r in zip(orientations, results)
            if r and not isinstance(r, BaseException)
        }
        if len(new) == len(orientations):
            self._week_series = new
            self._week_fetched = now
        else:
            # Panne : on garde les dernières séries valables et on réessaie plus tard
            self._week_fetched = now - WEEK_REFRESH_S + 600
            _LOGGER.debug("Prévision semaine indisponible, anciennes données conservées")
        return self._week_series

    async def _fetch(
        self, variables: tuple[str, ...], tilt: float, azimuth: float
    ) -> dict[str, Any]:
        """Une requête Open-Meteo pour une orientation donnée."""
        s = self.settings
        params = {
            "latitude": s[CONF_LATITUDE],
            "longitude": s[CONF_LONGITUDE],
            "minutely_15": ",".join(variables),
            "models": MODEL,
            "tilt": tilt,
            "azimuth": azimuth,
            "timezone": "auto",
            "timeformat": "unixtime",
            "forecast_days": 2,
        }
        session = async_get_clientsession(self.hass)
        try:
            async with session.get(
                API_URL,
                params=params,
                timeout=aiohttp.ClientTimeout(total=15),
            ) as response:
                if response.status != 200:
                    body = (await response.text())[:300]
                    raise UpdateFailed(f"Open-Meteo HTTP {response.status} : {body}")
                payload = await response.json()
        except (aiohttp.ClientError, TimeoutError) as err:
            raise UpdateFailed(f"Erreur récupération Open-Meteo : {err}") from err

        minutely = payload.get("minutely_15")
        if not isinstance(minutely, dict) or not minutely.get("time"):
            raise UpdateFailed("Structure de réponse Open-Meteo inattendue")
        return minutely

    async def _async_advection(
        self,
        times: list[int],
        ghi: list[float | None],
        wind_speed: float | None,
        wind_dir: float | None,
        now: float,
    ) -> dict[str, Any]:
        """Correction par advection ; ne fait jamais échouer la mise à jour."""
        if not self.settings.get(CONF_ADVECTION, True):
            return advection.neutral("disabled", len(times))
        try:
            return await advection.async_compute(
                async_get_clientsession(self.hass),
                lat=float(self.settings[CONF_LATITUDE]),
                lon=float(self.settings[CONF_LONGITUDE]),
                wind_speed=wind_speed,
                wind_dir=wind_dir,
                times=times,
                ghi=ghi,
                now=now,
                horizon_min=float(self.settings.get(CONF_ADVECTION_HORIZON, 120)),
            )
        except Exception as err:  # noqa: BLE001 - l'advection est un bonus
            _LOGGER.warning("Advection indisponible : %s", err)
            return advection.neutral("unavailable", len(times))

    async def _async_update_data(self) -> dict[str, Any]:
        strings: list[dict[str, Any]] = self.settings[CONF_STRINGS]

        # Une requête par orientation distincte (inclinaison, azimut).
        # La première ramène tout (rayonnement, nuages, vent), les autres le GTI seul.
        orientations: list[tuple[float, float]] = []
        for s in strings:
            key = (float(s[CONF_TILT]), float(s[CONF_AZIMUTH]))
            if key not in orientations:
                orientations.append(key)

        results = await asyncio.gather(
            self._fetch(MINUTELY_VARIABLES, *orientations[0]),
            *(self._fetch(GTI_ONLY, *o) for o in orientations[1:]),
        )

        base = results[0]
        times: list[int] = [int(t) for t in base["time"]]
        gti_by_orientation: dict[tuple[float, float], list[float | None]] = {}
        for orientation, minutely in zip(orientations, results):
            if [int(t) for t in minutely["time"]] != times:
                raise UpdateFailed("Horodatages incohérents entre les requêtes")
            gti_by_orientation[orientation] = _floats(
                minutely.get("global_tilted_irradiance")
            )

        ghi = _floats(base.get("shortwave_radiation"))
        cloud = _floats(base.get("cloud_cover"))
        wind_speed = _floats(base.get("wind_speed_10m"))
        wind_dir = _floats(base.get("wind_direction_10m"))

        loss_cfg = float(self.settings[CONF_LOSS_FACTOR])
        loss = loss_cfg
        if self._efficiency_enabled():
            # Rendement appris lors des cycles précédents (sinon le réglage manuel),
            # commun à SAL et SAL+ : il décrit l'installation, pas la méthode.
            await self._async_eff_state()
            wc = sum(float(s[CONF_PEAK_POWER]) for s in strings)
            learned_now = efficiency.learned(
                self._eff_state, dt_util.now().date().isoformat(), wc, loss_cfg
            )["value"]
            if learned_now is not None:
                loss = learned_now
        idx = _current_index(times)
        now = time.time()
        today = dt_util.now().date()
        tomorrow = today + timedelta(days=1)
        local_times = [dt_util.as_local(dt_util.utc_from_timestamp(t)) for t in times]
        mask = await self._async_effective_mask(await self._async_mask())

        ctx = {
            "strings": strings,
            "orientations": orientations,
            "times": times,
            "gti_by_orientation": gti_by_orientation,
            "ghi": ghi,
            "wind_speed": _at(wind_speed, idx),
            "wind_dir": _at(wind_dir, idx),
            "idx": idx,
            "now": now,
            "today": today,
            "tomorrow": tomorrow,
            "local_times": local_times,
            "mask": mask,
            "loss": loss,
        }

        # SAL : calcul d'origine
        r = await self._async_pipeline(self._sal, ctx)

        # SAL+ : jamais bloquant
        plus: dict[str, Any] | None = None
        try:
            p = await self._async_pipeline(self._plus, ctx)
            plus = {
                "total": p["total"],
                "total_adv": p["total_adv"],
                "calibration": {
                    "today": round(p["bias_today"], 3),
                    "tomorrow": round(p["bias_tomorrow"], 3),
                },
                "week": p["week"],
                "tomorrow_check": p["tomorrow_check"],
                "shading_now": None if p["shade_now"] is None else round(p["shade_now"], 3),
                "advection": {
                    key: p["adv"][key] for key in ("status", "kt_home", "kt_upwind", "points")
                },
                "wind": self._plus.wind,
            }
        except Exception as err:  # noqa: BLE001 - SAL+ est un bonus
            _LOGGER.warning("SAL+ indisponible : %s", err)

        eff_info = await self._async_efficiency(
            strings,
            orientations,
            mask,
            float(self.settings[CONF_LATITUDE]),
            float(self.settings[CONF_LONGITUDE]),
            now,
            loss_cfg,
        )

        return {
            "efficiency": eff_info,
            "current": {
                "ghi": _at(ghi, idx),
                "cloud": _at(cloud, idx),
                "wind_speed": _at(wind_speed, idx),
                "wind_dir": _at(wind_dir, idx),
            },
            "total": r["total"],
            "total_adv": r["total_adv"],
            "calibration": {
                "today": round(r["bias_today"], 3),
                "tomorrow": round(r["bias_tomorrow"], 3),
                "enabled": bool(self.settings.get(CONF_CALIBRATION, True)),
                "days": dict(self._sal.history or {}),
            },
            "week": r["week"],
            "tomorrow_check": r["tomorrow_check"],
            "shading": {
                "enabled": bool(self.settings.get(CONF_SHADING, True)),
                "active": mask is not None,
                "now": None if r["shade_now"] is None else round(r["shade_now"], 3),
                "cells": len(mask["cells"]) if mask else 0,
                "learning": self._shading_learning_info(self._mask),
            },
            "advection": {
                key: r["adv"][key] for key in ("status", "kt_home", "kt_upwind", "points")
            },
            "strings": r["string_results"],
            "plus": plus,
        }

    async def _async_pipeline(self, v: _SalVariant, c: dict[str, Any]) -> dict[str, Any]:
        """Enchaînement complet (puissance, advection, calage, correction, semaine) d'une variante.

        Pour SAL, c'est le calcul d'origine, dans le même ordre et avec les mêmes formules."""
        strings = c["strings"]
        orientations = c["orientations"]
        times = c["times"]
        ghi = c["ghi"]
        idx, now = c["idx"], c["now"]
        today, tomorrow = c["today"], c["tomorrow"]
        local_times = c["local_times"]
        mask = c["mask"]
        loss = float(c.get("loss", self.settings[CONF_LOSS_FACTOR]))
        lat = float(self.settings[CONF_LATITUDE])
        lon = float(self.settings[CONF_LONGITUDE])
        shade_now: float | None = None

        string_results: dict[str, dict[str, Any]] = {}
        power_series: list[list[float | None]] = []
        contexts: list[tuple[list[float | None], float, float, float]] = []
        for s in strings:
            sid = str(s[CONF_STRING_ID])
            gti = c["gti_by_orientation"][(float(s[CONF_TILT]), float(s[CONF_AZIMUTH]))]
            # Ombres portées : facteur par créneau (1 = aucune ombre)
            if mask:
                shade = v.slot_factors(
                    mask, lat, lon, times, gti, float(s[CONF_TILT]), float(s[CONF_AZIMUTH])
                )
                if shade_now is None:
                    shade_now = _at(shade, idx)
            else:
                shade = [1.0] * len(gti)
            # Puissance (W) = GTI (W/m²) / 1000 × Wc × coefficient de pertes × ombre
            factor = float(s[CONF_PEAK_POWER]) * loss / 1000
            power = [
                None if g is None else round(g * factor * f, 1)
                for g, f in zip(gti, shade)
            ]
            power_series.append(power)
            contexts.append(
                (gti, factor, float(s[CONF_TILT]), float(s[CONF_AZIMUTH]))
            )
            string_results[sid] = {
                "name": s[CONF_STRING_NAME],
                "gti": _at(gti, idx),
                "power": _at(power, idx),
                **_summarize(times, local_times, power, now, today, tomorrow),
            }

        total_power = _sum_series(power_series)
        total = {
            "power": _at(total_power, idx),
            **_summarize(times, local_times, total_power, now, today, tomorrow),
        }

        # Correction par advection : même multiplicateur pour tous les strings
        adv = await v.advection(times, ghi, c["wind_speed"], c["wind_dir"], now)

        # Calage : écart moyen constaté entre le satellite et AROME depuis le matin
        today_iso = today.isoformat()
        bias_today = bias_tomorrow = 1.0
        if self.settings.get(CONF_CALIBRATION, True):
            history = await v.load_history()
            if calibration.update_history(history, today_iso, adv.get("energies")):
                v.save_history()
            bias_today, bias_tomorrow = calibration.baselines(history, today_iso)

        # Facteur final par créneau : calage en dehors de la portée de l'advection,
        # fondu vers la correction d'advection quand son poids augmente
        multiplier: list[float] = []
        for i, local in enumerate(local_times):
            base = bias_today if local.date() == today else (
                bias_tomorrow if local.date() == tomorrow else 1.0
            )
            weight = adv["weight"][i] if i < len(adv["weight"]) else 0.0
            ratio = adv["ratio"][i] if i < len(adv["ratio"]) else 1.0
            multiplier.append((1 - weight) * base + weight * ratio)
        adv_series: list[list[float | None]] = []
        for gti, factor, tilt, azimuth in contexts:
            series_adv: list[float | None] = []
            for i, (g, m) in enumerate(zip(gti, multiplier)):
                stamp = times[i] - SLOT_SECONDS / 2
                corrected = v.corrected(
                    lat, lon, stamp, _at(ghi, i), g, m, tilt, azimuth
                )
                if corrected is None:
                    series_adv.append(None)
                    continue
                # Les ombres se calculent sur le ciel corrigé, pas sur celui d'AROME
                shade_f = (
                    v.shade_factor(mask, lat, lon, stamp, corrected, tilt, azimuth)
                    if mask
                    else 1.0
                )
                series_adv.append(round(corrected * factor * shade_f, 1))
            adv_series.append(series_adv)
        power_adv = _sum_series(adv_series)
        total_adv = {
            "power": _at(power_adv, idx),
            "power_1h": _at(power_adv, idx + 4),
            **_summarize(times, local_times, power_adv, now, today, tomorrow),
        }

        # Prévision à la semaine (J+2 à J+7), jamais bloquante
        week_data: dict[str, Any] | None = None
        tomorrow_check: dict[str, Any] = {
            "arome_kwh": total["energy_tomorrow"],
            "calage": round(bias_tomorrow, 3),
            "avant_garde_kwh": total_adv["energy_tomorrow"],
            "ecmwf_brut_kwh": None,
            "ecmwf_cale_kwh": None,
            "plafond_kwh": None,
            "plafonne": False,
        }
        try:
            series = await self._async_week(orientations, now)
            date_of = lambda ts: dt_util.as_local(dt_util.utc_from_timestamp(ts)).date()  # noqa: E731
            kwargs = dict(
                key_tilt=CONF_TILT, key_azimuth=CONF_AZIMUTH, key_peak=CONF_PEAK_POWER
            )
            by_day_unshaded = week.daily_kwh(series, strings, loss, date_of, **kwargs)
            by_day = by_day_unshaded
            if mask:
                shaded_series = {
                    o: v.shade_hourly(mask, lat, lon, ser, o[0], o[1])
                    for o, ser in series.items()
                }
                by_day = week.daily_kwh(shaded_series, strings, loss, date_of, **kwargs)
            calibrated = bool(self.settings.get(CONF_CALIBRATION, True))
            bias_week = 1.0
            if calibrated:
                # Étalon ciel clair, sur les mêmes heures que la prévision
                clear = week.daily_kwh(
                    series,
                    strings,
                    loss,
                    date_of,
                    transform=lambda ts, tilt, az: week.clear_sky_gti(
                        lat, lon, ts - 1800, tilt, az
                    ),
                    **kwargs,
                )
                history = await v.load_history()
                bias_week = weekcal.learned_bias(history, today_iso)
                days = weekcal.calibrate_days(by_day, clear, bias_week, by_day_unshaded)
                tomorrow_info = days.get(tomorrow) or {}
                if weekcal.record(
                    history,
                    today_iso,
                    tomorrow.isoformat(),
                    by_day.get(tomorrow),
                    tomorrow_info.get("kt"),
                    total["energy_today"],
                ):
                    v.save_history()
            else:
                days = weekcal.calibrate_days(by_day, {}, 1.0)
            week_data = {"model": "ECMWF IFS 0.25°", "bias": round(bias_week, 3)}
            # Garde-fou : demain, la prévision calée ne dépasse pas ce que permettent les
            # deux modèles. Le calage reporte l'erreur d'AROME de la veille ; si AROME
            # et l'ECMWF prévoient tous deux un jour sombre, il ne doit pas le gonfler.
            tomorrow_info = days.get(tomorrow) or {}
            tomorrow_check["ecmwf_brut_kwh"] = tomorrow_info.get("raw")
            tomorrow_check["ecmwf_cale_kwh"] = tomorrow_info.get("kwh")
            if tomorrow_info.get("kwh") is not None and self.settings.get(
                CONF_CALIBRATION, True
            ):
                cap = max(total["energy_tomorrow"], tomorrow_info["kwh"]) * TOMORROW_CAP_MARGIN
                tomorrow_check["plafond_kwh"] = round(cap, 2)
                current = total_adv["energy_tomorrow"]
                if current > cap > 0:
                    scale = cap / current
                    for i, local in enumerate(local_times):
                        if local.date() == tomorrow and power_adv[i] is not None:
                            power_adv[i] = round(power_adv[i] * scale, 1)
                    total_adv = {
                        "power": _at(power_adv, idx),
                        "power_1h": _at(power_adv, idx + 4),
                        **_summarize(times, local_times, power_adv, now, today, tomorrow),
                    }
                    tomorrow_check["plafonne"] = True
                    tomorrow_check["apres_garde_kwh"] = total_adv["energy_tomorrow"]
            included = [total_adv["energy_tomorrow"]]
            for k in range(2, 8):
                day = today + timedelta(days=k)
                info = days.get(day) or {}
                week_data[f"j{k}"] = info.get("kwh")
                week_data[f"raw_j{k}"] = info.get("raw")
                week_data[f"kt_j{k}"] = info.get("kt")
                week_data[f"factor_j{k}"] = info.get("factor")
                week_data[f"date_j{k}"] = day.isoformat()
                if info.get("kwh") is not None:
                    included.append(info["kwh"])
            week_data["total"] = round(sum(included), 2)
            week_data["days_included"] = len(included)
        except Exception as err:  # noqa: BLE001 - la semaine est un bonus
            _LOGGER.debug("Prévision semaine ignorée (%s) : %s", v.name, err)

        return {
            "string_results": string_results,
            "total": total,
            "total_adv": total_adv,
            "bias_today": bias_today,
            "bias_tomorrow": bias_tomorrow,
            "week": week_data,
            "tomorrow_check": tomorrow_check,
            "shade_now": shade_now,
            "adv": adv,
        }


type SolarAdvectionConfigEntry = ConfigEntry[SolarAdvectionCoordinator]
