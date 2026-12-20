"""Rendement appris : la production réelle fixe le facteur de pertes.

Chaque mise à jour, on lit la puissance réelle de l'installation (une entité du
choix de l'utilisateur) et on l'accumule par heure. Une fois l'heure écoulée et le
rayonnement satellite disponible, on compare :

    réel (W)  /  attendu (W) = Σ strings  GTI satellite × Wc / 1000 × facteur d'ombre

Ce rapport, additionné sur les derniers jours (pondéré par l'énergie), est le
rendement réel de l'installation : câbles, onduleur, température, salissure,
vieillissement… Il remplace le facteur de pertes fixe (0,8 par défaut).

Les heures où l'onduleur bride (batterie pleine, courant de charge réduit) sont
écartées si l'utilisateur donne l'entité du SOC et / ou du courant de charge maximal.
"""

from __future__ import annotations

import logging
import math
from datetime import datetime, timezone
from typing import Any, Callable

import aiohttp

from .const import SATELLITE_MODEL, SATELLITE_URL

_LOGGER = logging.getLogger(__name__)

HOUR = 3600
SAT_DELAY_S = 2 * HOUR  # le satellite publie avec du retard : on attend 2 h
BIN_EXPIRY_S = 40 * HOUR  # une heure jamais confirmée par le satellite est abandonnée
KEEP_DAYS = 14
WINDOW_DAYS = 7  # jours utilisés pour le rendement
MIN_SINE_ELEVATION = 0.21  # soleil à plus de ~12° (en dessous, ombres et mesure trop bruitées)
MIN_EXPECTED_SHARE = 0.03  # puissance attendue minimale : 3 % de la puissance crête
SOC_FULL = 97.0  # batterie considérée pleine (% ) : l'onduleur peut brider
CURRENT_LIMIT_SHARE = 0.9  # courant max sous 90 % de sa valeur habituelle : bridage voulu
PRIOR_HOURS = 1.0  # poids du réglage manuel : 1 h de pleine puissance (en kWh par kWc)
MIN_HOURS = 3  # heures retenues minimales avant de faire confiance au rendement appris
EFF_BOUNDS = (0.5, 1.0)
HOUR_RATIO_MAX = 1.5  # un rapport horaire plus fort est une erreur de mesure : plafonné


def new_state() -> dict[str, Any]:
    return {"bins": {}, "days": {}, "cur_max": 0.0}


def load_state(saved: Any) -> dict[str, Any]:
    """Relit l'état enregistré en ignorant tout ce qui est mal formé."""
    state = new_state()
    if not isinstance(saved, dict):
        return state
    try:
        for key, b in (saved.get("bins") or {}).items():
            state["bins"][str(int(key))] = {
                "n": int(b["n"]),
                "sum": float(b["sum"]),
                "bad": int(b["bad"]),
            }
        for day, d in (saved.get("days") or {}).items():
            state["days"][str(day)] = {
                "real": float(d["real"]),
                "exp": float(d["exp"]),
                "hours": int(d["hours"]),
            }
        state["cur_max"] = float(saved.get("cur_max") or 0.0)
    except (KeyError, TypeError, ValueError):
        return new_state()
    return state


def power_watts(state_value: Any, unit: str | None) -> float | None:
    """Puissance en W à partir de l'état d'une entité (W ou kW), None si inutilisable."""
    try:
        value = float(state_value)
    except (TypeError, ValueError):
        return None
    if math.isnan(value) or value < 0:
        return None
    if unit and unit.strip().lower() == "kw":
        value *= 1000.0
    return value


