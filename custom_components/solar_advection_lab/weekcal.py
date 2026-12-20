"""Calage de la prévision à la semaine (ECMWF, J+2 à J+7).

L'ECMWF surestime les jours gris. Pour chaque jour on calcule l'indice
kt = énergie prévue / énergie par ciel clair, puis un facteur :
  - kt ≥ WEEK_KT_SUNNY : jour dégagé, facteur 1 ;
  - kt ≤ WEEK_KT_GRAY  : jour gris, facteur WEEK_F_GRAY ;
  - entre les deux : interpolation.
Un correctif multiplicatif appris corrige ensuite ce facteur : chaque soir on compare
ce qu'avait prévu l'ECMWF pour la veille à ce que le satellite a observé.
"""

from __future__ import annotations

from datetime import date

from .const import (
    WEEK_BIAS_BOUNDS,
    WEEK_BIAS_CARRY,
    WEEK_F_GRAY,
    WEEK_HISTORY_DAYS,
    WEEK_KT_GRAY,
    WEEK_KT_SUNNY,
)

MIN_CLEAR_KWH = 1.0  # sous cette énergie de ciel clair, l'indice n'a pas de sens
RATIO_BOUNDS = (0.4, 4.0)
MIN_E_ARO_WH = 150.0


def sky_index(kwh: float | None, clear_kwh: float | None) -> float | None:
    """Indice de ciel d'un jour, borné à [0 ; 1,3], ou None si inconnu."""
    if kwh is None or clear_kwh is None or clear_kwh < MIN_CLEAR_KWH:
        return None
    return max(0.0, min(kwh / clear_kwh, 1.3))


def prior_factor(kt: float | None) -> float:
    """Facteur selon le ciel prévu : F_GRAY pour un jour gris, 1 pour un jour dégagé."""
    if kt is None or kt >= WEEK_KT_SUNNY:
        return 1.0
    if kt <= WEEK_KT_GRAY:
        return WEEK_F_GRAY
    share = (kt - WEEK_KT_GRAY) / (WEEK_KT_SUNNY - WEEK_KT_GRAY)
    return WEEK_F_GRAY + share * (1.0 - WEEK_F_GRAY)


def learned_bias(history: dict[str, dict[str, float]], today: str) -> float:
    """Correctif appris sur les derniers jours complets (1 sans donnée).

    Pour chaque jour passé : vérité = énergie AROME du jour × rapport satellite / AROME,
    comparée à ce que l'ECMWF avait prévu après facteur de ciel."""
    ratios: list[tuple[float, float]] = []
    for day in sorted((d for d in history if d < today), reverse=True):
        v = history[day]
        if not all(k in v for k in ("ecm", "kt", "kwh_aro", "e_sat", "e_aro")):
            continue
        if v["e_aro"] < MIN_E_ARO_WH or v["ecm"] <= 0:
            continue
        sat_ratio = max(RATIO_BOUNDS[0], min(v["e_sat"] / v["e_aro"], RATIO_BOUNDS[1]))
        truth = v["kwh_aro"] * sat_ratio
        predicted = v["ecm"] * prior_factor(v["kt"])
        if predicted <= 0:
            continue
        ratios.append((max(0.5, min(truth / predicted, 2.0)), v["ecm"]))
        if len(ratios) >= WEEK_HISTORY_DAYS:
            break
    if not ratios:
        return 1.0
    mean = sum(r * w for r, w in ratios) / sum(w for _, w in ratios)
    bias = 1.0 + WEEK_BIAS_CARRY * (mean - 1.0)
    return max(WEEK_BIAS_BOUNDS[0], min(bias, WEEK_BIAS_BOUNDS[1]))


def calibrate_days(
    raw: dict[date, float | None],
    clear: dict[date, float | None],
    bias: float,
    unshaded: dict[date, float | None] | None = None,
) -> dict[date, dict[str, float | None]]:
    """Pour chaque jour : énergie brute, indice de ciel, facteur et énergie calée.

    `raw` peut contenir l'énergie avec les ombres ; l'indice de ciel se calcule alors
    sur `unshaded` (même prévision sans ombre) pour ne pas confondre ombre et nuages."""
    out: dict[date, dict[str, float | None]] = {}
    for day, kwh in raw.items():
        if kwh is None:
            out[day] = {"raw": None, "kt": None, "factor": None, "kwh": None}
            continue
        reference = (unshaded or {}).get(day)
        kt = sky_index(kwh if reference is None else reference, clear.get(day))
        factor = prior_factor(kt) * bias
        out[day] = {
            "raw": kwh,
            "kt": None if kt is None else round(kt, 3),
            "factor": round(factor, 3),
            "kwh": round(kwh * factor, 2),
        }
    return out


def record(
    history: dict[str, dict[str, float]],
    today: str,
    tomorrow: str,
    ecm_tomorrow: float | None,
    kt_tomorrow: float | None,
    kwh_aro_today: float | None,
) -> bool:
    """Mémorise la prévision ECMWF de demain (figée la veille) et l'énergie AROME du
    jour (dernière valeur de la journée). Retourne True si l'historique a changé."""
    changed = False
    if ecm_tomorrow is not None and kt_tomorrow is not None:
        entry = history.setdefault(tomorrow, {})
        for key, value in (("ecm", round(ecm_tomorrow, 2)), ("kt", round(kt_tomorrow, 3))):
            if entry.get(key) != value:
                entry[key] = value
                changed = True
    if kwh_aro_today is not None and kwh_aro_today > 0:
        entry = history.setdefault(today, {})
        value = round(kwh_aro_today, 2)
        if entry.get("kwh_aro") != value:
            entry["kwh_aro"] = value
            changed = True
    return changed
