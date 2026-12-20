# Solar Advection Lab

[![HACS Custom](https://img.shields.io/badge/HACS-Custom-41BDF5.svg)](https://hacs.xyz/docs/faq/custom_repositories)
[![Version](https://img.shields.io/github/v/release/JuWorkshop/solar_advection_lab)](https://github.com/JuWorkshop/solar_advection_lab/releases)
[![Validate](https://github.com/JuWorkshop/solar_advection_lab/actions/workflows/validate.yml/badge.svg)](https://github.com/JuWorkshop/solar_advection_lab/actions/workflows/validate.yml)
[![Licence](https://img.shields.io/github/license/JuWorkshop/solar_advection_lab)](LICENSE)

<img src="custom_components/solar_advection_lab/brand/icon.png" alt="Solar Advection Lab" width="96" align="right">

Version 0.5.0 — **Idée et développement : @Lacrosse**

Intégration personnalisée (custom component) Home Assistant qui prévoit la production d'une installation solaire à partir des données gratuites d'[Open-Meteo](https://open-meteo.com), sans clé d'API.

Elle ajoute à une prévision météo classique :

- **le modèle AROME** (Météo-France, pas de 15 min) pour la prévision d'aujourd'hui et de demain ;
- **l'advection par satellite** : on regarde les nuages **au vent** de chez soi (rayonnement satellite observé à 5–80 km en amont, dans la direction d'où vient le vent) pour savoir ce qui arrive dans l'heure ou les deux heures ;
- **un calage automatique quotidien** : le satellite observe, AROME avait prévu, l'écart sert à corriger la prévision du jour et de demain ;
- **une prévision J+2 à J+7** avec le modèle ECMWF, corrigée pour les jours gris ;
- **un masque d'ombres** (maison, arbres…) : un coefficient selon la position du soleil dans le ciel ;
- **plusieurs groupes de panneaux** (strings) avec chacun sa puissance, son inclinaison et son orientation ;
- **une variante « SAL+ »**, calculée en parallèle avec quatre correctifs, pour comparer les deux méthodes sur votre site ;
- **un rendement et un masque d'ombres qui peuvent apprendre** de votre production réelle (facultatif, désactivé par défaut).

> ⚠️ Projet de bricoleur, réglé sur une installation en Bretagne (Wc 4000, inclinaison 57°), testé surtout en décembre. Les réglages par défaut sont raisonnables, mais la précision dépend de votre site : lisez la partie « Adapter à votre lieu » et « Limites connues ».

---

## Installation

### Avec HACS (conseillé)

1. Dans HACS, menu **⋮ → Dépôts personnalisés**.
2. Dépôt : `https://github.com/JuWorkshop/solar_advection_lab`, type : **Intégration**, puis **Ajouter**.
3. Recherchez « Solar Advection Lab » dans HACS, **Télécharger**.
4. Redémarrez Home Assistant, puis passez à l'étape 3 de l'installation manuelle ci-dessous.

Les mises à jour suivantes sont proposées par HACS à chaque nouvelle version publiée.

### Manuelle

1. Copiez le dossier `custom_components/solar_advection_lab/` dans le dossier `config/custom_components/` de Home Assistant.
2. Redémarrez Home Assistant.
3. **Paramètres → Appareils et services → Ajouter une intégration → « Solar Advection Lab »**.
4. Renseignez :
   - latitude et longitude de votre installation (au dixième de degré près suffit, mais plus précis = mieux) ;
   - puissance crête du premier string en Wc ;
   - inclinaison des panneaux en degrés (0 = à plat, 90 = vertical) ;
   - azimut : **0 = plein sud, -90 = est, +90 = ouest** (convention Open-Meteo) ;
   - facteur de rendement global (0,8 par défaut, voir plus bas) ;
   - intervalle de mise à jour (900 s par défaut).

Le dossier `brand/` contient le logo (icône et logo de l'intégration). Il est affiché par Home Assistant **2026.3 ou plus récent** ; avant, l'intégration fonctionne mais sans logo.

**Mise à jour d'une version précédente** : remplacez tout le dossier `custom_components/solar_advection_lab/` (sans le `shading_mask.json` si vous en avez un : gardez le vôtre), redémarrez Home Assistant. Les réglages et l'historique sont conservés ; les nouvelles options apparaissent décochées.

Si le navigateur traduit automatiquement la page pendant que vous copiez du code ou du JSON, désactivez la traduction : elle corrompt les fichiers.

## Réglages (bouton « Configurer »)

Sur la carte de l'intégration, bouton **Configurer** :

| Menu | Rôle |
|---|---|
| Réglages généraux | rendement, intervalle, et les interrupteurs ci-dessous |
| Ajouter un string | un groupe de panneaux de plus (nom, Wc, inclinaison, azimut) |
| Modifier un string | change puissance, inclinaison, azimut d'un string |
| Supprimer un string | il en faut au moins un |

Les interrupteurs des réglages généraux :

- **Calage automatique** : corrige la prévision avec le satellite (aujourd'hui et demain). Conseillé.
- **Advection** : corrige avec les nuages au vent. Conseillé.
- **Masque d'ombres** : applique le fichier `shading_mask.json` s'il existe (voir plus bas). Sans fichier, rien ne se passe.
- **Compléter le masque d'ombres à faible hauteur** : comble les cases vides sous 20° de hauteur (voir « Compléter et apprendre le masque »). Décochée par défaut.
- **Apprendre le masque d'ombres** : corrige le masque avec votre production réelle les jours dégagés. Décochée par défaut ; il faut renseigner l'entité de production réelle.
- **Apprendre le rendement** : utilise votre production réelle pour régler le rendement (voir « Rendement appris »). Décoché par défaut ; il faut renseigner l'entité de production réelle, deux autres entités sont facultatives.

Les trois interrupteurs d'apprentissage sont décochés après l'installation : tant que vous n'y touchez pas, SAL et SAL+ calculent avec vos réglages et le fichier de masque, sans rien apprendre. C'est volontaire : cochez-les **un par un**, en notant l'heure, pour mesurer l'effet de chacun.

Chaque changement recharge l'intégration.

## Les entités

Un appareil « Solar Advection Lab » regroupe tout. Les noms sont en français.

**Prévision de base (AROME)**

| Entité | Contenu |
|---|---|
| Puissance estimée | puissance prévue maintenant, en W (somme des strings) |
| Production prévue aujourd'hui / demain | énergie prévue en kWh |
| Production restante aujourd'hui | ce qui reste à produire jusqu'au coucher |
| Rayonnement horizontal, Couverture nuageuse, Vitesse du vent, Direction du vent | données météo utilisées |

**Advection (nuages au vent)**

| Entité | Contenu |
|---|---|
| Puissance estimée (advection) | puissance maintenant, corrigée par le ciel observé |
| Puissance dans 1 h (advection) | idem à +1 h |
| Production restante aujourd'hui (advection) | énergie restante corrigée |
| Indice de ciel observé (satellite) | % de ciel dégagé chez vous (100 % = ciel clair) |
| Indice de ciel au vent (satellite) | même chose au vent, ce qui arrive |
| Statut advection | ok, nuit (soleil trop bas), vent trop faible, indisponible (satellite injoignable) |

**Calage**

| Entité | Contenu |
|---|---|
| Production prévue aujourd'hui (calée) | prévision du jour après calage, c'est celle à suivre |
| Production prévue demain (calée) | idem pour demain, avec une sécurité (plafond, voir ci-dessous) |
| Facteur de calage aujourd'hui / demain | multiplicateur appliqué à AROME (1 = pas de correction) |

L'entité « demain (calée) » expose les attributs `arome_kwh`, `calage`, `avant_garde_kwh`, `ecmwf_brut_kwh`, `ecmwf_cale_kwh`, `plafond_kwh`, `plafonne`. La sécurité plafonne la valeur à 1,15 × le maximum entre AROME et ECMWF calé pour éviter les valeurs aberrantes.

**Semaine**

| Entité | Contenu |
|---|---|
| Production prévue J+2 … J+7 | une entité par jour (modèle ECMWF, jours gris corrigés) |
| Production prévue 7 jours | total demain → J+7 |

Les attributs détaillent la prévision brute, l'indice de ciel prévu, le facteur appliqué et le correctif appris.

**Variante SAL+** (voir « SAL+ » plus bas)

| Entité | Contenu |
|---|---|
| Puissance estimée (SAL+), Puissance dans 1 h (SAL+) | comme pour l'advection, avec les correctifs de SAL+ |
| Production prévue aujourd'hui (SAL+) / demain (SAL+) | énergie prévue en kWh ; « demain » a les mêmes attributs que la version calée |
| Production restante aujourd'hui (SAL+) | ce qui reste à produire |
| Indice de ciel au vent (SAL+), Statut advection (SAL+) | idem advection |

**Ombres**

| Entité | Contenu |
|---|---|
| Facteur d'ombre | 1 = pas d'ombre en ce moment, 0,3 = 70 % de perte. Attributs : `actif`, `active_dans_les_reglages`, `cellules_ombrees`, `completion_basse_active`, `cellules_completees`, `apprentissage_actif`, `mesures_retenues`, `cellules_mesurees`, `cellules_modifiees` |

**Rendement**

| Entité | Contenu |
|---|---|
| Rendement utilisé | rendement appliqué à la puissance (appris si disponible, sinon celui des réglages). Attributs : `appris`, `regle_manuellement`, `heures_retenues`, `jours`, `rapport_brut_reel_sur_attendu` |

**Par string** : rayonnement, puissance estimée, production prévue aujourd'hui et demain.

## Comment ça marche, en bref

1. **Puissance** = rayonnement incliné prévu (GTI) / 1000 × Wc × rendement × facteur d'ombre.
2. **Advection** : la durée avant l'arrivée d'un nuage vaut distance / vitesse du vent, moins l'âge de l'observation satellite. On compare l'indice de ciel observé au vent à celui qu'AROME avait prévu, et on corrige.
3. **Ciel dégagé** : AROME sous-estime parfois un ciel clair en hiver ; quand la correction annonce un ciel clair, la puissance est recalée sur le calcul de ciel clair.
4. **Calage** : chaque jour, énergie satellite / énergie AROME depuis minuit UTC. Avant la première mesure du jour, seule une petite part (25 %) de l'écart de la veille est reportée ; ensuite les mesures du jour pèsent de plus en plus. L'historique est gardé 10 jours.
5. **Semaine** : ECMWF donne un rayonnement trop optimiste sous les ciels gris ; un facteur dépendant de l'indice de ciel prévu (0,42 pour les jours gris) le ramène, puis un correctif appris ajuste.
6. **Ombres** : le masque ne retire que la part de rayonnement **direct** ; sous un ciel gris, presque aucune ombre n'est appliquée.
7. **SAL+** : même chaîne de calcul, avec quatre correctifs (voir plus bas), pour comparer.
8. **Apprentissages (facultatifs)** : le rendement et le masque d'ombres se corrigent avec votre production réelle, sans jamais modifier le fichier de masque d'origine.

## SAL+

L'intégration calcule deux prévisions en parallèle à partir des mêmes données. **SAL** est le calcul d'origine ; **SAL+** applique quatre correctifs :

1. le calage continue même si l'advection est coupée ou en échec ;
2. le ciel clair sur les panneaux est calculé avec le modèle d'Ineichen (au lieu d'un calcul simplifié multiplié par 1,45), pour la correction vers le ciel dégagé et pour l'indice des ombres ; le calage de la semaine garde l'étalon d'origine ;
3. quand la correction baisse la prévision, on ne retire que la part de rayonnement **direct** sur les panneaux (modèle d'Erbs et transposition) ;
4. le vent utilisé pour l'advection est celui de 850 hPa (AROME, sinon ARPEGE, sinon 10 m), avec trois rayons à ±15° au-delà de 20 km.

SAL+ garde son propre historique de calage. Au premier lancement il reprend celui de SAL, sans jours de chauffe. Sur quelques jours de comparaison de l'auteur en décembre, SAL+ était en général plus proche du réel que SAL pour le total du jour ; ce n'est pas démontré sur une année ni sur d'autres sites. Les deux jeux d'entités restent disponibles pour que vous jugiez sur votre installation.

Limites connues : le satellite n'est exploitable qu'une fois le soleil au-dessus de 6° (en décembre, après 9 h 30 locale) ; l'API gratuite d'Open-Meteo est limitée (600 requêtes/min, 5 000/h, 10 000/jour) ; un onduleur qui bride la production (batterie pleine) fausse les comparaisons.

## Adapter à votre lieu

### Le plus important : coordonnées, inclinaison, azimut, puissance

Tout se règle dans l'interface. Vérifiez que l'azimut suit la convention Open-Meteo : **0 = sud, négatif = vers l'est, positif = vers l'ouest** (un toit orienté sud-sud-est ≈ -20°).

### Le rendement global (0,8 par défaut) et le rendement appris

C'est la part de la puissance crête réellement obtenue en conditions normales (câbles, onduleur, température, poussière). Mesuré sur l'installation de l'auteur : 0,75 à 0,86 selon les mois.

**Pour que l'intégration l'apprenne toute seule**, ouvrez *Configurer → Réglages généraux* et renseignez :

| Réglage | Rôle |
|---|---|
| Entité de la puissance réelle de production (W ou kW) | **obligatoire pour apprendre** (rendement et masque) : la puissance que produisent vos panneaux (par exemple la puissance PV de l'onduleur) |
| Entité du niveau de batterie en % | facultative : écarte les heures où la batterie est pleine (l'onduleur peut brider) |
| Entité du courant de charge maximal en A | facultative : écarte les heures où vous avez réduit volontairement le courant |
| Apprendre le rendement sur la production réelle | l'interrupteur (décoché par défaut, sans effet tant que l'entité de production n'est pas renseignée) |

Comment ça marche : à chaque mise à jour, la puissance réelle est mémorisée par heure. Environ 2 h après, quand le satellite a publié le rayonnement sur vos panneaux, on compare la puissance moyenne réelle à celle attendue (rayonnement satellite × puissance crête × ombre). Le rapport, cumulé sur les 7 derniers jours et pondéré par l'énergie, est le rendement réel. Il remplace le réglage manuel dès 3 heures retenues, mélangé au début avec lui (le réglage manuel pèse environ 1 h de pleine puissance, donc il s'efface vite). Il reste borné entre 0,5 et 1.

Heures écartées : soleil à moins de 12° de l'horizon, moins de trois échantillons (redémarrage de HA), batterie à 97 % ou plus, courant de charge sous 90 % de sa valeur habituelle, puissance attendue sous 3 % de la puissance crête.

Sans l'entité de batterie, une batterie pleine qui bride la production tire le rendement vers le bas : renseignez-la si votre onduleur bride. L'apprentissage utilise une mesure toutes les 15 minutes ; il faut quelques jours de soleil pour qu'il soit fiable. L'historique est conservé après un redémarrage.

### Le masque d'ombres

Le fichier du dépôt s'appelle `shading_mask.example.json` : c'est le masque de l'auteur, avec ses coordonnées retirées. **Il ne convient pas à votre toit.** Sans fichier `shading_mask.json`, l'intégration fonctionne simplement sans ombres.

Le fichier est une grille « azimut × hauteur du soleil » :

```json
{
  "lat": 48.0,
  "lon": -3.0,
  "az_step": 5,
  "el_step": 5,
  "cells": { "10|20": 0.08, "15|15": 0.14 }
}
```

- `lat` / `lon` : le site où le masque a été appris. Il n'est appliqué que si votre intégration est à moins de 3 km (`SHADING_MAX_DISTANCE_KM` dans `const.py`).
- Azimut : 0 = sud, positif = ouest. Hauteur : 0 = horizon, 90 = zénith.
- `cells` : clé `"azimut|hauteur"` (multiples du pas) → coefficient entre 0 (plein ombre) et 1 (aucune ombre). **Une cellule absente vaut 1.** Interpolation bilinéaire entre les cellules.
- Au-dessus de 70° de hauteur, aucune ombre n'est appliquée.

Pour créer le vôtre :

1. Prenez une ou plusieurs **journées parfaitement dégagées** (idéalement plusieurs saisons : le soleil change de trajectoire).
2. Pour chaque heure, calculez `production réelle / production prévue sans ombre` et rattachez-la à la position du soleil à ce moment.
3. Reportez le rapport (borné à 1) dans la cellule correspondante (azimut, hauteur).
4. Ignorez les heures où votre onduleur bridait (batterie pleine, coupure).
5. Copiez le fichier dans le dossier de l'intégration sous le nom `shading_mask.json` et rechargez l'intégration. L'entité « Facteur d'ombre » doit indiquer `actif: true`.

L'ombre se décale avec les saisons : plus le masque est appris sur une année entière, plus il est fiable.

### Compléter et apprendre le masque (0.5.0)

Ces deux options travaillent sur le masque, sans jamais modifier le fichier `shading_mask.json` : le résultat est calculé en mémoire et l'apprentissage est stocké à part.

**Compléter le masque d'ombres à faible hauteur.** Un obstacle qui cache le soleil à une certaine hauteur le cache aussi plus bas dans la même direction. Pour chaque case **vide** sous 20° de hauteur, on prend le plus faible coefficient des cases connues situées au-dessus dans la même colonne d'azimut (si ce coefficient est sous 0,97). Les cases déjà connues ne changent pas. Avec le masque d'exemple, 72 cases sont ajoutées. Effet attendu : une prévision un peu plus basse le matin et en fin d'après-midi, au soleil bas (de l'ordre de 4 % sur une journée dégagée de décembre dans le cas de l'auteur).

**Apprendre le masque d'ombres.** Chaque créneau de 15 minutes est mémorisé. Quelques heures plus tard, quand le satellite a publié le rayonnement sur vos panneaux, le créneau devient une mesure : `production réelle / (rayonnement satellite × Wc × rendement)`. Pour un ciel dégagé, cette valeur est directement le coefficient de la case (azimut, hauteur) où se trouve le soleil. Le coefficient d'une case est `(somme des mesures + 1,5 × ancien coefficient) / (nombre de mesures + 1,5)` : une journée dégagée corrige de l'ordre de 40 % de l'écart, quelques jours dégagés suffisent à converger. Le poids d'une case est plafonné (16 créneaux), pour que le masque suive un arbre qui grandit ou une haie taillée.

Les créneaux écartés : ciel non dégagé (le satellite doit être entre 80 % et 120 % du ciel clair calculé), soleil à moins de 2,6° de l'horizon, puissance attendue sous 2 % de la puissance crête, batterie à 97 % ou plus, courant de charge réduit. Si votre onduleur bride en dehors de ces cas, renseignez l'entité de batterie et celle du courant de charge, sinon une ombre apparente peut être apprise à tort.

Précautions :
- **L'option « Masque d'ombres » doit être cochée**, et **il faut un fichier `shading_mask.json` pour votre site**, même vide : `{"lat": 48.0, "lon": -3.0, "az_step": 5, "el_step": 5, "cells": {}}` avec **vos** coordonnées. Sans fichier, rien n'est appris. Le fichier d'exemple ne s'applique pas chez vous (coordonnées à 0).
- L'apprentissage est enregistré dans `.storage/solar_advection_lab_<id de l'entrée>_shading_learned`. Décocher l'option revient au masque d'origine sans rien perdre ; recocher réutilise ce qui a été appris.
- Le contrôle « ciel dégagé » utilise un calcul simplifié du ciel clair, réglé sur l'hiver breton : ailleurs ou en été, il peut écarter beaucoup de créneaux (l'apprentissage est alors plus lent).
- Le facteur d'ombre n'applique qu'une part du rayonnement direct : l'apprentissage est surtout utile les jours de plein soleil.
- Les deux options se combinent : l'apprentissage part du masque complété.
- Pour repartir de zéro, supprimez le fichier `.storage/…_shading_learned` intégration arrêtée.

### Réglages avancés (`const.py`)

| Constante | Rôle |
|---|---|
| `efficiency.py` (en-tête) | seuils du rendement appris : fenêtre de 7 jours, bornes 0,5 à 1, seuil de batterie pleine |
| `CALIBRATION_CARRY` | part de l'écart constaté reportée sur la suite (0,7) |
| `CALIBRATION_CARRY_NO_DATA` | report avant la première mesure du jour (0,25) |
| `CALIBRATION_PRIOR_WH` | poids de l'historique face aux mesures du jour (100 Wh/m²) |
| `CALIBRATION_HISTORY_DAYS` | nombre de jours d'historique (3) |
| `ADVECTION_DISTANCES_KM` | distances des points d'observation au vent |
| `MIN_WIND_KMH` | vent minimum pour l'advection (4 km/h) |
| `WEEK_F_GRAY`, `WEEK_KT_GRAY`, `WEEK_KT_SUNNY` | correction des jours gris pour J+2 … J+7 |
| `WEEK_BIAS_CARRY`, `WEEK_BIAS_BOUNDS` | correctif appris sur les derniers jours |
| `TOMORROW_CAP_MARGIN` | marge du plafond de demain (1,15) |
| `SHADING_K_GRAY`, `SHADING_K_SUNNY` | indice de ciel en dessous / au-dessus duquel l'ombre est nulle / totale |
| `SHADING_MAX_DISTANCE_KM` | distance maximale entre le site du masque et l'intégration |
| `shadelearn.py` (en-tête) | apprentissage du masque : poids de l'ancien coefficient (`PRIOR_W` = 1,5), plafond de poids (`W_MAX` = 16), seuils des créneaux retenus, hauteur de la complétion (`FILL_MAX_ELEVATION` = 20°) |

Les valeurs ont été réglées sur le climat breton en hiver ; elles méritent d'être revues ailleurs et en été (notamment le facteur des jours gris).

### Un autre pays

AROME ne couvre que la France et ses abords. Ailleurs, il faut changer le modèle dans `coordinator.py` (par exemple un autre modèle haute résolution d'Open-Meteo) ; le satellite fonctionne sur l'Europe et l'Afrique (couverture Open-Meteo / EUMETSAT) et pas partout dans le monde.

## Dépannage

- **Entités « indisponible » après installation** : regardez le journal (Paramètres → Système → Journaux), recherchez `solar_advection_lab`.
- **Statut advection `nuit` le matin** : normal, le satellite n'est pas exploitable quand le soleil est trop bas.
- **Erreur HTTP 503 / 429 chez Open-Meteo** : service momentanément surchargé ou limite atteinte. L'intégration ne réessaie pas encore immédiatement : la valeur revient à la mise à jour suivante (15 min par défaut).
- **Après suppression de l'intégration, je veux repartir de zéro** : les fichiers `config/.storage/solar_advection_lab_<id>_calibration`, `_calibration_plus`, `_efficiency` et `_shading_learned` restent. Supprimez-les (Home Assistant arrêté) pour effacer l'historique.
- **`mesures_retenues` reste à 0** : l'apprentissage du masque n'a pas encore reçu de journée dégagée, l'entité de production n'est pas renseignée, ou aucun `shading_mask.json` valide n'existe pour votre site.
- **Prévision du jour très au-dessus du réel par temps gris** : c'est la faiblesse connue d'AROME sous ciel très couvert ; le calage la réduit au fil de la matinée.
- **Les prévisions de nuit paraissent folles** : la valeur n'est fiable qu'une fois le satellite disponible (après le lever du soleil).

## Limites connues (observées en décembre 2026)

- **Soleil bas** : les prévisions sont souvent trop hautes le matin et en fin d'après-midi, surtout si des obstacles cachent le soleil bas et que le masque ne les connaît pas.
- **Décalage dans le temps** : sur plusieurs jours, la prévision d'une éclaircie ou d'un nuage arrivait de 15 minutes (SAL, SAL+) à 45 minutes (AROME brut) trop tard par rapport au réel.
- **Calage** : après une éclaircie, le facteur de calage peut monter fort (jusqu'à 1,5 ou plus) et gonfler la prévision de l'après-midi.
- **Prévision de demain et de la semaine** : plusieurs jours de suite, l'écart avec d'autres sources est resté grand ; elle indique la tendance, pas une valeur précise.
- Un onduleur qui bride la production (batterie pleine) fausse les comparaisons : écartez ces heures.

## Historique des versions

- **0.5.0** : masque d'ombres, deux options : compléter les cases vides à faible hauteur et apprendre le masque sur la production réelle ; « Apprendre le rendement » décoché par défaut.
- **0.4.0** : variante SAL+ intégrée à côté de SAL, fusionnée avec le rendement appris.
- **0.3.0** : rendement appris sur la production réelle.
- **Avant** : AROME, advection par satellite, calage, prévision de la semaine, masque d'ombres, plusieurs strings.

## Données et crédits

Données météo : [Open-Meteo](https://open-meteo.com) (modèles AROME de Météo-France, ECMWF IFS, rayonnement satellite). L'API gratuite est réservée à un usage non commercial et demande une attribution ; consultez leurs conditions d'utilisation.

**Idée, conception et développement : @Lacrosse.**

Licence du code : MIT, voir [LICENSE](LICENSE). Les données Open-Meteo restent soumises à leurs propres conditions.

Problèmes et suggestions : [issues GitHub](https://github.com/JuWorkshop/solar_advection_lab/issues).

---

## English summary

Home Assistant custom integration forecasting PV production from free Open-Meteo data: AROME nowcast (15 min), upwind satellite advection (clouds upwind), daily self-calibration (satellite vs AROME), ECMWF week forecast with gray-day correction, optional shading mask, multi-string, a parallel "SAL+" variant (four corrections) to compare against the original method, and optional learning of the efficiency and of the shading mask from your real production (all learning options are off by default). Install through HACS (custom repository, type Integration) or by copying `custom_components/solar_advection_lab/` into your HA config, then restart, add the integration, and enter lat/lon, peak power, tilt and azimuth (0 = south, -90 = east, 90 = west). The shading mask is an optional `shading_mask.json` (see `shading_mask.example.json` and the sections above); to let it learn from scratch, create one with your own lat/lon and an empty `cells` object. AROME covers France and neighbours only.

Idea and development: @Lacrosse. License: MIT.