def record_sample(
    state: dict[str, Any],
    now: float,
    power_w: float,
    soc: float | None = None,
    charge_limit: float | None = None,
) -> bool:
    """Ajoute un échantillon à l'heure en cours ; retourne True si l'état a changé."""
    if charge_limit is not None and charge_limit > state["cur_max"]:
        state["cur_max"] = float(charge_limit)
    bad = False
    if soc is not None and soc >= SOC_FULL:
        bad = True
    if (
        charge_limit is not None
        and state["cur_max"] > 0
        and charge_limit < CURRENT_LIMIT_SHARE * state["cur_max"]
    ):
        bad = True
    key = str(int(now // HOUR * HOUR))
    b = state["bins"].setdefault(key, {"n": 0, "sum": 0.0, "bad": 0})
    b["n"] += 1
    b["sum"] += power_w
    b["bad"] += 1 if bad else 0
    return True


def is_bad(
    state: dict[str, Any], soc: float | None, charge_limit: float | None
) -> bool:
    """Vrai si l'onduleur peut brider (batterie pleine ou courant de charge réduit)."""
    if soc is not None and soc >= SOC_FULL:
        return True
    return bool(
        charge_limit is not None
        and state["cur_max"] > 0
        and charge_limit < CURRENT_LIMIT_SHARE * state["cur_max"]
    )


def _hour_value(series: list[tuple[int, float | None]] | None, hour_end: int) -> float | None:
    """GTI satellite de l'heure qui se termine à hour_end (valeur = moyenne de l'heure précédente)."""
    if not series:
        return None
    for t, v in series:
        if t == hour_end:
            return v
    return None


def finalize(
    state: dict[str, Any],
    now: float,
    sat: dict[tuple[float, float], list[tuple[int, float | None]]],
    strings: list[dict[str, Any]],
    lat: float,
    lon: float,
    shade_fn: Callable[[float, float, float, float], float] | None,
    min_samples: int,
    local_date: Callable[[float], str],
    *,
    key_tilt: str,
    key_azimuth: str,
    key_peak: str,
    sun_fn: Callable[[float, float, float], float],
) -> dict[str, int]:
    """Transforme les heures écoulées en (réel, attendu) cumulés par jour."""
    counts = {"kept": 0, "dropped": 0, "waiting": 0}
    wc_total = sum(float(s[key_peak]) for s in strings)
    for key in sorted(state["bins"], key=int):
        start = int(key)
        end = start + HOUR
        if end > now - SAT_DELAY_S:
            continue
        b = state["bins"][key]
        # Valeur satellite de chaque string ; si l'une manque, on attend (ou on abandonne)
        gtis: list[float | None] = [
            _hour_value(sat.get((float(s[key_tilt]), float(s[key_azimuth]))), end)
            for s in strings
        ]
        if any(g is None for g in gtis):
            if now - end > BIN_EXPIRY_S:
                del state["bins"][key]
                counts["dropped"] += 1
            else:
                counts["waiting"] += 1
            continue
        mid = start + HOUR / 2
        keep = (
            b["n"] >= min_samples
            and b["bad"] == 0
            and sun_fn(lat, lon, mid) >= MIN_SINE_ELEVATION
        )
        expected = 0.0
        if keep:
            for s, g in zip(strings, gtis):
                f = 1.0
                if shade_fn is not None:
                    f = shade_fn(
                        mid, float(g), float(s[key_tilt]), float(s[key_azimuth])
                    )
                expected += float(g) * float(s[key_peak]) / 1000.0 * f
            keep = expected >= MIN_EXPECTED_SHARE * wc_total
        if keep:
            real = b["sum"] / b["n"]
            real = min(real, HOUR_RATIO_MAX * expected)
            day = state["days"].setdefault(
                local_date(mid), {"real": 0.0, "exp": 0.0, "hours": 0}
            )
            day["real"] += real
            day["exp"] += expected
            day["hours"] += 1
            counts["kept"] += 1
        else:
            counts["dropped"] += 1
        del state["bins"][key]
    for old in sorted(state["days"])[:-KEEP_DAYS]:
        del state["days"][old]
    return counts


def learned(
    state: dict[str, Any], today: str, wc_total: float, loss_cfg: float
) -> dict[str, Any]:
    """Rendement appris sur les derniers jours (mélangé au réglage manuel au début)."""
    days = sorted(d for d in state["days"] if d <= today)[-WINDOW_DAYS:]
    real = sum(state["days"][d]["real"] for d in days)
    exp = sum(state["days"][d]["exp"] for d in days)
    hours = sum(state["days"][d]["hours"] for d in days)
    out: dict[str, Any] = {
        "value": None,
        "raw": None,
        "hours": hours,
        "days": len(days),
        "exp_hours": round(exp / wc_total, 2) if wc_total else 0.0,
    }
    if hours < MIN_HOURS or exp <= 0 or wc_total <= 0:
        return out
    out["raw"] = round(real / exp, 3)
    prior = PRIOR_HOURS * wc_total
    value = (real + prior * loss_cfg) / (exp + prior)
    out["value"] = round(max(EFF_BOUNDS[0], min(EFF_BOUNDS[1], value)), 3)
    return out


async def async_fetch_sat_gti(
    session: Any, lat: float, lon: float, tilt: float, azimuth: float, now: float
) -> list[tuple[int, float | None]] | None:
    """Rayonnement satellite sur panneaux (horaire) pour les 2 derniers jours UTC."""
    today = datetime.fromtimestamp(now, timezone.utc).date()
    start = datetime.fromtimestamp(now - 2 * 86400, timezone.utc).date()
    params = {
        "latitude": round(lat, 4),
        "longitude": round(lon, 4),
        "hourly": "global_tilted_irradiance",
        "models": SATELLITE_MODEL,
        "tilt": tilt,
        "azimuth": azimuth,
        "start_date": start.isoformat(),
        "end_date": today.isoformat(),
        "timeformat": "unixtime",
    }
    try:
        async with session.get(
            SATELLITE_URL, params=params, timeout=aiohttp.ClientTimeout(total=20)
        ) as response:
            if response.status != 200:
                _LOGGER.debug("Rendement : satellite HTTP %s", response.status)
                return None
            payload = await response.json()
        hourly = payload["hourly"]
        return [
            (int(t), None if v is None else float(v))
            for t, v in zip(hourly["time"], hourly["global_tilted_irradiance"])
        ]
    except (aiohttp.ClientError, TimeoutError, KeyError, TypeError, ValueError) as err:
        _LOGGER.debug("Rendement : satellite indisponible : %s", err)
        return None
