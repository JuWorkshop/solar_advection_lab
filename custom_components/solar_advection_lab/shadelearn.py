"""Apprentissage continu du masque d'ombres à partir de la production réelle.

Le masque d'origine (``shading_mask.json``) n'est jamais modifié. Ici on construit
à côté un masque « appris » : chaque créneau de 15 minutes où le ciel est dégagé
(d'après le satellite) donne une mesure directe de ce que l'ombre retire :

    f = puissance réelle / (rayonnement satellite × Wc / 1000 × pertes)

Pour un ciel dégagé le forecast applique le coefficient du masque tel quel
(``1 - (1 - m) × 1`` dans ``shading.factor``) : f est donc directement le
coefficient m de la case (azimut, hauteur) où se trouve le soleil.

Chaque case mélange l'ancien masque (poids ``PRIOR_W``, en créneaux) et les mesures :

    m = (Σ f + PRIOR_W × m_ancien) / (n + PRIOR_W)

Le poids cumulé est plafonné (``W_MAX``) pour que le masque puisse suivre un arbre
qui pousse ou un nouvel obstacle.

On écarte : ciel non dégagé, batterie pleine / courant de charge réduit, soleil très
bas, puissance attendue négligeable, mesures aberrantes (> 1,2 × attendu).
"""

from __future__ import annotations

import math
from typing import Any, Callable

from .const import SHADING_K_SUNNY

SLOT = 900  # créneau de mesure (s)
HOUR = 3600
SAT_DELAY_S = 2 * HOUR
BIN_EXPIRY_S = 40 * HOUR
MIN_SINE_ELEVATION = 0.045  # ~2,6° : en dessous le satellite et la mesure sont trop bruités
MIN_EXPECTED_SHARE = 0.02  # puissance attendue minimale (part de la puissance crête)
K_MAX = 1.2  # indice de ciel > 1,2 : modèle de ciel clair pris en défaut, mesure écartée
F_MAX = 1.2  # mesure > 1,2 × attendu : erreur, écartée
F_FLOOR = 0.03
PRIOR_W = 1.5  # poids de l'ancien masque, en créneaux de 15 min
W_MAX = 16.0  # poids cumulé maximal d'une case (≈ 4 h de soleil dans la case)


def new_state() -> dict[str, Any]:
    return {"slots": {}, "cells": {}, "kept": 0}


def load_state(saved: Any) -> dict[str, Any]:
    state = new_state()
    if not isinstance(saved, dict):
        return state
    try:
        for key, b in (saved.get("slots") or {}).items():
            state["slots"][str(int(key))] = {
                "n": int(b["n"]),
                "sum": float(b["sum"]),
                "bad": int(b["bad"]),
            }
        for key, c in (saved.get("cells") or {}).items():
            state["cells"][str(key)] = {"w": float(c["w"]), "s": float(c["s"])}
        state["kept"] = int(saved.get("kept") or 0)
    except (KeyError, TypeError, ValueError):
        return new_state()
    return state


