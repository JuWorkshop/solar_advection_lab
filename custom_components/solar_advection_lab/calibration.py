"""Calage automatique : le satellite observe, AROME prévoit, on mesure l'écart.

On compare, depuis minuit UTC, l'énergie de rayonnement horizontal observée par
satellite (en W/m²·h) à celle qu'AROME avait prévue sur la même période. Le rapport
satellite / AROME dit si AROME sous-estime (> 1) ou surestime (< 1) le ciel du jour.
Ce rapport, lissé sur quelques jours et réduit d'une part (CALIBRATION_CARRY), sert
de base pour corriger la prévision d'aujourd'hui et de demain.
"""

from __future__ import annotations

from typing import Any

from .const import (
    CALIBRATION_CARRY,
    CALIBRATION_CARRY_NO_DATA,
    CALIBRATION_HISTORY_DAYS,
    CALIBRATION_PRIOR_WH,
)

SLOT_SECONDS = 900  # créneaux AROME de 15 min
MIN_RATIO_WH = 150.0  # énergie AROME minimale (Wh/m²) pour juger un rapport
RATIO_BOUNDS = (0.15, 4.0)
KEEP_DAYS = 10


def _clamp(value: float, bounds: tuple[float, float] = RATIO_BOUNDS) -> float:
    return max(bounds[0], min(value, bounds[1]))


def daily_energies(
    series: list[tuple[int, float | None]] | None,
    times: list[int],
    ghi: list[float | None],
    now: float,
) -> tuple[float, float] | None:
    """(énergie satellite, énergie AROME) en Wh/m² depuis minuit UTC jusqu'à la
    dernière observation satellite disponible, ou None si les données sont
    inutilisables (aucune observation, ou trou en pleine journée)."""
    if not series:
        return None
    day_start = int(now // 86400 * 86400)
    valid = [(t, v) for t, v in series if v is not None and t > day_start]
    if not valid:
        return None
    t_last = valid[-1][0]
    # Un échantillon manquant avant la dernière observation fausserait la somme
    if any(v is None for t, v in series if day_start < t <= t_last):
        return None

    diffs = [b[0] - a[0] for a, b in zip(series, series[1:]) if b[0] > a[0]]
    step = min(diffs) if diffs else 600
    e_sat = sum(v * step for t, v in valid if t <= t_last) / 3600

    e_aro = 0.0
    for stamp, value in zip(times, ghi):
        if value is None:
            continue
        # Le créneau couvre (stamp - 900 s, stamp] ; on ne garde que la part utile
        overlap = min(stamp, t_last) - max(stamp - SLOT_SECONDS, day_start)
        if overlap > 0:
            e_aro += value * overlap / 3600
    return e_sat, e_aro


def combined_ratio(history: dict[str, dict[str, float]], dates: list[str]) -> float | None:
    """Rapport satellite / AROME pondéré par l'énergie sur les jours donnés."""
    known = [d for d in dates if "e_sat" in history.get(d, {})]
    e_sat = sum(history[d]["e_sat"] for d in known)
    e_aro = sum(history[d]["e_aro"] for d in known)
    if e_aro < MIN_RATIO_WH:
        return None
    return _clamp(e_sat / e_aro)


def recent_dates(history: dict[str, Any], today: str, include_today: bool) -> list[str]:
    """Les derniers jours connus (au plus CALIBRATION_HISTORY_DAYS), du plus récent."""
    keys = sorted(
        (
            d
            for d in history
            if "e_sat" in history[d] and (d < today or (include_today and d == today))
        ),
        reverse=True,
    )
    return keys[:CALIBRATION_HISTORY_DAYS]


def carry(ratio: float | None, share: float = CALIBRATION_CARRY) -> float:
    """Réduit l'écart constaté : 1 + part × (rapport - 1). Sans donnée : 1."""
    if ratio is None:
        return 1.0
    return 1.0 + share * (ratio - 1.0)


def baselines(
    history: dict[str, dict[str, float]], today: str
) -> tuple[float, float]:
    """(facteur d'aujourd'hui, facteur de demain) à appliquer à la prévision AROME."""
    ratio_prev = combined_ratio(history, recent_dates(history, today, False))
    prior_today = carry(ratio_prev)

    current = history.get(today)
    if not (current and "e_sat" in current):
        # Pas encore de mesure satellite aujourd'hui : la météo de la veille ne dit
        # presque rien sur celle du jour, on n'en garde qu'une petite part.
        return carry(ratio_prev, CALIBRATION_CARRY_NO_DATA), carry(
            combined_ratio(history, recent_dates(history, today, True))
        )

    # Les mesures du jour pèsent de plus en plus face à l'historique ; quand le ciel
    # du jour s'écarte nettement de la veille, l'historique pèse moitié moins.
    weight = CALIBRATION_PRIOR_WH
    if current["e_aro"] >= MIN_RATIO_WH / 3:
        today_ratio = current["e_sat"] / current["e_aro"]
        if today_ratio < 0.6 * prior_today or today_ratio > 1.6 * prior_today:
            weight *= 0.5
    bias_today = _clamp(
        (current["e_sat"] + weight * prior_today) / (current["e_aro"] + weight)
    )

    bias_tomorrow = carry(combined_ratio(history, recent_dates(history, today, True)))
    return bias_today, bias_tomorrow


def update_history(
    history: dict[str, dict[str, float]],
    today: str,
    energies: tuple[float, float] | None,
) -> bool:
    """Met à jour le jour courant ; retourne True si l'historique a changé."""
    changed = False
    if energies is not None:
        entry = {
            **history.get(today, {}),
            "e_sat": round(energies[0], 1),
            "e_aro": round(energies[1], 1),
        }
        if history.get(today) != entry:
            history[today] = entry
            changed = True
    for old in sorted(history)[:-KEEP_DAYS]:
        del history[old]
        changed = True
    return changed