def record_sample(state: dict[str, Any], now: float, power_w: float, bad: bool) -> None:
    """Ajoute une mesure de puissance au créneau de 15 minutes en cours."""
    key = str(int(now // SLOT * SLOT))
    b = state["slots"].setdefault(key, {"n": 0, "sum": 0.0, "bad": 0})
    b["n"] += 1
    b["sum"] += power_w
    b["bad"] += 1 if bad else 0


def cell_key(mask: dict[str, Any] | None, azimuth: float, elevation: float) -> str | None:
    """Clé de la case (même convention que shading.py : bord inférieur, pas de 5°)."""
    az_step = (mask or {}).get("az_step", 5)
    el_step = (mask or {}).get("el_step", 5)
    if elevation <= 0:
        return None
    return f"{int(math.floor(azimuth / az_step) * az_step)}|{int(math.floor(elevation / el_step) * el_step)}"


def _hour_value(series: list[tuple[int, float | None]] | None, hour_end: int) -> float | None:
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
    base_mask: dict[str, Any],
    lat: float,
    lon: float,
    loss: float,
    *,
    key_tilt: str,
    key_azimuth: str,
    key_peak: str,
    sun_fn: Callable[[float, float, float], tuple[float, float]],
    clear_fn: Callable[[float, float, float, float, float], float],
) -> dict[str, int]:
    """Transforme les créneaux dont l'heure est confirmée par le satellite en mesures."""
    counts = {"kept": 0, "dropped": 0, "waiting": 0}
    wc_total = sum(float(s[key_peak]) for s in strings)
    if wc_total <= 0:
        return counts
    hours: dict[int, list[str]] = {}
    for key in state["slots"]:
        hours.setdefault(int(key) // HOUR * HOUR, []).append(key)
    for start, keys in sorted(hours.items()):
        end = start + HOUR
        if end > now - SAT_DELAY_S:
            continue
        gtis = [
            _hour_value(sat.get((float(s[key_tilt]), float(s[key_azimuth]))), end)
            for s in strings
        ]
        if any(g is None for g in gtis):
            if now - end > BIN_EXPIRY_S:
                for k in keys:
                    del state["slots"][k]
                    counts["dropped"] += 1
            else:
                counts["waiting"] += len(keys)
            continue

        def clear_total(ts: float) -> float:
            return sum(
                clear_fn(lat, lon, ts, float(s[key_tilt]), float(s[key_azimuth]))
                * float(s[key_peak])
                / 1000.0
                for s in strings
            )

        sat_total = sum(
            float(g) * float(s[key_peak]) / 1000.0 for s, g in zip(strings, gtis)
        )
        clear_hour = sum(clear_total(start + q * SLOT + SLOT / 2) for q in range(4)) / 4.0
        k_hour = sat_total / clear_hour if clear_hour > 1e-6 else None
        sunny = k_hour is not None and SHADING_K_SUNNY <= k_hour <= K_MAX
        for k in keys:
            b = state["slots"].pop(k)
            slot_mid = int(k) + SLOT / 2
            cos_z, sun_az = sun_fn(lat, lon, slot_mid)
            if not sunny or b["n"] < 1 or b["bad"] > 0 or cos_z < MIN_SINE_ELEVATION:
                counts["dropped"] += 1
                continue
            # rayonnement du créneau : satellite de l'heure, réparti selon le ciel clair
            expected = k_hour * clear_total(slot_mid) * loss
            if expected < MIN_EXPECTED_SHARE * wc_total:
                counts["dropped"] += 1
                continue
            real = b["sum"] / b["n"]
            f = real / expected
            if f > F_MAX:
                counts["dropped"] += 1
                continue
            f = max(F_FLOOR, min(1.0, f))
            elevation = math.degrees(math.asin(min(1.0, cos_z)))
            ck = cell_key(base_mask, sun_az, elevation)
            if ck is None:
                counts["dropped"] += 1
                continue
            c = state["cells"].setdefault(ck, {"w": 0.0, "s": 0.0})
            c["w"] += 1.0
            c["s"] += f
            if c["w"] > W_MAX:
                scale = W_MAX / c["w"]
                c["w"] *= scale
                c["s"] *= scale
            state["kept"] += 1
            counts["kept"] += 1
    return counts


FILL_MAX_ELEVATION = 20  # on ne complète que sous cette hauteur (°) : c'est là que le masque a des trous
FILL_MIN_SHADE = 0.97  # au-dessus, la case voisine n'est pas ombrée : rien à compléter


def fill_low_cells(base: dict[str, Any]) -> dict[str, Any]:
    """Complète les cases absentes à faible hauteur, colonne d'azimut par colonne.

    Un obstacle qui cache le soleil à une hauteur donnée le cache aussi plus bas dans
    la même direction. Pour chaque case **absente** sous ``FILL_MAX_ELEVATION``, on
    prend le plus faible coefficient des cases connues situées au-dessus dans la même
    colonne. Les cases déjà connues ne sont jamais modifiées.
    """
    az_step = int(base.get("az_step", 5))
    el_step = int(base.get("el_step", 5))
    cells = dict(base["cells"])
    columns: dict[int, dict[int, float]] = {}
    for key, value in base["cells"].items():
        try:
            az_s, el_s = key.split("|")
            columns.setdefault(int(az_s), {})[int(el_s)] = float(value)
        except (ValueError, AttributeError):
            continue
    for az, col in columns.items():
        for el in range(0, FILL_MAX_ELEVATION, el_step):
            if el in col:
                continue
            above = [v for e, v in col.items() if e > el]
            if not above:
                continue
            value = min(above)
            if value < FILL_MIN_SHADE:
                cells[f"{az}|{el}"] = round(value, 3)
    out = dict(base)
    out["cells"] = cells
    return out


def merged_mask(base: dict[str, Any], state: dict[str, Any]) -> dict[str, Any]:
    """Masque effectif : l'ancien, corrigé case par case par les mesures."""
    cells = dict(base["cells"])
    for key, c in state["cells"].items():
        old = float(base["cells"].get(key, 1.0))
        value = (c["s"] + PRIOR_W * old) / (c["w"] + PRIOR_W)
        value = round(max(F_FLOOR, min(1.0, value)), 3)
        if value >= 0.999:
            cells.pop(key, None)
        else:
            cells[key] = value
    out = dict(base)
    out["cells"] = cells
    return out


def changed_cells(base: dict[str, Any], eff: dict[str, Any], threshold: float = 0.05) -> int:
    """Nombre de cases dont le coefficient diffère d'au moins ``threshold`` de l'origine."""
    n = 0
    for key in set(base["cells"]) | set(eff["cells"]):
        if abs(float(base["cells"].get(key, 1.0)) - float(eff["cells"].get(key, 1.0))) >= threshold:
            n += 1
    return n
