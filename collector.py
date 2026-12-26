#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Orchestration de la collecte : sélection des courses de la saison (UCI + LNC), récupération des
résultats UCI, enrichissement (ASO, récits), résumés, calculs dérivés déterministes, écriture de
data/index.json et data/races/<id>.json (voir docs/SPEC.md §4).

Les fichiers de course sont conservés d'un passage à l'autre : seules les courses nouvelles, en cours ou
terminées depuis moins de REFRESH_DAYS jours sont recollectées."""

import copy
import datetime as dt
import json
import os
import re
import shutil
import subprocess
import sys
import time
import unicodedata
from typing import Any, Dict, List, Optional, Tuple

import agents_flash
import aso
import cyclingnews
import directvelo
import lnc
import netutil
import publication
import riders
import selection
import uci
import uci_ranking
import wikipedia_cal

DATA_DIR = "data"
RACES_DIR = os.path.join(DATA_DIR, "races")
REFRESH_DAYS = 3          # une course terminée est recollectée pendant ce nombre de jours (corrections UCI)
AI_DAYS = 3               # Gemini seulement pour les étapes récentes ; repli déterministe pour l'historique
LATEST_COUNT = 20
SUMMARY_KEYS = ("id", "name", "country", "flag", "uci_class", "category", "race_type", "start_date",
                "end_date", "status", "stages_done", "stages_total", "selection_reason", "winner", "leader",
                "best_french", "sources")
TOP10_CLASSES = ("1.1", "2.1", "1.2", "2.2")
RACINE = os.path.dirname(os.path.abspath(__file__))
# Saisons passées compactées (<année>/…) : dépôt Camelbaggy/courses-cyclistes-archives, où le workflow archives.yml
# fixe ARCHIVES_DIR sur son data/archives/ ; à défaut (essais locaux), data/archives/ du dossier courant.
ARCHIVES_DIR = os.environ.get("ARCHIVES_DIR") or os.path.join(DATA_DIR, "archives")
# Index public des archives (dépôt d'archives) : le dépôt principal n'efface les fichiers d'une saison archivée
# qu'après y avoir lu `complete: true` (retirer_saisons_archivees).
ARCHIVES_INDEX_URL = "https://raw.githubusercontent.com/Camelbaggy/courses-cyclistes-archives/main/data/archives/index.json"
ALIAS_COURSES = os.path.join(RACINE, "alias_courses.json")      # {"clé source": "clé canonique"} : manuel, jamais deviné
ALIAS_COUREURS = os.path.join(RACINE, "alias_coureurs.json")    # {"rider_id source": "rider_id canonique"} : idem
ALIAS_EQUIPES = os.path.join(RACINE, "alias_equipes.json")      # {"id équipe-saison": "QID Wikidata"} : manuel, jamais deviné
ANNEX_TOP = 30            # archives : lignes conservées dans les classements annexes (hors dernière étape)


# --------------------------------------------------------------------------- utilitaires fichiers

def _load(path: str, default: Any) -> Any:
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def _dump(path: str, data: Any) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, path)


def _date(s: Optional[str]) -> Optional[dt.date]:
    try:
        return dt.date.fromisoformat(s) if s else None
    except ValueError:
        return None


def _dump_if_changed(path: str, data: Dict, ignore: Tuple[str, ...] = ("generated_at",)) -> bool:
    """Écrit `data` seulement si son contenu (hors clés `ignore`) diffère du fichier existant : pas de commit vide."""
    old = _load(path, None)
    if isinstance(old, dict) and {k: v for k, v in old.items() if k not in ignore} == \
            {k: v for k, v in data.items() if k not in ignore}:
        return False
    _dump(path, data)
    return True


def _ranking_du_jour(today: dt.date) -> Optional[Dict]:
    """Classement UCI (module uci_ranking, s'il existe), mis en cache dans data/ranking.json et rafraîchi une fois
    par jour seulement. Aucun classement : None (les fiches affichent « non publié »)."""
    path = os.path.join(DATA_DIR, "ranking.json")
    cached = _load(path, None)
    if cached and cached.get("_fetched") == today.isoformat():
        return cached
    try:
        import uci_ranking
        ranking = uci_ranking.get_ranking()
    except Exception as e:  # source secondaire : jamais bloquante
        print(f"[WARN] classement UCI indisponible : {e}")
        ranking = None
    tronque = bool(ranking and cached and ranking.get("season") == cached.get("season")
                   and len(ranking.get("rows") or []) < 0.8 * len(cached.get("rows") or []))
    if tronque:                                 # pagination interrompue : le classement publié est gardé
        print(f"[WARN] classement UCI incomplet ({len(ranking['rows'])} lignes) : précédent conservé")
    if ranking and ranking.get("rows") and not tronque:
        ranking["_fetched"] = today.isoformat()
        _dump(path, ranking)
        return ranking
    return cached


def classements_fin_calendrier(today: dt.date, saisons_dispo: List[int], lire=None, bornes=None) -> List[int]:
    """Classement UCI de FIN de saison des saisons terminées encore au Calendrier : data/ranking.json porte la saison UCI
    du jour (2027 depuis mi-octobre 2026), donc la saison précédente, toujours au Calendrier jusqu'à son archivage, n'aurait
    plus de classement (ni codes d'équipe -> pas de rattachement Wikidata). Pour chaque saison S de `saisons_dispo` dont la
    saison UCI est terminée (`uci.season_bounds`, fin < today) et qui n'est pas celle de data/ranking.json, écrit
    data/ranking-<S>.json (même source que les archives : classement le plus récent de S) s'il est absent ou sans clé
    `team_code`. Une fois écrit avec des codes, le fichier est immuable : aucune requête ensuite. Jamais bloquant.
    `lire(season_year=S)` et `bornes` ({année: (début, fin)}) sont injectables (tests sans réseau). Renvoie les saisons écrites."""
    ecrites: List[int] = []
    jour = _load(os.path.join(DATA_DIR, "ranking.json"), None)
    saison_jour = jour.get("season") if isinstance(jour, dict) else None
    for annee in sorted(saisons_dispo):
        try:
            if annee == saison_jour:
                continue
            chemin = os.path.join(DATA_DIR, f"ranking-{annee}.json")
            ancien = _load(chemin, None)
            if isinstance(ancien, dict) and any(isinstance(r, dict) and "team_code" in r for r in ancien.get("rows") or []):
                continue                                   # déjà enregistré : immuable, aucune requête
            if bornes is None:
                bornes = uci.season_bounds()
            fin = _date((bornes.get(annee) or (None, None))[1])
            if not fin or fin >= today:                    # saison inconnue ou pas terminée
                continue
            rk = (lire or uci_ranking.get_ranking)(season_year=annee)
            if not (isinstance(rk, dict) and rk.get("rows")):
                print(f"[WARN] [CLASSEMENT] saison {annee} : classement de fin de saison indisponible")
                continue
            rk = dict(rk, season=annee)
            _dump_if_changed(chemin, rk, ignore=())
            print(f"[CLASSEMENT] saison {annee} : classement de fin de saison enregistré (data/ranking-{annee}.json, {len(rk['rows'])} lignes)")
            ecrites.append(annee)
        except Exception as e:   # source secondaire : jamais bloquante
            print(f"[WARN] [CLASSEMENT] saison {annee} : classement de fin de saison non enregistré : {e}")
    return ecrites


ROTATION_DELAI_JOURS = 14   # une saison S est archivée quand S+1 est terminée depuis plus de 14 jours


def fin_de_saison_index(index: Optional[Dict]) -> Optional[dt.date]:
    """Date de fin de la dernière course d'un index de saison : max des `end_date` (à défaut `start_date`) des
    courses courues et des courses à venir. Index absent, vide ou sans date exploitable : None (rien n'est deviné)."""
    if not isinstance(index, dict):
        return None
    dates = []
    for r in list(index.get("races") or []) + list(index.get("upcoming") or []):
        d = _date((r.get("end_date") or r.get("start_date")) if isinstance(r, dict) else None)
        if d:
            dates.append(d)
    return max(dates) if dates else None


def saisons_a_archiver(seasons_dispo: List[int], index_par_saison: Dict[int, Dict], today: dt.date) -> List[int]:
    """Rotation du calendrier vers les archives : une saison S de `seasons_dispo` est à archiver quand la saison S+1
    est terminée, c'est-à-dire quand `today` dépasse de plus de ROTATION_DELAI_JOURS la fin de la dernière course
    (courue ou à venir) de l'index de S+1. Une course à venir encore dans le futur, un index de S+1 absent ou vide :
    pas de rotation. Fonction pure, résultat trié par ordre croissant."""
    out = []
    for s in sorted(set(seasons_dispo)):
        ix = index_par_saison.get(s + 1)
        fin = fin_de_saison_index(ix)
        if fin is None:
            continue
        if any((_date(u.get("end_date") or u.get("start_date")) or dt.date.min) >= today
               for u in (ix.get("upcoming") or []) if isinstance(u, dict)):
            continue
        if today > fin + dt.timedelta(days=ROTATION_DELAI_JOURS):
            out.append(s)
    return out


INTERSAISON_MARGE_JOURS = 3   # courses en cours, finies depuis <= 3 jours (recollecte d'update.yml) ou débutant dans <= 3 jours


def periode_de_courses(index_par_saison: Dict[int, Dict], today: dt.date, marge: int = INTERSAISON_MARGE_JOURS) -> bool:
    """Vrai si le Calendrier montre une course en cours, finie depuis au plus `marge` jours (encore recollectée par
    update.yml) ou qui commence dans au plus `marge` jours (courses courues ET à venir de chaque index). Faux en
    intersaison : archives.yml peut alors tourner aussi en journée (créneau d'update.yml libre). Sans index lisible :
    Vrai (prudence). Fonction pure."""
    vus = False
    for ix in index_par_saison.values():
        if not isinstance(ix, dict):
            continue
        for r in list(ix.get("races") or []) + list(ix.get("upcoming") or []):
            if not isinstance(r, dict):
                continue
            debut = _date(r.get("start_date"))
            fin = _date(r.get("end_date")) or debut
            if debut is None:
                continue
            vus = True
            if r.get("status") == "in_progress":
                return True
            if debut <= today + dt.timedelta(days=marge) and fin >= today - dt.timedelta(days=marge):
                return True
    return not vus


def periode_de_courses_depuis(data_dir: Optional[str] = None, today: Optional[dt.date] = None) -> bool:
    """`periode_de_courses` sur les index du Calendrier de `data_dir` (seasons.json `available`)."""
    d = data_dir or DATA_DIR
    dispo = (_load(os.path.join(d, "seasons.json"), {}) or {}).get("available") or []
    ix = {y: _load(os.path.join(d, f"index-{y}.json"), None) for y in dispo}
    return periode_de_courses({y: v for y, v in ix.items() if v}, today or dt.date.today())


def write_riders_files(seasons: List[int], current: int, by_season: Dict[int, List[Dict]],
                       today: dt.date) -> None:
    """Fiches coureurs (data/riders-<année>.json) : saison courante recalculée à chaque passage avec le classement
    UCI du jour (ainsi que la suivante pendant l'intersaison) ; saisons passées calculées une seule fois.
    Une saison terminée qui a son classement de fin de saison (data/ranking-<S>.json, `classements_fin_calendrier`) prend
    ce classement-là, et non celui du jour (qui désigne la saison UCI suivante) ; une saison passée déjà écrite avec un
    autre classement est recalculée une fois avec lui (la date du classement est notée dans le fichier : pas de boucle)."""
    ranking = _ranking_du_jour(today)
    for y in seasons:
        path = os.path.join(DATA_DIR, f"riders-{y}.json")
        fin = _load(os.path.join(DATA_DIR, f"ranking-{y}.json"), None)
        if not (isinstance(fin, dict) and fin.get("season") == y and fin.get("rows")):
            fin = None
        ancien = None
        if y < current and os.path.exists(path):
            ecrit = _load(path, {}) or {}
            meta = ecrit.get("ranking") or {}
            a_jour = (ecrit.get("regle") or 0) >= riders.REGLE
            if a_jour and (not fin or meta.get("date") == fin.get("date")):
                continue
            ancien = ecrit if not fin else None
        rk = fin or (ranking if y >= current else None)
        data = riders.build_riders(by_season.get(y, []), rk, season=y)
        if ancien:                      # recalcul sans classement de fin de saison : les rangs déjà écrits sont gardés
            data["ranking"] = ancien.get("ranking")
            for rid, f in data["riders"].items():
                for champ in ("uci_rank", "uci_points"):
                    valeur = (ancien.get("riders") or {}).get(rid, {}).get(champ)
                    if valeur is not None:
                        f[champ] = valeur
        _dump_if_changed(path, data)


def write_season_indexes(current: int, computed: Dict[int, Dict], today: Optional[dt.date] = None) -> None:
    """Un index par saison (data/index-<année>.json) pour le calendrier de la page, plus data/seasons.json.
    Les saisons calculées ce passage (`computed`, dont la courante et, pendant l'intersaison, la suivante) sont écrites
    telles quelles ; les saisons passées sont reconstruites depuis leurs fichiers de course (conservés), sans
    calendrier à venir, en gardant leur dernier classement FDJ connu. Les saisons à archiver (`saisons_a_archiver`) ne
    sont plus listées (`seasons.json.available`) ni réécrites : elles rejoignent le dépôt d'archives
    (`migrer_saisons_anciennes`, lancée par le workflow de ce dépôt-là) ; leurs fichiers restent en place ici jusqu'à
    ce que l'index public des archives les déclare `complete` (`retirer_saisons_archivees`, appelée en fin de passage)."""
    if not isinstance(computed, dict) or "races" in computed:   # compatibilité : un seul index (saison courante)
        computed = {current: computed}
    by_season: Dict[int, List[Dict]] = {}
    noms_par_saison: Dict[int, List[str]] = {}
    for fname in os.listdir(RACES_DIR):
        if fname.endswith(".json"):
            r = _load(os.path.join(RACES_DIR, fname), None)
            if r and isinstance(r.get("season"), int):
                by_season.setdefault(r["season"], []).append(r)
                noms_par_saison.setdefault(r["season"], []).append(fname)
    candidates = sorted({y for y in by_season if y <= current} | set(computed), reverse=True)
    today = today or dt.date.today()
    indexes: Dict[int, Dict] = {}
    for y in candidates:
        if y in computed:
            indexes[y] = computed[y]
        else:
            old = _load(os.path.join(DATA_DIR, f"index-{y}.json"), {})
            indexes[y] = build_index(by_season.get(y, []), y, [], old.get("fdj_united_series"))
    # Rotation : une saison S quitte le calendrier quand S+1 est terminée depuis plus de 14 jours (voir
    # saisons_a_archiver) ; ses fichiers restent en place jusqu'à ce que le dépôt d'archives la publie (complete).
    for y in range(min(candidates, default=current), current + 2):   # S+1 d'une saison présente
        if y not in indexes:
            ix = _load(os.path.join(DATA_DIR, f"index-{y}.json"), None)
            if ix:
                indexes[y] = ix
    a_archiver = set(saisons_a_archiver([y for y in candidates if y < current], indexes, today))
    seasons = [y for y in candidates if y not in a_archiver]
    for y in seasons:
        _dump_if_changed(os.path.join(DATA_DIR, f"index-{y}.json"), indexes[y])
    try:   # calendrier par jour (année civile) : donnée dérivée, jamais bloquante
        fiches = [r for y in sorted(by_season) for r in by_season[y]]
        avenir = [u for y in indexes for u in indexes[y].get("upcoming") or []]
        for y in seasons:
            _dump_if_changed(os.path.join(DATA_DIR, f"jours-{y}.json"), construire_jours(y, fiches, avenir, today, lire_parcours(avenir)), ignore=())
    except Exception as e:
        print(f"[WARN] [JOURS] calendrier par jour non écrit : {type(e).__name__} : {e}")
    classements_fin_calendrier(today, seasons)   # classement de fin des saisons terminées du Calendrier (jamais bloquant), avant les fiches coureurs
    write_riders_files(seasons, current, by_season, today)
    _dump_if_changed(os.path.join(DATA_DIR, "seasons.json"), {"current": current, "available": seasons}, ignore=())
    a_retirer = [y for y in sorted(a_archiver)
                 if noms_par_saison.get(y) or any(os.path.exists(os.path.join(DATA_DIR, f"{pre}-{y}.json"))
                                                  for pre in ("index", "riders", "ranking", "jours"))]
    if a_retirer:   # une seule lecture réseau par passage, et seulement s'il reste des fichiers à retirer
        retirer_saisons_archivees(a_retirer, charger_index_archives(), noms_par_saison)


def charger_index_archives() -> Optional[Dict]:
    """Index public du dépôt d'archives (ARCHIVES_INDEX_URL) ; None si injoignable ou invalide (rien ne sera supprimé)."""
    try:
        ix = netutil.fetch_json(ARCHIVES_INDEX_URL)
    except Exception as e:   # jamais bloquant
        print(f"[WARN] [ROTATION] index des archives illisible : {e}")
        return None
    return ix if isinstance(ix, dict) and isinstance(ix.get("seasons"), list) else None


def retirer_saisons_archivees(saisons: List[int], index_archives: Optional[Dict],
                              noms_par_saison: Dict[int, List[str]]) -> List[int]:
    """Retire de data/ (races/<id>.json, index-<S>.json, riders-<S>.json, ranking-<S>.json) les saisons S de `saisons` (saisons à
    archiver) que `index_archives` (index public des archives) déclare `complete: true`. `index_archives` absent ou
    invalide (None) : rien n'est supprimé. Renvoie les saisons retirées."""
    if not isinstance(index_archives, dict):
        return []
    completes = {s.get("season") for s in index_archives.get("seasons") or []
                 if isinstance(s, dict) and s.get("complete") is True}
    retirees = []
    for annee in saisons:
        if annee not in completes:
            continue
        for fname in noms_par_saison.get(annee, []):
            try:
                os.remove(os.path.join(RACES_DIR, fname))
            except FileNotFoundError:
                pass
        for nom in (f"index-{annee}.json", f"riders-{annee}.json", f"ranking-{annee}.json", f"jours-{annee}.json"):
            try:
                os.remove(os.path.join(DATA_DIR, nom))
            except FileNotFoundError:
                pass
        print(f"[ROTATION] saison {annee} archivée dans courses-cyclistes-archives : fichiers retirés de data/")
        retirees.append(annee)
    return retirees


def race_path(race_id: str) -> str:
    return os.path.join(RACES_DIR, f"{race_id}.json")


# --------------------------------------------------------------------------- calculs dérivés

def _ref(race: Dict, rider_id: Optional[str]) -> Optional[Dict]:
    return (race.get("riders") or {}).get(rider_id) if rider_id else None


def _first(rows: List[Dict]) -> Optional[Dict]:
    for r in rows or []:
        if r.get("rank") == 1:
            return r
    return None


def _main_classif(stage: Dict, race_type: str) -> List[Dict]:
    return (stage.get("results") or {}).get("stage") or []


def _derniere_disputee(race: Dict) -> int:
    """Indice de la dernière étape non annulée (la dernière si toutes le sont)."""
    for i in range(len(race["stages"]) - 1, -1, -1):
        if not race["stages"][i].get("cancelled"):
            return i
    return len(race["stages"]) - 1


def _gc_after(race: Dict, idx: int) -> List[Dict]:
    """Général après l'étape idx ; pour la dernière étape d'une course terminée, repli sur le final."""
    gc = ((race["stages"][idx].get("results") or {}).get("gc")) or []
    if not gc and idx == len(race["stages"]) - 1 and race.get("final"):
        gc = race["final"].get("gc") or []
    return gc


def _french(race: Dict, row: Dict) -> bool:
    ref = _ref(race, row.get("rider_id"))
    return bool(ref and ref.get("is_french"))


def _best_french_row(race: Dict, rows: List[Dict]) -> Optional[Dict]:
    ranked = [r for r in rows if r.get("rank") and _french(race, r)]
    return min(ranked, key=lambda r: r["rank"]) if ranked else None


def _vainqueur_classement(race: Dict, stage: Optional[Dict], rows: List[Dict]) -> Optional[Dict]:
    """Vainqueur d'un classement d'étape ou de course : l'équipe pour un contre-la-montre par équipes."""
    if uci.est_ttt(stage):
        return uci.vainqueur_ttt(rows, race.get("riders") or {})
    win = _first(rows)
    return _ref(race, win["rider_id"]) if win else None


def _meilleur_francais(race: Dict, stage: Optional[Dict], rows: List[Dict]) -> Optional[Dict]:
    """{"rider", "rank"} du classement d'étape ou de course (équipe française pour un chrono par équipes)."""
    if uci.est_ttt(stage):
        p = uci.meilleure_equipe_fr_ttt(rows, race.get("riders") or {})
        return {"rider": p["equipe"], "rank": p["rank"]} if p else None
    bf = _best_french_row(race, rows)
    return {"rider": _ref(race, bf["rider_id"]), "rank": bf["rank"]} if bf else None


def compute_stage_highlights(race: Dict, idx: int) -> List[Dict]:
    """Français du top 20 de l'étape ou du top 20 du général (rangs et écarts tels que publiés)."""
    stage = race["stages"][idx]
    st_rows = _main_classif(stage, race["race_type"])
    gc_rows = _gc_after(race, idx) if race["race_type"] == "stage_race" else []
    # chrono par équipes : aucun rang d'étape individuel
    st_rank = {} if uci.est_ttt(stage) else {r["rider_id"]: r for r in st_rows if r.get("rank")}
    gc_rank = {r["rider_id"]: r for r in gc_rows if r.get("rank")}
    ids = [rid for rid, r in st_rank.items() if r["rank"] <= 20] + \
          [rid for rid, r in gc_rank.items() if r["rank"] <= 20]
    out, seen = [], set()
    for rid in ids:
        if rid in seen or not (_ref(race, rid) or {}).get("is_french"):
            continue
        seen.add(rid)
        out.append({
            "rider": _ref(race, rid),
            "stage_rank": (st_rank.get(rid) or {}).get("rank"),
            "gc_rank": (gc_rank.get(rid) or {}).get("rank"),
            "gc_gap_s": (gc_rank.get(rid) or {}).get("gap_s"),
        })
    out.sort(key=lambda h: (h["stage_rank"] or 999, h["gc_rank"] or 999))
    return out


def _gc_vainqueur(race: Dict, finished: bool) -> List[Dict]:
    """Général qui désigne le vainqueur d'une course par étapes : le général FINAL d'une course terminée quand il a une ligne de
    rang 1 (le général de la dernière étape peut ne pas la contenir : déclassement ; ou ne pas être la dernière étape
    chronologique : demi-étapes mal ordonnées) ; sinon le général après la dernière étape (comportement historique)."""
    if finished:
        fin = ((race.get("final") or {}).get("gc")) or []
        if _first(fin):
            return fin
    return _gc_after(race, _derniere_disputee(race))


def _vainqueur_etapes(race: Dict, finished: bool) -> Tuple[Optional[Dict], Optional[Dict], Optional[Dict]]:
    """(leader, winner, best_french) d'une course par étapes ; leader = winner pour une course terminée. Pure : ne modifie rien."""
    gc = _gc_vainqueur(race, finished)
    lead = _first(gc)
    ref = _ref(race, lead["rider_id"]) if lead else None
    bf = _best_french_row(race, gc)
    best = {"rider": _ref(race, bf["rider_id"]), "rank": bf["rank"], "classification": "gc"} if bf else None
    return ref, (ref if finished else None), best


def finalize_race(race: Dict, today: dt.date) -> None:
    """Statut, vainqueur, leader, meilleur Français (déterministe, depuis les classements publiés)."""
    stages = race.get("stages") or []
    race["stages_done"] = len(stages)
    end = _date(race.get("end_date"))
    finished = bool(race.get("final")) or (end is not None and end < today)
    race["status"] = "finished" if finished else "in_progress"
    race["winner"] = race["leader"] = race["best_french"] = None
    if not stages:
        return
    if race["race_type"] == "one_day":
        rows = (race.get("final") or {}).get("stage") or _main_classif(stages[-1], "one_day")
        race["winner"] = _vainqueur_classement(race, stages[-1], rows)
        bf = _meilleur_francais(race, stages[-1], rows)
        if bf:
            race["best_french"] = dict(bf, classification="stage")
    else:
        leader, winner, bf = _vainqueur_etapes(race, finished)
        race["leader"], race["winner"], race["best_french"] = leader, winner, bf
    for i in range(len(stages)):
        stages[i]["french_highlights"] = compute_stage_highlights(race, i)


def stage_key(race: Dict, idx: int) -> str:
    st = race["stages"][idx]
    return f"{race['id']}:{uci.ref_etape(st)}"


def stage_label(st: Dict) -> str:
    if st.get("number") is None:
        return "Course"
    lab = st.get("name") or (f"Étape {st['number']}" if st["number"] else "Prologue")
    if st.get("start") and st.get("finish"):
        lab += f" · {st['start']} → {st['finish']}"
    return lab


def _stage_fingerprint(st: Dict) -> Tuple:
    rows = (st.get("results") or {}).get("stage") or []
    return (len(rows), tuple((r.get("rider_id"), r.get("rank")) for r in rows[:5]))


# --------------------------------------------------------------------------- collecte d'une course

def _stories(race: Dict, idx: int, aso_ref: Optional[Dict], cn_items: List[Dict]) -> List[str]:
    st = race["stages"][idx]
    out = []
    if aso_ref:
        txt = aso.get_story(aso_ref, st.get("number"))
        if txt:
            out.append(txt)
    nom = race.get("source_name") or race["name"]       # les récits emploient le nom de la source, pas le nom français
    if race.get("country") == "FRA" and race["category"] not in ("WT",):
        txt = directvelo.find_story(nom, st.get("date"))
        if txt:
            out.append(txt)
    txt = cyclingnews.find_story(cn_items, nom, st.get("date"), st.get("number"))
    if txt:
        out.append(txt)
    return out


def collect_race(comp: Dict, category: str, reason: str, previous: Optional[Dict], today: dt.date,
                 cn_items: List[Dict], fetched: Optional[Dict] = None, archive: bool = False,
                 suffixe: str = "") -> Optional[Dict]:
    """`archive` : saison passée (mode archives) : ni ASO, ni récits, ni Gemini ; résumé de repli déterministe."""
    data = fetched if fetched is not None else uci.get_race(comp)
    if not data or not data.get("stages"):
        print(f"[WARN] {comp['name']} : aucun résultat UCI exploitable")
        return previous
    race_type = data.get("race_type") or ("one_day" if len(data["stages"]) == 1 else "stage_race")
    race = {
        "id": f"uci-{comp['competition_id']}{suffixe}", "name": comp["name"], "country": comp.get("country"),
        "flag": comp.get("flag"), "uci_class": comp.get("uci_class"), "category": category,
        "race_type": race_type,
        "start_date": comp.get("start_date"), "end_date": comp.get("end_date"),
        "stages_total": data.get("stages_total"), "selection_reason": reason, "sources": ["uci"],
        "stages": data["stages"],
        # course d'un jour : uci.py fait pointer `final` vers stages[0].results -> inutile de le dupliquer
        "final": None if race_type == "one_day" else data.get("final"),
        "riders": data.get("riders") or {}, "_complete": data.get("complete", True),
    }
    if comp.get("source_name"):
        race["source_name"] = comp["source_name"]
    uci.corriger_fiche(race)       # étapes annulées, corrections documentées (avant tout calcul)
    aso_ref = None if archive else aso.match_race(race["name"], race["start_date"])
    prev_stages = {uci.ref_etape(s): s for s in (previous or {}).get("stages") or []}
    for idx, st in enumerate(race["stages"]):
        old = prev_stages.get(uci.ref_etape(st))
        if old and old.get("route") and not st.get("route"):
            st["route"] = old["route"]
        if aso_ref and not (old and old.get("_aso_done")):
            aso.enrich_stage(aso_ref, st.get("number"), st)
            st["_aso_done"] = True
            if "aso" not in race["sources"]:
                race["sources"].append("aso")
        elif old and old.get("_aso_done"):
            st["_aso_done"] = True
            if "aso" not in race["sources"]:
                race["sources"].append("aso")
    finalize_race(race, today)

    # Résumés : conservés si l'étape n'a pas changé ; Gemini seulement pour les étapes récentes.
    for idx, st in enumerate(race["stages"]):
        old = prev_stages.get(uci.ref_etape(st))
        # Seuls les résumés Gemini sont conservés ; le repli déterministe est toujours recalculé (gratuit).
        if archive:
            txt, src = agents_flash.build_fallback_summary(race, idx), "fallback"
            st["ai_summary"], st["summary_source"] = (txt, src) if txt else (None, None)
            continue
        if old and old.get("ai_summary") and old.get("summary_source") == "gemini" \
                and _stage_fingerprint(old) == _stage_fingerprint(st):
            st["ai_summary"], st["summary_source"] = old["ai_summary"], old.get("summary_source")
            continue
        if _is_recent(st, today, AI_DAYS) and not st.get("cancelled"):
            stories = _stories(race, idx, aso_ref, cn_items)
            txt, src = agents_flash.summarize_stage(race, idx, stories)
        else:
            txt, src = agents_flash.build_fallback_summary(race, idx), "fallback"
        st["ai_summary"], st["summary_source"] = (txt, src) if txt else (None, None)
    race["updated_at"] = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return race


def _is_recent(st: Dict, today: dt.date, days: int) -> bool:
    d = _date(st.get("date"))
    return d is not None and (today - d).days <= days


def _needs_refresh(comp: Dict, previous: Optional[Dict], today: dt.date) -> bool:
    if previous is None:
        return True
    end = _date(comp.get("end_date"))
    return (end is None or (today - end).days <= REFRESH_DAYS or previous.get("status") != "finished"
            or previous.get("_complete") is False)


# --------------------------------------------------------------------------- championnats et Jeux olympiques

# Version de la règle « une course hommes élite par épreuve » ; marque `_champ_v` des fiches de championnat écrites.
CHAMP_VERSION = 1


def ids_championnat(competition_id: Any) -> List[str]:
    return [f"uci-{competition_id}{x}" for x in uci.SUFFIXES_EPREUVE]


def champ_a_jour(fiche: Dict) -> bool:
    return (fiche.get("_champ_v") or 0) >= CHAMP_VERSION and fiche.get("_complete") is not False


def collecter_championnat(comp: Dict, category: str, reason: str, anciennes: Dict[str, Dict], today: dt.date,
                          cn_items: List[Dict], archive: bool = False) -> Optional[Tuple[Dict[str, Dict], List[str]]]:
    """({identifiant: fiche}, identifiants à retirer) des épreuves hommes élite ; None si la source ne répond pas.
    `anciennes` : fiches existantes de la compétition. Seule une fiche écrite par l'ancienne règle (sans `_champ_v`) peut
    être retirée, et seulement si toutes les épreuves retenues ont été lues."""
    datas = uci.get_courses(comp)
    if datas is None:
        return None
    nouvelles: Dict[str, Dict] = {}
    echec = False
    for data in datas:
        rid = f"uci-{comp['competition_id']}{data['suffixe']}"
        if not data.get("complete", True):          # une lecture a échoué : on ne retire rien
            echec = True
        if not data.get("stages"):
            continue
        variante = dict(comp, name=data["nom"], source_name=comp.get("source_name") or comp.get("name"),
                        start_date=data.get("date") or comp.get("start_date"), end_date=data.get("date") or comp.get("end_date"))
        race = collect_race(variante, category, reason, anciennes.get(rid), today, cn_items, data, archive=archive,
                            suffixe=data["suffixe"])
        if race:
            race["_champ_v"] = CHAMP_VERSION
            nouvelles[rid] = race
    retirer = [] if echec else [i for i, f in anciennes.items() if i not in nouvelles and not f.get("_champ_v")]
    return nouvelles, retirer


def _fiches_championnat(rdir: str, competition_id: Any) -> Dict[str, Dict]:
    fiches = {i: _load(os.path.join(rdir, f"{i}.json"), None) for i in ids_championnat(competition_id)}
    return {i: f for i, f in fiches.items() if isinstance(f, dict)}


def _championnat_en_archive(comp: Dict, category: str, reason: str, annee: int, rdir: str, today: dt.date) -> bool:
    """Collecte d'un championnat dans un dossier d'archive (fiches compactées, anciennes fiches fautives retirées).
    False : la source n'a pas répondu (les fiches existantes sont conservées)."""
    res = collecter_championnat(comp, category, reason, _fiches_championnat(rdir, comp["competition_id"]), today, [],
                                archive=True)
    if res is None:
        return False
    nouvelles, retirer = res
    for rid, race in nouvelles.items():
        race["season"] = annee
        race["_temps_v"] = TEMPS_VERSION
        _dump(os.path.join(rdir, f"{rid}.json"), compact_race(race))
    for rid in retirer:
        os.remove(os.path.join(rdir, f"{rid}.json"))
        print(f"[CHAMPIONNATS] {annee} : {rid} retirée (aucune épreuve hommes élite à cet identifiant)")
    return True


def championnats_a_reprendre(rdir: str, only: str = "") -> List[Dict]:
    """Une fiche par compétition de championnat d'un dossier à recollecter : écrite par l'ancienne règle, ou temps
    manquants. Les plus récentes d'abord."""
    fiches: Dict[str, Dict] = {}
    for r in charger_courses_archive(os.path.dirname(rdir)):
        if not (uci.est_championnat(r) and comp_depuis_fiche(r)):
            continue
        if only and only.lower() not in str(r.get("source_name") or r.get("name") or "").lower():
            continue
        if (r.get("_champ_v") or 0) < CHAMP_VERSION or archive_a_recollecter(r):
            fiches.setdefault(str(comp_depuis_fiche(r)["competition_id"]), r)
    return sorted(fiches.values(), key=lambda r: r.get("start_date") or "", reverse=True)


# --------------------------------------------------------------------------- corrections des fiches écrites (sans réseau)

def _corriger_existante(race: Dict, today: dt.date) -> bool:
    """Étapes annulées et corrections_etapes.json sur une fiche déjà écrite : recalcule vainqueur, Français et résumés
    automatiques. True si la fiche change (idempotent)."""
    modif = False
    if uci.corriger_fiche(race):
        finalize_race(race, today)
        for idx, st in enumerate(race.get("stages") or []):
            if st.get("summary_source") != "gemini" or st.get("cancelled"):
                _resumer_sans_ia(race, idx)
        modif = True
    return _corriger_ttt(race) or modif


def _resumer_sans_ia(race: Dict, idx: int) -> None:
    st = race["stages"][idx]
    txt = agents_flash.build_fallback_summary(race, idx)
    st["ai_summary"], st["summary_source"] = (txt, "fallback") if txt else (None, None)


def _corriger_ttt(race: Dict) -> bool:
    """Chronos par équipes d'une fiche écrite par l'ancienne règle : vainqueur / meilleur Français d'une course d'un jour,
    Français en vue et résumé des seules étapes `ttt` (un résumé IA antérieur nommait un coureur : remplacé). Idempotent."""
    stages = race.get("stages") or []
    idxs = [i for i, st in enumerate(stages) if uci.est_ttt(st)]
    if not idxs:
        return False
    avant = compact_race(race)
    if race.get("race_type") == "one_day":
        rows = (race.get("final") or {}).get("stage") or _main_classif(stages[-1], "one_day")
        race["winner"] = _vainqueur_classement(race, stages[-1], rows)
        bf = _meilleur_francais(race, stages[-1], rows)
        race["best_french"] = dict(bf, classification="stage") if bf else None
    for i in idxs:
        stages[i]["french_highlights"] = compute_stage_highlights(race, i)
        _resumer_sans_ia(race, i)
    apres = compact_race(race)
    for fiche in (avant, apres):      # les clés absentes et les clés nulles se valent
        for k in ("winner", "leader", "best_french"):
            if fiche.get(k) is None:
                fiche.pop(k, None)
    return avant != apres


def corriger_dossier(rdir: str, today: dt.date, compacter: bool = False) -> int:
    n = 0
    if os.path.isdir(rdir):
        for f in sorted(os.listdir(rdir)):
            r = _load(os.path.join(rdir, f), None) if f.endswith(".json") else None
            if isinstance(r, dict) and r.get("stages") and _corriger_existante(r, today):
                _dump(os.path.join(rdir, f), compact_race(r) if compacter else r)
                print(f"[CORRECTIONS] {f[:-5]} : {r.get('name')}")
                n += 1
    return n


def reconstruire_saison_archive(dossier: str, annee: int) -> None:
    """index.json et riders.json d'une saison close recalculés d'après ses fiches et son ranking.json (sans classement relu)."""
    courses = charger_courses_archive(dossier)
    idx = build_index(courses, annee, [], None)
    idx["archive"], idx["complete"] = True, True
    _dump_if_changed(os.path.join(dossier, "index.json"), idx)
    fiches = riders.build_riders(courses, _load(os.path.join(dossier, "ranking.json"), None), now=_fin_de_saison(annee), season=annee)
    _dump_if_changed(os.path.join(dossier, "riders.json"), fiches, ignore=())


# --------------------------------------------------------------------------- index

def _avec_cle(ligne: Dict, alias: Dict[str, str]) -> Dict:
    """Ligne d'index + `k` = clé canonique quand le nom a changé (le calendrier et les résultats nomment parfois autrement la même course :
    favoris et fiche d'épreuve). Calendrier de la LNC (épreuves de la Ligue nationale, toutes en France) : pays complété, il n'y est pas écrit."""
    ligne = {c: v for c, v in ligne.items() if c != "k"}
    if ligne.get("source") == "lnc" and not ligne.get("country"):
        ligne.update(country="FRA", flag="fr")
    k = _cle_suivie(ligne.get("name"), ligne.get("country"), alias)
    return {**ligne, "k": k} if k else ligne


def build_index(races: List[Dict], season: int, upcoming: List[Dict], fdj: Optional[Dict]) -> Dict:
    alias = charger_alias(os.path.join(RACINE, "alias_courses.json"))
    races = sorted(races, key=lambda r: (r.get("start_date") or "", r["name"]))
    latest, wins = [], []
    for race in races:
        for idx, st in enumerate(race.get("stages") or []):
            ref = _vainqueur_classement(race, st, _main_classif(st, race["race_type"]))
            if not ref:
                continue
            bf = _meilleur_francais(race, st, _main_classif(st, race["race_type"]))
            latest.append({
                "race_id": race["id"], "race_name": race["name"], "stage_number": st.get("number"),
                "date": st.get("date"), "label": stage_label(st), "winner": ref,
                "best_french": bf,
                "ai_summary": st.get("ai_summary"),
            })
            if ref and ref.get("is_french"):
                wins.append({"date": st.get("date"), "race_id": race["id"], "stage_number": st.get("number"),
                             "rider": ref["name"], "rider_id": ref.get("id"), "race_name": race["name"],
                             "label": stage_label(st)})
        if race["race_type"] == "stage_race" and race.get("status") == "finished" and \
                (race.get("winner") or {}).get("is_french"):
            w = race["winner"]
            wins.append({"date": race.get("end_date"), "race_id": race["id"], "stage_number": None,
                         "rider": w["name"], "rider_id": w.get("id"), "race_name": race["name"],
                         "label": "Classement général final"})
    latest.sort(key=lambda x: (x["date"] or "", x["stage_number"] or 0), reverse=True)
    wins.sort(key=lambda x: x["date"] or "", reverse=True)
    return {
        "generated_at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "season": season,
        "races": [_avec_cle({k: r.get(k) for k in SUMMARY_KEYS}, alias) for r in races],
        "upcoming": [_avec_cle(u, alias) for u in upcoming],
        "latest": latest[:LATEST_COUNT],
        "fdj_united_series": fdj,
        "french_wins": wins,
        "notification": {"send": False, "title": "", "message": ""},
    }


# --------------------------------------------------------------------------- calendrier par jour (jours-<année>.json)

_ORDRE_CATEGORIES = {"WT": 0, "Pro": 1, "Champ.": 2, "FDJ": 3, ".1": 4, ".2": 5}


def _plein(d: Dict) -> Dict:
    """Sans les valeurs absentes (clé absente = donnée absente ; 0 est une valeur)."""
    return {k: v for k, v in d.items() if v not in (None, "", False)}


def _coureur_jour(ref: Optional[Dict], equipe: bool = True) -> Optional[Dict]:
    """{id, n, f, eq, fr} d'un coureur, {n, equipe: 1} d'une équipe (contre-la-montre par équipes)."""
    if not ref or not ref.get("name"):
        return None
    if ref.get("equipe"):
        return _plein({"n": ref["name"], "equipe": 1, "fr": 1 if ref.get("is_french") else None})
    return _plein({"id": ref.get("id"), "n": ref["name"], "f": ref.get("flag"), "eq": ref.get("team") if equipe else None,
                   "fr": 1 if ref.get("is_french") else None})


def _francais_jour(bf: Optional[Dict]) -> Optional[Dict]:
    ref = _coureur_jour((bf or {}).get("rider"))
    if not ref:
        return None
    return _plein({"id": ref.get("id"), "n": ref["n"], "eq": ref.get("eq"), "rg": bf.get("rank"), "equipe": ref.get("equipe")})


def _jours_entre(debut: Optional[str], fin: Optional[str]) -> List[str]:
    d, f = _date(debut), _date(fin or debut)
    if not d or not f or f < d or (f - d).days > 40:       # aucune course ne dure davantage : date douteuse, un seul jour
        return [debut] if d else []
    return [(d + dt.timedelta(days=i)).isoformat() for i in range((f - d).days + 1)]


def _entrees_course(race: Dict) -> List[Tuple[str, Dict]]:
    """[(date, entrée)] d'une fiche : une par étape publiée (une pour une course d'un jour), puis, pour une course par étapes en cours,
    un jour « prévu » par date restante jusqu'à la fin."""
    etapes = race.get("stages") or []
    multi = race.get("race_type") == "stage_race"
    finie = race.get("status") == "finished"
    sortie: List[Tuple[str, Dict]] = []
    for idx, st in enumerate(etapes):
        date = st.get("date") or (None if multi else race.get("start_date"))
        if not _date(date):
            continue
        rows = ((race.get("final") or {}).get("stage") if not multi else None) or _main_classif(st, race.get("race_type"))
        annulee = bool(st.get("cancelled"))
        e: Dict[str, Any] = {"r": race["id"]}
        if multi and st.get("number") is not None:
            e["s"] = uci.ref_etape(st)
            e["l"] = st.get("name") or (f"Étape {st['number']}" if st["number"] else "Prologue")
        e.update(_plein({"t": st.get("type"), "de": st.get("start"), "vers": st.get("finish"),
                         "km": (st.get("route") or {}).get("distance_km")}))
        e["st"] = "annule" if annulee else "fini" if rows or (finie and not multi) else "prevu"
        if not annulee:
            v = _coureur_jour(_vainqueur_classement(race, st, rows) if rows else (None if multi else race.get("winner")))
            fr = _francais_jour(_meilleur_francais(race, st, rows) if rows else (None if multi else race.get("best_french")))
            if v:
                e["v"] = v
            if fr:
                e["fr"] = fr
            if multi:
                gc = _gc_vainqueur(race, True) if finie and idx == _derniere_disputee(race) else _gc_after(race, idx)
                tete = _first(gc)
                lg = _coureur_jour(_ref(race, tete["rider_id"]), equipe=False) if tete else None
                if lg:
                    e["lg"] = lg
        sortie.append((date, e))
    if multi and not finie:
        connus = max((d for d, _ in sortie), default="")
        sortie += [(j, {"r": race["id"], "st": "prevu"}) for j in _jours_entre(race.get("start_date"), race.get("end_date")) if j > connus]
    return sortie


def _cle_suivie(nom: Optional[str], pays: Optional[str], alias: Dict[str, str]) -> Optional[str]:
    """Clé canonique d'une course, seulement si elle diffère de la clé tirée de son nom (changement de nom : `alias_courses.json`)."""
    return alias.get(cle_edition(nom, pays) or "")


def construire_jours(annee: int, courses: List[Dict], a_venir: List[Dict] = (), aujourdhui: Optional[dt.date] = None,
                     parcours: Optional[Dict[str, Dict]] = None, alias: Optional[Dict[str, str]] = None) -> Dict:
    """Contenu de `jours-<année>.json` (année CIVILE) : {annee, courses: {id: …}, jours: {date: [entrées]}}. Pure : `courses` = fiches
    (saisons UCI quelconques, les premières priment en cas de doublon d'identifiant), `a_venir` = entrées `upcoming` des index (sans
    fiche : identifiant « av-<nom>-<début> », `av: 1`). Seuls les jours de l'année sont gardés. `k` = clé canonique (voir `_cle_suivie`)."""
    if alias is None:
        alias = charger_alias(os.path.join(RACINE, "alias_courses.json"))
    prefixe = f"{annee}-"
    metas: Dict[str, Dict] = {}
    jours: Dict[str, List[Dict]] = {}
    vus: set = set()
    connues: List[Dict] = []
    for race in courses:
        rid = race.get("id")
        if not rid or rid in vus:
            continue
        vus.add(rid)
        connues.append(race)
        lot = [(d, e) for d, e in _entrees_course(race) if d.startswith(prefixe)]
        if lot:
            metas[rid] = _plein({"n": race.get("name"), "p": race.get("country"), "f": race.get("flag"), "cl": race.get("uci_class"),
                                 "cat": race.get("category"), "e": 1 if race.get("race_type") == "stage_race" else None,
                                 "d": race.get("start_date"), "a": race.get("end_date"),
                                 "k": _cle_suivie(race.get("name"), race.get("country"), alias)})
            for d, e in lot:
                jours.setdefault(d, []).append(e)
    iso = aujourdhui.isoformat() if aujourdhui else ""
    for u in a_venir:
        debut, fin = u.get("start_date"), u.get("end_date") or u.get("start_date")
        if not (u.get("name") and _date(debut) and _date(fin)) or fin < iso:
            continue
        rid = f"av-{netutil.slugify(u['name'])}-{debut}"
        deja = any(abs((_date(c.get("start_date")) - _date(debut)).days) <= 3 and
                   (cle_edition(c.get("name"), c.get("country")) == cle_edition(u.get("name"), u.get("country"))
                    or selection._noms_proches(c.get("name", ""), u["name"]))
                   for c in connues if _date(c.get("start_date")))
        dates = [d for d in _jours_entre(debut, fin) if d.startswith(prefixe)]
        if deja or rid in metas or not dates:
            continue
        metas[rid] = _plein({"n": u["name"], "p": u.get("country"), "f": u.get("flag"), "cl": u.get("uci_class"), "cat": u.get("category"),
                             "e": 1 if fin > debut else None, "d": debut, "a": fin, "av": 1,
                             "k": _cle_suivie(u["name"], u.get("country"), alias)})
        etapes = ((parcours or {}).get(u.get("parcours") or "") or {}).get("etapes") or []
        if etapes:                              # parcours publié : une ligne par étape, rien les jours de repos
            for e in etapes:
                if e["date"].startswith(prefixe):
                    genre = netutil.normalize(e.get("type") or "")
                    jours.setdefault(e["date"], []).append(_plein({
                        "r": rid, "st": "prevu", "l": f"Étape {e['n']}" if "n" in e else None, "de": e.get("de"),
                        "vers": e.get("vers"), "km": e.get("km"),
                        "t": ("ttt" if "par equipe" in genre else "itt") if genre.startswith("c l m") else None}))
            continue
        for d in dates:
            jours.setdefault(d, []).append({"r": rid, "st": "prevu"})

    def ordre(e: Dict) -> Tuple:
        m = metas[e["r"]]
        francais = bool(e.get("fr") or (e.get("v") or {}).get("fr") or (e.get("lg") or {}).get("fr"))
        return (_ORDRE_CATEGORIES.get(m.get("cat"), 9), not francais, netutil.normalize(m.get("n") or ""), e["r"], e.get("s") or "")
    return {"annee": annee, "courses": dict(sorted(metas.items())), "jours": {d: sorted(l, key=ordre) for d, l in sorted(jours.items())}}


def ecrire_jours_archives(archives_dir: str, data_dir: str) -> List[int]:
    """`<année>/jours.json` de chaque saison d'archive (local, sans requête) : fiches des dossiers <année> et <année + 1> (courses de fin
    d'année rangées dans la saison UCI suivante) et de data/races (saison pas encore archivée, lue seulement). Réécrit si le contenu change."""
    annees = sorted(int(n) for n in os.listdir(archives_dir) if n.isdigit() and os.path.isdir(os.path.join(archives_dir, n))) \
        if os.path.isdir(archives_dir) else []
    calendrier = charger_courses_archive(data_dir)
    cache: Dict[int, List[Dict]] = {}
    ecrites = []
    for annee in annees:
        for y in [k for k in cache if k < annee]:
            del cache[y]
        for y in (annee, annee + 1):
            if y in annees and y not in cache:
                cache[y] = charger_courses_archive(os.path.join(archives_dir, str(y)))
        doc = construire_jours(annee, cache.get(annee, []) + cache.get(annee + 1, []) + calendrier)
        if _dump_if_changed(os.path.join(archives_dir, str(annee), "jours.json"), doc, ignore=()):
            ecrites.append(annee)
    return ecrites


# --------------------------------------------------------------------------- point d'entrée

def _saison_de(date_iso: Optional[str]) -> Optional[int]:
    """Saison UCI d'une date (bornes officielles) ; repli : année civile, ou la suivante après le 18 octobre."""
    if not date_iso:
        return None
    y = uci.season_for(date_iso)
    if y:
        return y
    d = _date(date_iso)
    return d.year + 1 if d and (d.month, d.day) > (10, 18) else (d.year if d else None)


def fdj_conserve(neuf: Optional[Dict], saison: int) -> Optional[Dict]:
    """Bloc FDJ United Series publié : LNC injoignable ou page illisible = le bloc précédent de la MÊME saison est gardé tel quel (avec sa
    date `updated`) ; classement lu mais manches illisibles = manches précédentes gardées."""
    ancien = None
    for nom in ("index.json", f"index-{saison}.json"):
        ix = _load(os.path.join(DATA_DIR, nom), None)
        if ix and ix.get("season") == saison and ix.get("fdj_united_series"):
            ancien = ix["fdj_united_series"]
            break
    if not neuf:
        return ancien
    if not neuf.get("races") and ancien and ancien.get("races"):
        return dict(neuf, races=ancien["races"], updated=ancien.get("updated"))
    return neuf


def lire_parcours(upcoming: List[Dict]) -> Dict[str, Dict]:
    return {u["parcours"]: _load(os.path.join(DATA_DIR, u["parcours"]), {}) for u in upcoming if u.get("parcours")}


def ajouter_parcours(upcoming: List[Dict], maintenant: Optional[dt.datetime] = None) -> None:
    """data/parcours/<site>-<année>.json des courses ASO à venir (relu au plus une fois par 20 h) ; l'entrée `upcoming` reçoit
    `parcours` (chemin du fichier). Lecture impossible ou autre édition servie : le fichier déjà publié reste."""
    maintenant = maintenant or dt.datetime.now(dt.timezone.utc)
    for u in upcoming:
        debut = u.get("start_date") or ""
        site = aso.site_de(u.get("name") or "")
        if not site or not _date(debut):
            continue
        rel = f"parcours/{site}-{debut[:4]}.json"
        chemin = os.path.join(DATA_DIR, rel)
        ancien = _load(chemin, None)
        lu = (ancien or {}).get("lu_le", "")
        if not lu or lu < (maintenant - dt.timedelta(hours=20)).strftime("%Y-%m-%dT%H:%M:%SZ"):
            neuf = aso.parcours(u["name"], debut, u.get("end_date") or debut)
            if neuf:
                ancien = dict(neuf, course=u["name"], lu_le=maintenant.strftime("%Y-%m-%dT%H:%M:%SZ"))
                os.makedirs(os.path.dirname(chemin), exist_ok=True)
                _dump(chemin, ancien)
        if ancien:
            u["parcours"] = rel


def a_venir_publiees() -> List[Dict]:
    """Courses à venir déjà publiées (tous les index), pour les garder quand une source du calendrier manque."""
    vues: Dict[Tuple, Dict] = {}
    for nom in sorted(os.listdir(DATA_DIR)):
        if re.fullmatch(r"index(-\d{4})?\.json", nom):
            for u in (_load(os.path.join(DATA_DIR, nom), {}) or {}).get("upcoming") or []:
                vues.setdefault((u.get("name"), u.get("start_date")), u)
    return list(vues.values())


def run(season: Optional[int], today: Optional[dt.date] = None, only: str = "", max_races: int = 0,
        budget_min: float = 0) -> Dict:
    """Collecte la saison affichée et, pendant l'intersaison (nouvelle saison UCI commencée mais sans course
    WT / Pro / FDJ courue), aussi la nouvelle saison, proposée dans le calendrier sans être affichée par défaut.
    budget_min > 0 : au-delà de ce temps, plus aucune nouvelle course n'est collectée ; le passage suivant reprend."""
    today = today or dt.date.today()
    t0 = time.monotonic()

    def over_budget() -> bool:
        return bool(budget_min) and (time.monotonic() - t0) / 60 > budget_min
    os.makedirs(RACES_DIR, exist_ok=True)
    corriger_dossier(RACES_DIR, today)
    state = _load(os.path.join(DATA_DIR, "state.json"), {})
    notified = set(state.get("notified") or [])
    top10_cache = state.get("top10_checked") or {}   # competition_id -> bool (courses terminées seulement)

    fdj_lu = lnc.get_fdj_united_series()
    fdj_races = []

    # Saisons à collecter : [saison affichée] (+ la nouvelle pendant l'intersaison)
    plan: List[Tuple[int, List[Dict]]] = []
    if season:
        sid = uci.get_season_id(season)
        if sid is None:
            raise SystemExit(f"[ERREUR] Saison UCI {season} introuvable")
        plan.append((season, uci.list_competitions(sid)))
    else:
        s0 = uci.season_for(today) or today.year
        sid = uci.get_season_id(s0)
        if sid is None:
            raise SystemExit(f"[ERREUR] Saison UCI {s0} introuvable")
        comps0 = uci.list_competitions(sid)
        fdj_races = (fdj_conserve(fdj_lu, s0) or {}).get("races") or []
        majeures = [p for p in selection.select(comps0, fdj_races) if p[1] in ("WT", "Pro", "FDJ")]
        if majeures:
            plan.append((s0, comps0))
        else:
            print(f"[SAISON] aucune course WT/Pro/FDJ courue en {s0} : saison {s0 - 1} affichée, {s0} collectée aussi")
            sid_prec = uci.get_season_id(s0 - 1)
            plan.append((s0 - 1, uci.list_competitions(sid_prec) if sid_prec else []))
            plan.append((s0, comps0))
    season = plan[0][0]
    fdj = fdj_conserve(fdj_lu, season)
    fdj_races = (fdj or {}).get("races") or []
    for y, comps in plan:
        print(f"[UCI] {len(comps)} courses hommes élite courues ou en cours en {y}")

    cn_items = cyclingnews.fetch_items()
    races_by_season: Dict[int, Dict[str, Dict]] = {y: {} for y, _ in plan}
    attente = dict(state.get("attente") or {})       # étapes à notifier (publication.py)
    stopped = False
    count = 0

    for y, comps in plan:
        races = races_by_season[y]
        picked = selection.select(comps, fdj_races)
        # Une manche FDJ United Series est rangée en « FDJ » même si sa classe (1.Pro) la retenait déjà,
        # et l'index relie chaque manche à sa fiche.
        for i, (comp, category, reason) in enumerate(picked):
            manche = selection.match_fdj(comp, fdj_races)
            if manche is not None:
                picked[i] = (comp, "FDJ", "fdj")
                manche["race_id"] = f"uci-{comp['competition_id']}"
        picked_ids = {c["competition_id"] for c, _, _ in picked}
        if only:
            picked = [p for p in picked if only.lower() in p[0]["name"].lower()]
        print(f"[SELECTION] {y} : {len(picked)} courses retenues d'office")

        def nouveautes(race: Dict) -> None:
            publication.noter_etapes(race, notified, attente, today)   # notifiée seulement après envoi réussi

        def handle_championnat(comp: Dict, category: str, reason: str) -> None:
            anciennes = _fiches_championnat(RACES_DIR, comp["competition_id"])
            if anciennes and all(champ_a_jour(f) and not _needs_refresh(comp, f, today) for f in anciennes.values()):
                for rid, f in anciennes.items():
                    if (f.get("category"), f.get("selection_reason"), f.get("season")) != (category, reason, y):
                        f["category"], f["selection_reason"], f["season"] = category, reason, y
                        _dump(race_path(rid), f)
                    races[rid] = f
                return
            print(f"[COURSE] {comp['name']} ({comp.get('uci_class')}, {comp.get('start_date')})")
            res = collecter_championnat(comp, category, reason, anciennes, today, cn_items)
            nouvelles, retirer = res if res is not None else ({}, [])
            for rid in retirer:
                os.remove(race_path(rid))
                print(f"[CHAMPIONNATS] {rid} retirée (aucune épreuve hommes élite à cet identifiant)")
            for rid, f in anciennes.items():
                if rid not in retirer and rid not in nouvelles:
                    races[rid] = f
            for rid, race in nouvelles.items():
                race["season"] = y
                races[rid] = race
                _dump(race_path(rid), race)
                nouveautes(race)

        def handle(comp: Dict, category: str, reason: str, fetched: Optional[Dict] = None) -> None:
            if uci.est_championnat(comp):
                return handle_championnat(comp, category, reason)
            rid = f"uci-{comp['competition_id']}"
            previous = _load(race_path(rid), None)
            if fetched is None and not _needs_refresh(comp, previous, today):
                if previous.get("category") != category or previous.get("selection_reason") != reason \
                        or previous.get("season") != y:
                    previous["category"], previous["selection_reason"], previous["season"] = category, reason, y
                    _dump(race_path(rid), previous)
                races[rid] = previous
                return
            print(f"[COURSE] {comp['name']} ({comp.get('uci_class')}, {comp.get('start_date')})")
            race = collect_race(comp, category, reason, previous, today, cn_items, fetched)
            if not race:
                return
            race["season"] = y
            races[rid] = race
            _dump(race_path(rid), race)
            nouveautes(race)

        # les plus récentes d'abord : ce sont elles qui comptent si le budget de temps est atteint
        picked.sort(key=lambda p: p[0].get("start_date") or "", reverse=True)
        for comp, category, reason in picked:
            if over_budget():
                stopped = True
                break
            handle(comp, category, reason)
            count += 1
            if max_races and count >= max_races:
                break

        # .1 / .2 hors de France : retenues si un Français termine dans les 10 premiers.
        if not only and not stopped and not (max_races and count >= max_races):
            for comp in sorted(comps, key=lambda c: c.get("start_date") or "", reverse=True):
                if over_budget():
                    stopped = True
                    break
                if comp["competition_id"] in picked_ids or comp.get("uci_class") not in TOP10_CLASSES:
                    continue
                cid = str(comp["competition_id"])
                rid = f"uci-{cid}"
                if top10_cache.get(cid) is False:
                    continue
                previous = _load(race_path(rid), None)
                if previous and not _needs_refresh(comp, previous, today):
                    races[rid] = previous
                    continue
                data = uci.get_race(comp)
                if not data or not data.get("stages"):
                    continue
                probe = {"stages": data["stages"], "final": data.get("final"), "riders": data.get("riders") or {},
                         "race_type": data.get("race_type")}
                ok = selection.french_top10(probe)
                end = _date(comp.get("end_date"))
                if end and (today - end).days > REFRESH_DAYS and data.get("complete", True):
                    top10_cache[cid] = ok
                if ok:
                    cat = "." + comp["uci_class"].split(".")[1][0]
                    handle(comp, cat, "francais_top10", fetched=data)

    # Calendrier prévisionnel : Wikipédia (EN + FR), complété par les manches FDJ de la LNC ; réparti par saison UCI.
    publiees = a_venir_publiees()
    try:
        upcoming = wikipedia_cal.list_upcoming(today, publiees)
    except Exception as e:  # une source secondaire ne doit jamais faire échouer le passage
        print(f"[WARN] calendrier Wikipédia indisponible : {e}")
        upcoming = sorted((u for u in publiees if (u.get("start_date") or "") > today.isoformat()), key=lambda u: (u["start_date"], u["name"]))
    try:                                     # parcours ASO des éditions à venir : jamais bloquant
        ajouter_parcours(upcoming)
    except Exception as e:
        print(f"[WARN] parcours ASO non mis à jour : {e!r}")
    upcoming_by_season: Dict[int, List[Dict]] = {}
    for u in upcoming:
        upcoming_by_season.setdefault(_saison_de(u.get("start_date")) or season, []).append(u)
    print(f"[CALENDRIER] à venir par saison : " + ", ".join(f"{y} : {len(v)}" for y, v in sorted(upcoming_by_season.items())))

    # Fichiers de courses non revus ce passage : gardés dans l'index de leur saison
    if not only:
        for fname in os.listdir(RACES_DIR):
            rid = fname[:-5]
            if not fname.endswith(".json"):
                continue
            for y, races in races_by_season.items():
                if rid not in races:
                    prev = _load(os.path.join(RACES_DIR, fname), None)
                    if prev and prev.get("season") == y:
                        races[rid] = prev
    indexes = {y: build_index(list(r.values()), y, upcoming_by_season.get(y, []), fdj if y == season else None)
               for y, r in races_by_season.items()}
    # Saison suivante sans aucune course collectée mais avec un calendrier publié : proposée quand même
    for y, ups in upcoming_by_season.items():
        if y > season and y not in indexes:
            indexes[y] = build_index([], y, ups, None)
    index = indexes[season]
    if not only:
        write_season_indexes(season, indexes, today)
    # Rien de neuf (hors horodatage) : fichiers inchangés, donc pas de commit inutile à chaque passage horaire.
    old_index = _load(os.path.join(DATA_DIR, "index.json"), {})
    unchanged = {k: v for k, v in old_index.items() if k != "generated_at"} == \
                {k: v for k, v in index.items() if k != "generated_at"}
    new_state = dict(state, notified=sorted(notified), top10_checked=top10_cache)
    if attente or "attente" in state:
        new_state["attente"] = attente
    if unchanged and {k: v for k, v in new_state.items() if k != "last_run"} == \
            {k: v for k, v in state.items() if k != "last_run"}:
        print("[INFO] aucune donnée nouvelle : index et état inchangés")
    else:
        _dump(os.path.join(DATA_DIR, "index.json"), index)
        new_state["last_run"] = index["generated_at"]
        _dump(os.path.join(DATA_DIR, "state.json"), new_state)
    if stopped:
        print(f"[BUDGET] budget de {budget_min:.0f} min atteint : collecte interrompue, reprise au prochain passage")
    print(f"[FIN] saison {season} : {len(races_by_season[season])} courses ; saisons dans le calendrier : "
          f"{sorted(indexes, reverse=True)} ; {len(attente)} étape(s) en attente de notification")
    return index


# --------------------------------------------------------------------------- mode archives (saisons passées)

def _sans_none(d: Dict) -> Dict:
    return {k: v for k, v in d.items() if v is not None}


def _compacter_classements(res: Optional[Dict], tronquer: bool) -> Optional[Dict]:
    """Classements d'une étape ou du final : lignes sans clé à None ; annexes (hors « stage » et « gc ») tronquées
    au top ANNEX_TOP si `tronquer`."""
    if not isinstance(res, dict):
        return res
    out = {}
    for nom, lignes in res.items():
        if isinstance(lignes, list):
            if tronquer and nom not in ("stage", "gc"):
                lignes = lignes[:ANNEX_TOP]
            lignes = [_sans_none(r) if isinstance(r, dict) else r for r in lignes]
        out[nom] = lignes
    return out


def compact_race(race: Dict) -> Dict:
    """Version compacte d'une fiche course pour les archives (copie profonde, `race` n'est pas modifié) : clés à None
    supprimées (absent = null), classements annexes tronqués à ANNEX_TOP lignes sauf à la dernière étape, `final`
    complet, clés internes `_aso_done` supprimées. Le schéma reste celui de data/races/<id>.json."""
    out = copy.deepcopy(race)
    stages = out.get("stages") or []
    for i, st in enumerate(stages):
        st.pop("_aso_done", None)
        if "results" in st:
            st["results"] = _compacter_classements(st["results"], tronquer=(i != len(stages) - 1))
    if out.get("final"):
        out["final"] = _compacter_classements(out["final"], tronquer=False)
    out["riders"] = {rid: (_sans_none(r) if isinstance(r, dict) else r) for rid, r in (out.get("riders") or {}).items()}
    return out


# Version du lecteur de temps (uci.parse_duree, statuts dans ResultValue) ; marque `_temps_v` des archives écrites.
# 2 : formats « h ' '' » et « H M S » ; 3 : « H.MM.SS » (. , ;), guillemets parasites, « 4h35'42 », « 6'01''620 », statuts
# (DNF, DNS, OTL, DSQ, LAP…) lus dans ResultValue quand Irm est vide.
TEMPS_VERSION = 3


def _classement_sans_temps(lignes: Any) -> bool:
    """Vrai si un classement compacté contient une ligne classée (rang entier, sans statut) sans `time_s`."""
    for r in lignes if isinstance(lignes, list) else []:
        if (isinstance(r, dict) and isinstance(r.get("rank"), int) and not isinstance(r.get("rank"), bool)
                and not r.get("status") and r.get("time_s") is None):
            return True
    return False


def archive_a_recollecter(race: Dict) -> bool:
    """Fiche d'archive compactée (clé absente = null) à recollecter parce que des temps manquent : un classement
    `stage` ou `gc` d'une étape route / contre-la-montre individuel (pas par équipes), ou du classement final, a une
    ligne classée sans `time_s`. Les fiches déjà recollectées avec le format de temps courant (`_temps_v` >=
    TEMPS_VERSION) ne le sont pas à nouveau : un format qui reste illisible ne provoque pas de recollecte sans fin."""
    if not isinstance(race, dict) or (race.get("_temps_v") or 0) >= TEMPS_VERSION:
        return False
    classements = [(st.get("results") or {}) for st in race.get("stages") or []
                   if isinstance(st, dict) and st.get("type", "road") in ("road", "itt")]
    classements.append(race.get("final") or {})
    return any(_classement_sans_temps(res.get(cle)) for res in classements if isinstance(res, dict)
               for cle in ("stage", "gc"))


def _taille_dossier(dossier: str) -> int:
    total = 0
    for racine, _, fichiers in os.walk(dossier):
        for f in fichiers:
            try:
                total += os.path.getsize(os.path.join(racine, f))
            except OSError:
                pass
    return total


def _fin_de_saison(annee: int) -> dt.datetime:
    """Instant de référence d'une saison close : fin officielle UCI de la saison, à défaut le 31/12."""
    fin = (uci.season_bounds().get(annee) or (None, None))[1]
    d = _date(fin) or dt.date(annee, 12, 31)
    return dt.datetime(d.year, d.month, d.day, 23, 59, tzinfo=dt.timezone.utc)


def charger_courses_archive(dossier: str) -> List[Dict]:
    """Fiches de course (compactées) déjà écrites pour une saison d'archive."""
    rdir = os.path.join(dossier, "races")
    if not os.path.isdir(rdir):
        return []
    sortie = []
    for f in sorted(os.listdir(rdir)):
        r = _load(os.path.join(rdir, f), None) if f.endswith(".json") else None
        if r:
            sortie.append(r)
    return sortie


def lire_classement_fin_saison(annee: int) -> Optional[Dict[str, Any]]:
    """Classement UCI de fin de saison (World Ranking, à défaut « WorldTour Ranking », groupe 3) ou None. Jamais d'exception.
    Réutilise data/ranking-<année>.json (classement de fin de saison enregistré par `classements_fin_calendrier`, lecture seule)
    quand il existe, porte des `team_code` et désigne bien cette saison : aucune requête."""
    deja = _load(os.path.join(DATA_DIR, f"ranking-{annee}.json"), None)
    if isinstance(deja, dict) and deja.get("season") == annee and \
            any(isinstance(r, dict) and "team_code" in r for r in deja.get("rows") or []):
        return deja
    for groupe in (uci_ranking.GROUPE_WORLD_RANKING, 3):
        try:
            ranking = uci_ranking.get_ranking(season_year=annee, group_id=groupe)
        except Exception as e:  # source secondaire : jamais bloquante
            print(f"[WARN] classement UCI {annee} (groupe {groupe}) indisponible : {e}")
            ranking = None
        if ranking and ranking.get("rows"):
            return ranking
    return None


def finish_archive_season(annee: int, dossier: str, courses: Optional[List[Dict]] = None) -> Dict[str, Any]:
    """Fin de saison : classement UCI de fin de saison (`lire_classement_fin_saison`) dans
    `ranking.json`, puis fiches coureurs `riders.json` calculées à la date de fin de saison. Aucun classement
    disponible : pas de ranking.json (rien d'inventé), fiches sans rang UCI."""
    courses = charger_courses_archive(dossier) if courses is None else courses
    ranking = lire_classement_fin_saison(annee)
    if ranking:
        _dump_if_changed(os.path.join(dossier, "ranking.json"), ranking, ignore=())
        print(f"[ARCHIVES] {annee} : classement « {ranking.get('name')} » ({len(ranking['rows'])} lignes)")
    else:
        print(f"[ARCHIVES] {annee} : aucun classement UCI de fin de saison disponible")
    fiches = riders.build_riders(courses, ranking, now=_fin_de_saison(annee), season=annee)
    _dump_if_changed(os.path.join(dossier, "riders.json"), fiches, ignore=())
    return {"ranking": ranking, "riders": fiches}


def classement_a_relire(dossier: str, state: Dict[str, Any]) -> bool:
    """Saison complète dont le ranking.json (présent) n'a aucune ligne avec la clé `team_code` (écrit avant la conservation
    du TeamCode) et qui n'a pas déjà été relue (`team_code_relu` dans state.json)."""
    if state.get("team_code_relu"):
        return False
    rk = _load(os.path.join(dossier, "ranking.json"), None)
    rows = rk.get("rows") if isinstance(rk, dict) else None
    return bool(rows) and not any(isinstance(r, dict) and "team_code" in r for r in rows)


def relire_classement(annee: int, dossier: str, spath: str, state: Dict[str, Any]) -> bool:
    """Relit le classement de fin de saison pour récupérer les codes d'équipe et réécrit ranking.json SEUL (riders.json n'est pas
    recalculé). Le nouveau classement n'est retenu que s'il porte le même nom que l'ancien (même groupe UCI). Une fois par saison :
    `team_code_relu` est posé dans state.json sauf si la lecture a échoué (retentée au passage suivant). Renvoie True si ranking.json a été réécrit."""
    ancien = _load(os.path.join(dossier, "ranking.json"), {}) or {}
    nouveau = lire_classement_fin_saison(annee)
    if not nouveau:
        print(f"[WARN] [ARCHIVES] {annee} : classement indisponible, codes d'équipe retentés au prochain passage")
        return False
    ecrit = False
    if nouveau.get("name") == ancien.get("name"):
        if nouveau.get("date") != ancien.get("date"):
            print(f"[WARN] [ARCHIVES] {annee} : date du classement relu différente ({ancien.get('date')} -> {nouveau.get('date')})")
        ecrit = _dump_if_changed(os.path.join(dossier, "ranking.json"), nouveau, ignore=())
        print(f"[ARCHIVES] {annee} : classement relu (codes d'équipe)")
    else:
        print(f"[WARN] [ARCHIVES] {annee} : classement relu « {nouveau.get('name')} » != « {ancien.get('name')} » : ranking.json conservé")
    _dump_if_changed(spath, dict(state, team_code_relu=True), ignore=())
    return ecrit


# --------------------------------------------------------------------------- historique du classement UCI (instantanés, E1c)

CLASSEMENTS_ETAT = "etat.json"
CLASSEMENTS_JOURS_CLOS = 7           # saison close depuis plus de N jours (courses de source complète) : instantanés définitifs
CLASSEMENTS_JOURS_CLOS_CALENDRIER = 30   # idem quand la liste des courses vient du Calendrier (collecte parfois en retard)


def dossier_classements(annee: int) -> str:
    return os.path.join(ARCHIVES_DIR, "entites", "classements", str(annee))


def courses_wt_saison(annee: int) -> Tuple[List[Dict], str]:
    """Courses de la saison (clés `name`, `uci_class`, `start_date`, `end_date`) pour choisir les instantanés, et leur source :
    index d'archive COMPLET, sinon index du Calendrier (`data/index-<année>.json`), sinon liste DataRide (requêtes)."""
    idx = _load(os.path.join(ARCHIVES_DIR, str(annee), "index.json"), None)
    if isinstance(idx, dict) and idx.get("complete") and idx.get("races"):
        return list(idx["races"]), "archive"
    idx = _load(os.path.join(DATA_DIR, f"index-{annee}.json"), None)
    if isinstance(idx, dict) and idx.get("races"):
        return list(idx["races"]), "calendrier"
    sid = uci.get_season_id(annee)
    return (uci.list_competitions(sid) if sid is not None else []), "dataride"


def _ecrire_index_classements(dossier: str, choix: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """index.json = [{date, raisons, fichier}] des instantanés PRÉSENTS sur disque (raisons à jour pour ceux du choix courant)."""
    index = {e["date"]: e for e in (_load(os.path.join(dossier, "index.json"), []) or []) if isinstance(e, dict) and e.get("date")}
    for c in choix:
        index[c["date"]] = {"date": c["date"], "raisons": c["raisons"], "fichier": f"{c['date']}.json"}
    liste = [index[d] for d in sorted(index) if os.path.exists(os.path.join(dossier, f"{d}.json"))]
    _dump_if_changed(os.path.join(dossier, "index.json"), liste, ignore=())
    return liste


def collecter_classements(annees: List[int], today: dt.date, over_budget: Any = lambda: False) -> Dict[str, Any]:
    """Historique du classement UCI : un instantané par fin de mois et par course WorldTour (`uci_ranking.choisir_instantanes`),
    dans `ARCHIVES_DIR/entites/classements/<année>/<AAAA-MM-JJ>.json` + `index.json`, de la saison la plus récente à la plus ancienne,
    instantanés récents d'abord. Un instantané écrit est IMMUABLE (jamais relu ni réécrit). Saison close dont tout est écrit :
    `etat.json` {complet: true} -> plus aucune requête. Aucune exception ne sort (WARN) ; budget respecté entre deux instantanés.
    Journal `[CLASSEMENT] <année> : N instantanés écrits, M restants`. Retourne {"ecrits", "restants", "interrompu"}."""
    total_ecrits = total_restants = 0
    interrompu = False
    for annee in sorted(set(annees), reverse=True):
        dossier = dossier_classements(annee)
        etat = _load(os.path.join(dossier, CLASSEMENTS_ETAT), {}) or {}
        if etat.get("complet"):
            continue
        if over_budget():
            interrompu = True
            break
        try:
            ctx = uci_ranking.contexte_classement(annee)
            moments = uci_ranking.list_moments(ctx["season_id"], ctx["ranking_id"]) if ctx else []
            moments = [m for m in moments if m["date"] <= today.isoformat()]      # jamais de moment « futur »
            if not moments:
                print(f"[WARN] [CLASSEMENT] {annee} : classement ou moments indisponibles, retenté au prochain passage")
                continue
            courses, source = courses_wt_saison(annee)
            fin = (uci.season_bounds().get(annee) or (None, None))[1]
            fin_d = _date(fin)
            close = (fin_d < today) if fin_d else annee < today.year
            choix = uci_ranking.choisir_instantanes(moments, courses, None if close else today)
            ecrits = echecs = 0
            for c in sorted(choix, key=lambda x: x["date"], reverse=True):
                chemin = os.path.join(dossier, f"{c['date']}.json")
                if os.path.exists(chemin):
                    continue                      # immuable : jamais relu
                if over_budget():
                    interrompu = True
                    break
                rk = uci_ranking.get_ranking_moment(annee, c["moment_id"], ctx["group_id"])
                if not rk or not rk.get("rows"):
                    echecs += 1
                    continue
                _dump(chemin, {"date": c["date"], "nom": rk["name"], "moment_id": c["moment_id"], "raisons": c["raisons"],
                               "lignes": uci_ranking.lignes_instantane(rk["rows"])})
                ecrits += 1
            restants = sum(1 for c in choix if not os.path.exists(os.path.join(dossier, f"{c['date']}.json")))
            _ecrire_index_classements(dossier, choix)
            jours = CLASSEMENTS_JOURS_CLOS_CALENDRIER if source == "calendrier" else CLASSEMENTS_JOURS_CLOS
            definitif = bool(fin_d) and (today - fin_d).days > jours and restants == 0 and not interrompu
            if definitif:
                _dump_if_changed(os.path.join(dossier, CLASSEMENTS_ETAT),
                                 {"complet": True, "groupe": ctx["group_id"], "source": source}, ignore=())
            print(f"[CLASSEMENT] {annee} : {ecrits} instantanés écrits, {restants} restants"
                  + (f" ({echecs} échec(s) de lecture)" if echecs else ""))
            total_ecrits += ecrits
            total_restants += restants
        except Exception as e:  # noqa: BLE001 - source secondaire : jamais bloquante
            print(f"[WARN] [CLASSEMENT] {annee} : échec ({type(e).__name__} : {e})")
        if interrompu:
            break
    return {"ecrits": total_ecrits, "restants": total_restants, "interrompu": interrompu}


def saisons_calendrier() -> List[int]:
    """Saisons du Calendrier (data/seasons.json : current + available), vide si le fichier est absent."""
    sj = _load(os.path.join(DATA_DIR, "seasons.json"), {}) or {}
    return sorted({int(a) for a in list(sj.get("available") or []) + [sj.get("current")] if isinstance(a, (int, str)) and str(a).isdigit()})


# --------------------------------------------------------------------------- éditions et carrières (archives)

def annee_course(race: Optional[Dict[str, Any]], defaut: int) -> int:
    """SAISON SPORTIVE d'une course dans l'encyclopédie (décision du 18/11/2026) = année civile de sa `start_date` (à défaut `end_date`),
    et non la saison UCI (mi-octobre -> mi-octobre : DataRide range des courses de fin d'année dans la saison suivante, ex. Giro di
    Lombardia du 16/10/2010 dans l'archive 2011). Sans date lisible, ou si l'année s'écarte de plus d'un an de `defaut` (saison UCI de
    rangement : donnée douteuse), `defaut`. Le stockage (dossiers d'archive par saison UCI, Calendrier) ne change pas."""
    for k in ("start_date", "end_date"):
        m = re.match(r"(\d{4})-\d{2}-\d{2}", str((race or {}).get(k) or ""))
        if m:
            a = int(m.group(1))
            return a if abs(a - defaut) <= 1 else defaut
    return defaut


def cle_edition(nom: Optional[str], pays: Optional[str]) -> Optional[str]:
    """Clé d'une « édition » d'une course : nom normalisé + « |PAYS ». Rapprochement EXACT sur cette clé, jamais flou.
    Nom en minuscules, sans accents, ponctuation (tirets, apostrophes…) remplacée par une espace, sans année
    (1900-2099) ni numéro d'édition isolé (« 107e », « 3rd »), espaces normalisées. Nom ou pays vide : None (pas de
    clé, donc aucun rapprochement). DOIT RESTER ALIGNÉE avec `cleEdition` de index.html."""
    pays = (pays or "").strip().upper()
    t = unicodedata.normalize("NFKD", nom or "")
    t = "".join(ch for ch in t if not unicodedata.combining(ch)).lower()
    t = re.sub(r"[\W_]+", " ", t)
    mots = [m for m in t.split() if not (re.fullmatch(r"(19|20)\d\d", m) or re.fullmatch(r"\d+(e|er|ere|eme|th|st|nd|rd)", m))]
    if not mots or not pays:
        return None
    return " ".join(mots) + "|" + pays


def charger_alias(chemin: str) -> Dict[str, str]:
    """Fichier d'alias manuel {source: canonique}. Seules les paires texte -> texte, source != canonique, sont gardées ;
    pas de chaînage (une cible qui est elle-même une source est ignorée avec un avertissement)."""
    brut = _load(chemin, {})
    alias = {k: v for k, v in (brut.items() if isinstance(brut, dict) else [])
             if isinstance(k, str) and isinstance(v, str) and k and v and k != v}
    for k, v in list(alias.items()):
        if v in alias:
            print(f"[WARN] alias {os.path.basename(chemin)} : « {k} » -> « {v} » ignoré (la cible est elle-même un alias, pas de chaînage)")
            del alias[k]
    return alias


FUSIONS_CLE = "_fusion_meme_saison"


def charger_fusions(chemin: str) -> List[str]:
    """Clé `_fusion_meme_saison` de alias_coureurs.json : liste des rider_id SOURCES dont l'alias peut fusionner deux identifiants
    présents la même saison (doublons avérés, validés à la main). `charger_alias` ignore cette clé (valeur non textuelle), donc le
    fichier reste lisible par l'ancien code. Par défaut (id absent de la liste) la règle de contradiction s'applique : rien n'est fusionné."""
    brut = _load(chemin, {})
    lst = brut.get(FUSIONS_CLE) if isinstance(brut, dict) else None
    if lst is not None and not (isinstance(lst, list) and all(isinstance(x, str) for x in lst)):
        print(f"[WARN] alias {os.path.basename(chemin)} : « {FUSIONS_CLE} » doit être une liste de rider_id (ignorée)")
        return []
    return sorted(set(lst or []))


def fusions_valides(alias: Dict[str, str], fusions: Optional[Any]) -> Dict[str, str]:
    """{source: canonique} des fusions « même saison » autorisées : l'identifiant doit aussi figurer dans `alias`."""
    out: Dict[str, str] = {}
    for s in fusions or ():
        if s in alias:
            out[s] = alias[s]
        else:
            print(f"[WARN] alias : « {s} » figure dans {FUSIONS_CLE} sans alias correspondant (ignoré)")
    return out


def _fusionner_fiches(fc: Dict[str, Any], fs: Dict[str, Any]) -> Dict[str, Any]:
    """Fiche `riders.json` d'une même saison : canonique `fc` + source `fs` (même personne). Stats sommées, résultats réunis,
    équipe = celle aux plus nombreux jours, meilleur rang UCI conservé ; le reste vient de `fc` (complété par `fs` si absent)."""
    out = dict(fc)
    for k, v in fs.items():
        if out.get(k) is None and v is not None and k not in ("stats", "results"):
            out[k] = v
    st = dict(fc.get("stats") or {})
    for k, v in (fs.get("stats") or {}).items():
        st[k] = (st.get(k) or 0) + (v or 0)
    out["stats"] = st
    out["results"] = sorted(list(fc.get("results") or []) + list(fs.get("results") or []),
                            key=lambda x: (x.get("date") or "", x.get("race_id") or ""), reverse=True)
    if (fs.get("stats") or {}).get("race_days", 0) > (fc.get("stats") or {}).get("race_days", 0) and fs.get("team"):
        out["team"] = fs["team"]
    out["is_french"] = bool(fc.get("is_french") or fs.get("is_french"))
    rangs = [(f["uci_rank"], f.get("uci_points")) for f in (fc, fs) if f.get("uci_rank") is not None]
    if rangs:
        out["uci_rank"], out["uci_points"] = min(rangs, key=lambda t: t[0])
    return out


def _ref_reduit(ref: Optional[Dict]) -> Optional[Dict]:
    if not ref:
        return None
    return {k: ref.get(k) for k in ("id", "name", "nationality", "flag", "is_french", "equipe") if ref.get(k) is not None}


def construire_editions(archives_dir: str, alias: Dict[str, str], now: Optional[str] = None) -> Dict:
    """editions.json : pour chaque clé d'édition (après alias), les éditions archivées, saison décroissante. `season` = saison sportive
    (année civile de la date de l'édition, `annee_course`), pas le dossier d'archive (saison UCI)."""
    courses: Dict[str, List[Dict]] = {}
    if os.path.isdir(archives_dir):
        for nom in os.listdir(archives_dir):
            ix = _load(os.path.join(archives_dir, nom, "index.json"), None) if nom.isdigit() else None
            if not ix:
                continue
            for r in ix.get("races") or []:
                if r.get("status") not in (None, "finished"):
                    continue          # course en cours : pas encore une édition
                cle = cle_edition(r.get("name"), r.get("country"))
                if not cle or not r.get("id"):
                    continue
                cle = alias.get(cle, cle)
                bf = r.get("best_french")
                courses.setdefault(cle, []).append({
                    "season": annee_course(r, int(nom)),       # saison sportive = année de la date (le dossier reste la saison UCI)
                    "race_id": r["id"], "name": r.get("name"), "uci_class": r.get("uci_class"),
                    "category": r.get("category"), "race_type": r.get("race_type"), "start_date": r.get("start_date"),
                    "winner": _ref_reduit(r.get("winner")),
                    "best_french": {"rider": _ref_reduit(bf.get("rider")), "rank": bf.get("rank"),
                                    "classification": bf.get("classification")} if bf and bf.get("rider") else None})
    for lst in courses.values():
        lst.sort(key=lambda e: (-e["season"], e.get("start_date") or "", e["race_id"]))
    return {"generated_at": now or dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "alias": alias, "courses": dict(sorted(courses.items()))}


def lettre_carriere(rider_id: str) -> str:
    c = (rider_id or "")[:1]
    return c if "a" <= c <= "z" else "_"


def _reports_saison(archives_dir: str, dossiers: List[int]) -> Tuple[Dict[int, Dict[str, Dict]], Dict[int, Dict[str, Dict]], Dict[int, Dict[str, Dict]]]:
    """Courses d'archive dont la saison sportive (année de la date, `annee_course`) diffère du dossier (saison UCI) : pour chacune, les
    fiches de coureurs recalculées par `riders._agreger` sur la seule fiche de course. Retourne (retraits {dossier: {rider_id: agrégat}},
    apports {saison cible: {rider_id: agrégat}}, noms {saison cible: {race_id: {"name"}}}). Seules ces courses (une cinquantaine au total)
    sont relues ; `riders.json` reste par saison UCI, on en retire / ajoute les statistiques et résultats de ces courses."""
    retraits: Dict[int, Dict[str, Dict]] = {}
    apports: Dict[int, Dict[str, Dict]] = {}
    noms: Dict[int, Dict[str, Dict]] = {}
    for an in dossiers:
        ix = _load(os.path.join(archives_dir, str(an), "index.json"), None) or {}
        for r in ix.get("races") or []:
            cible = annee_course(r, an)
            if cible == an or not r.get("id") or r.get("status") not in (None, "finished"):
                continue
            race = _load(os.path.join(archives_dir, str(an), "races", f"{r['id']}.json"), None)
            if not race:
                continue
            for rid, f in riders._agreger([race]).items():
                f["_race_id"] = r["id"]
                retraits.setdefault(an, {}).setdefault(rid, []).append(f)
                apports.setdefault(cible, {}).setdefault(rid, []).append(f)
            noms.setdefault(cible, {})[r["id"]] = {"name": race.get("name")}
    return retraits, apports, noms


def _appliquer_reports(fiches: Dict[str, Dict], retraits: Dict[str, List[Dict]], apports: Dict[str, List[Dict]]) -> None:
    """Applique à `fiches` (riders.json d'un dossier, modifié sur place ; saison sportive = année civile) les courses reportées :
    retire celles qui partent vers une autre saison (stats soustraites, résultats retirés, saison vide supprimée) puis ajoute celles qui
    arrivent (fiche créée au besoin ; l'équipe d'une fiche existante est conservée, le rang UCI reste celui de la saison UCI du dossier)."""
    for rid, lst in retraits.items():
        f = fiches.get(rid)
        if not f:
            continue
        f = fiches[rid] = dict(f)
        ids = {a["_race_id"] for a in lst}
        st = dict(f.get("stats") or {})
        for a in lst:
            for k, v in a["stats"].items():
                if k in st:
                    st[k] = max(0, (st[k] or 0) - v)
        f["stats"] = st
        f["results"] = [x for x in f.get("results") or [] if x.get("race_id") not in ids]
        if not any(st.values()) and not f["results"] and f.get("uci_rank") is None:
            del fiches[rid]
    for rid, lst in apports.items():
        f = fiches.get(rid)
        f = dict(f) if f else {"id": rid, "stats": {}, "results": []}
        st = dict(f.get("stats") or {})
        res = list(f.get("results") or [])
        for a in lst:
            for k, v in a["stats"].items():
                st[k] = (st.get(k) or 0) + v
            res += a["results"]
            for k in ("name", "nationality", "flag", "birth_date", "team"):
                if a.get(k) and not f.get(k):
                    f[k] = a[k]
            f["is_french"] = bool(f.get("is_french") or a.get("is_french"))
        f["stats"], f["results"] = st, res
        fiches[rid] = f


def construire_carrieres(archives_dir: str, alias: Dict[str, str], fusions: Optional[Any] = None) -> Dict[str, Dict]:
    """{lettre: {rider_id: carrière}} d'après les riders.json des saisons d'archive. Rapprochement par rider_id exact
    (slug du nom + date de naissance) après alias manuel. Un alias qui ferait apparaître deux fois le même coureur la
    même saison est ignoré pour cette saison (contradiction : la fiche garde son propre identifiant, rien n'est fusionné),
    sauf si la source figure dans `fusions` (`_fusion_meme_saison`) : les deux fiches de la saison sont alors réunies
    (`_fusionner_fiches`), sauf si elles ont un résultat commun (même course : double comptage possible, `[WARN]`, non fusionnées)."""
    fus = fusions_valides(alias, fusions)
    par_coureur: Dict[str, Dict] = {}
    dossiers = sorted(int(n) for n in os.listdir(archives_dir) if n.isdigit()) if os.path.isdir(archives_dir) else []
    retraits, apports, noms_apports = _reports_saison(archives_dir, dossiers)
    annees = sorted(set(dossiers) | set(apports))
    vus: Dict[Tuple[str, int], str] = {}
    for an in annees:
        D = _load(os.path.join(archives_dir, str(an), "riders.json"), None) if an in dossiers else None
        if (not D or not isinstance(D.get("riders"), dict)) and an not in apports:
            continue
        D = D if D and isinstance(D.get("riders"), dict) else {"riders": {}}
        noms_courses = dict(D.get("races") or {}, **noms_apports.get(an, {}))
        D["riders"] = dict(D["riders"])
        _appliquer_reports(D["riders"], retraits.get(an) or {}, apports.get(an) or {})
        for src, canon in fus.items():
            if src in D["riders"] and canon in D["riders"]:
                fc, fs = D["riders"][canon], D["riders"][src]
                communs = {x.get("race_id") for x in fc.get("results") or []} & {x.get("race_id") for x in fs.get("results") or []}
                if communs:
                    print(f"[WARN] carrières : fusion « {src} » -> « {canon} » ignorée en {an} (résultats communs : {sorted(communs)[:3]})")
                    continue
                D["riders"][canon] = _fusionner_fiches(fc, fs)
                del D["riders"][src]
        # coureurs de la saison dans l'ordre : identifiants canoniques d'abord (alias contradictoires écartés)
        for rid in sorted(D["riders"], key=lambda k: (k in alias, k)):
            f = D["riders"][rid]
            if rid in uci.corrections_coureurs():     # erreurs de source documentées (corrections_coureurs.json) ; rider_id inchangé
                f = dict(f)
                uci.corriger_ref(rid, f)
            cid = alias.get(rid, rid)
            if (cid, an) in vus:
                print(f"[WARN] carrières : alias « {rid} » -> « {cid} » ignoré en {an} (le coureur canonique y figure déjà)")
                cid = rid
                if (cid, an) in vus:
                    continue
            vus[(cid, an)] = rid
            c = par_coureur.setdefault(cid, {"seasons": {}})
            for k in ("name", "nationality", "flag", "birth_date"):    # saisons parcourues par année croissante : la plus récente l'emporte
                if f.get(k) is not None:
                    c[k] = f[k]
            saison: Dict[str, Any] = {}
            if f.get("team"):
                saison["team"] = f["team"]
            stats = {k: v for k, v in (f.get("stats") or {}).items() if v}
            if stats:
                saison["stats"] = stats
            if f.get("uci_rank") is not None:
                saison["uci_rank"] = f["uci_rank"]
            res = []
            for x in sorted(f.get("results") or [], key=lambda x: (x.get("date") or "", x.get("race_id") or ""), reverse=True):
                if x.get("rank") is None or x["rank"] > 3:
                    continue
                e = {"date": x.get("date"), "race_id": x.get("race_id"), "label": x.get("label"),
                     "classification": x.get("classification"), "rank": x["rank"]}
                if x.get("stage_number") is not None:
                    e["stage_number"] = x["stage_number"]
                nom_course = (noms_courses.get(x.get("race_id")) or {}).get("name")
                if nom_course:
                    e["race"] = nom_course
                res.append(e)
            if res:
                saison["results"] = res
            c["seasons"][str(an)] = saison
    lettres: Dict[str, Dict] = {}
    for cid in sorted(par_coureur):
        c = par_coureur[cid]
        c["seasons"] = dict(sorted(c["seasons"].items(), reverse=True))
        lettres.setdefault(lettre_carriere(cid), {})[cid] = c
    return lettres


def write_archives_editions_carrieres(archives_dir: Optional[str] = None, now: Optional[str] = None,
                                      alias_courses: Optional[Dict[str, str]] = None,
                                      alias_coureurs: Optional[Dict[str, str]] = None,
                                      fusions: Optional[Any] = None) -> None:
    """Écrit archives/editions.json, archives/carrieres/<lettre>.json et archives/carrieres/index.json (seulement s'ils
    changent). Les fichiers de lettre devenus sans coureur sont supprimés (données dérivées)."""
    archives_dir = archives_dir or ARCHIVES_DIR
    ac = charger_alias(ALIAS_COURSES) if alias_courses is None else alias_courses
    ar = charger_alias(ALIAS_COUREURS) if alias_coureurs is None else alias_coureurs
    ed = construire_editions(archives_dir, ac, now)
    _dump_if_changed(os.path.join(archives_dir, "editions.json"), ed)
    dossier = os.path.join(archives_dir, "carrieres")
    fu = charger_fusions(ALIAS_COUREURS) if fusions is None and alias_coureurs is None else fusions
    lettres = construire_carrieres(archives_dir, ar, fu)
    for lettre, contenu in lettres.items():
        _dump_if_changed(os.path.join(dossier, f"{lettre}.json"), contenu, ignore=())
    # index.json : alias manuels (copie d'alias_coureurs.json) et lettres présentes (la page ne demande que celles-là : pas de 404)
    _dump_if_changed(os.path.join(dossier, "index.json"), {"alias": ar, "lettres": sorted(lettres)}, ignore=())
    if lettres and os.path.isdir(dossier):
        for f in os.listdir(dossier):
            if f.endswith(".json") and f != "index.json" and f[:-5] not in lettres:
                os.remove(os.path.join(dossier, f))
    print(f"[ARCHIVES] éditions : {sum(len(v) for v in ed['courses'].values())} pour {len(ed['courses'])} course(s) ; "
          f"carrières : {sum(len(v) for v in lettres.values())} coureur(s) dans {len(lettres)} fichier(s)")


def write_archives_index(now: Optional[str] = None) -> Dict:
    """index.json de ARCHIVES_DIR : récapitulatif des saisons présentes dans les archives."""
    saisons = []
    if os.path.isdir(ARCHIVES_DIR):
        for nom in os.listdir(ARCHIVES_DIR):
            dossier = os.path.join(ARCHIVES_DIR, nom)
            if not (nom.isdigit() and os.path.isdir(dossier)):
                continue
            etat = _load(os.path.join(dossier, "state.json"), {})
            idx = _load(os.path.join(dossier, "index.json"), {})
            saisons.append({"season": int(nom), "complete": bool(etat.get("complete")),
                            "races": len(idx.get("races") or []), "size_bytes": _taille_dossier(dossier)})
    saisons.sort(key=lambda s: s["season"], reverse=True)
    data = {"generated_at": now or dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "seasons": saisons}
    _dump_if_changed(os.path.join(ARCHIVES_DIR, "index.json"), data)
    try:
        ecrire_jours_archives(ARCHIVES_DIR, DATA_DIR)
    except Exception as e:
        print(f"[WARN] [JOURS] archives : {type(e).__name__} : {e}")
    write_archives_editions_carrieres(ARCHIVES_DIR, now)
    write_entites(now)
    return data


def write_entites(now: Optional[str] = None) -> None:
    """Fichiers d'entités de l'encyclopédie (ARCHIVES_DIR/entites/, module encyclopedie) : toutes les saisons d'archive +
    celles du Calendrier (DATA_DIR). Donnée dérivée et secondaire : un échec est journalisé sans bloquer les archives."""
    try:
        import encyclopedie
        encyclopedie.construire(ARCHIVES_DIR, DATA_DIR, now=now)
    except Exception as e:  # noqa: BLE001
        import traceback
        traceback.print_exc()
        print(f"[WARN] encyclopédie : génération des entités impossible ({type(e).__name__} : {e})")


def migrer_saisons_anciennes(today: Optional[dt.date] = None) -> List[int]:
    """Rotation du calendrier vers les archives : les saisons désignées par `saisons_a_archiver` (S+1 terminée depuis
    plus de 14 jours d'après data/index-<S+1>.json ; seules les saisons < `current` de data/seasons.json) sont copiées
    de data/ vers ARCHIVES_DIR/<année>/ : courses compactées (une course déjà présente en archive n'est jamais
    écrasée), index (archive, complete), classement UCI de fin de saison + riders.json (`finish_archive_season`),
    state complete. Ne supprime RIEN dans data/ : le workflow du dépôt d'archives lit le data/ du dépôt principal en
    lecture seule ; c'est le dépôt principal qui retire ses fichiers (`retirer_saisons_archivees`) une fois l'archive
    publiée. Une saison déjà migrée (state complete, index, riders et toutes les fiches présents) est ignorée : pas de
    nouvelle requête de classement à chaque passage tant que le dépôt principal n'a pas fait le ménage. Pas de
    seasons.json ou index de S+1 absent / vide : ne fait rien. Aucune requête réseau pour décider (lecture de
    fichiers). Appelée par run_archive seulement. Renvoie les saisons migrées pendant cet appel."""
    today = today or dt.date.today()
    sj = _load(os.path.join(DATA_DIR, "seasons.json"), None)
    current = sj.get("current") if isinstance(sj, dict) else None
    if not isinstance(current, int) or not os.path.isdir(RACES_DIR):
        return []
    tous: Dict[int, List[Tuple[str, Dict]]] = {}
    for fname in sorted(os.listdir(RACES_DIR)):
        if not fname.endswith(".json"):
            continue
        r = _load(os.path.join(RACES_DIR, fname), None)
        if isinstance(r, dict) and isinstance(r.get("season"), int):
            tous.setdefault(r["season"], []).append((fname, r))
    dispo = {y for y in tous if y < current} | {y for y in (sj.get("available") or []) if isinstance(y, int) and y < current}
    indexes = {y + d: _load(os.path.join(DATA_DIR, f"index-{y + d}.json"), None) for y in dispo for d in (0, 1)}
    a_archiver = saisons_a_archiver(sorted(dispo), {y: ix for y, ix in indexes.items() if ix}, today)
    par_saison = {y: tous[y] for y in a_archiver if y in tous}
    migrees = []
    for annee in sorted(par_saison, reverse=True):
        dossier = os.path.join(ARCHIVES_DIR, str(annee))
        rdir = os.path.join(dossier, "races")
        if (_load(os.path.join(dossier, "state.json"), {}).get("complete") is True
                and all(os.path.exists(os.path.join(dossier, n)) for n in ("index.json", "riders.json"))
                and all(os.path.exists(os.path.join(rdir, f)) for f, _ in par_saison[annee])):
            continue   # déjà migrée : en attente du ménage côté dépôt principal
        try:
            os.makedirs(rdir, exist_ok=True)
            for fname, r in par_saison[annee]:
                dest = os.path.join(rdir, fname)
                if not os.path.exists(dest):
                    _dump(dest, compact_race(r))
            courses = charger_courses_archive(dossier)
            idx = build_index(courses, annee, [], None)
            idx["archive"], idx["complete"] = True, True
            _dump_if_changed(os.path.join(dossier, "index.json"), idx)
            finish_archive_season(annee, dossier, courses)
            _dump_if_changed(os.path.join(dossier, "state.json"), {"complete": True, "top10_checked": {}}, ignore=())
            manquants = [f for f, _ in par_saison[annee] if not os.path.exists(os.path.join(rdir, f))]
            manquants += [n for n in ("index.json", "riders.json", "state.json")
                          if not os.path.exists(os.path.join(dossier, n))]
        except Exception as e:   # la saison reste dans data/ et sera retentée
            print(f"[WARN] [ROTATION] saison {annee} non migrée : {e}")
            continue
        if manquants:
            print(f"[WARN] [ROTATION] saison {annee} non migrée, fichiers manquants : {manquants}")
            continue
        print(f"[ROTATION] saison {annee} -> archives ({len(par_saison[annee])} courses)")
        migrees.append(annee)
    return migrees


def a_reviser_saison(rdir: str, only: str = "") -> List[Dict]:
    """Fiches d'une saison archivée à réviser (lecture locale) : `_temps_v` < TEMPS_VERSION ET temps manquants
    (`archive_a_recollecter`). `only` : filtre sur le nom de la course. Les plus récentes d'abord."""
    fiches = []
    if os.path.isdir(rdir):
        for f in sorted(os.listdir(rdir)):
            r = _load(os.path.join(rdir, f), None) if f.endswith(".json") else None
            if (isinstance(r, dict) and r.get("id") and (r.get("_temps_v") or 0) < TEMPS_VERSION
                    and archive_a_recollecter(r) and (not only or only.lower() in str(r.get("name") or "").lower())):
                fiches.append(r)
    fiches.sort(key=lambda r: r.get("start_date") or "", reverse=True)
    return fiches


def reviser_vainqueurs_saison(rdir: str, dossier_index: str, annee: int, only: str = "") -> int:
    """Révision LOCALE (aucune requête) d'une saison d'archive : remet dans l'ordre les demi-étapes (`uci.cle_tri_etape`) puis recalcule winner / leader / best_french des courses par étapes
    terminées depuis le général final (`_vainqueur_etapes`, mêmes règles que `finalize_race`, sans toucher au statut ni aux
    `french_highlights`, donc sûre sur une fiche compactée : clés null absentes). Une fiche dont ces trois valeurs changent est
    réécrite (compactée) ; l'entrée de l'index de la saison suit. Idempotent : rien à changer = aucune écriture."""
    n = 0
    if not os.path.isdir(rdir):
        return 0
    for f in sorted(os.listdir(rdir)):
        r = _load(os.path.join(rdir, f), None) if f.endswith(".json") else None
        if not (isinstance(r, dict) and r.get("id") and r.get("race_type") == "stage_race" and r.get("stages")
                and r.get("status") == "finished"):
            continue
        if only and only.lower() not in str(r.get("name") or "").lower():
            continue
        modif = False
        ordonnees = sorted(r["stages"], key=uci.cle_tri_etape)
        if [id(x) for x in ordonnees] != [id(x) for x in r["stages"]]:
            r["stages"] = ordonnees
            modif = True
            print(f"[ARCHIVES] {annee} : ordre des demi-étapes rétabli : {r.get('name')}")
        if (r.get("final") or {}).get("gc"):
            leader, winner, best = _vainqueur_etapes(r, True)

            def sig(w: Any, l: Any, b: Any) -> Tuple:     # identifiants et rang seulement : les références archivées sont compactées
                return ((w or {}).get("id"), (l or {}).get("id"), ((b or {}).get("rider") or {}).get("id"), (b or {}).get("rank"))
            if sig(r.get("winner"), r.get("leader"), r.get("best_french")) != sig(winner, leader, best):
                r["winner"], r["leader"], r["best_french"] = winner, leader, best
                modif = True
                print(f"[ARCHIVES] {annee} : vainqueur recalculé depuis le général final : {r.get('name')}")
        if not modif:
            continue
        _dump(os.path.join(rdir, f), compact_race(r))
        n += 1
    if n:
        idx = build_index(charger_courses_archive(dossier_index), annee, [], None)
        idx["archive"], idx["complete"] = True, True
        _dump_if_changed(os.path.join(dossier_index, "index.json"), idx)
    return n


def comp_depuis_fiche(fiche: Dict) -> Optional[Dict]:
    """Description de compétition (celle de `uci.list_competitions`) reconstituée depuis une fiche d'archive."""
    m = re.fullmatch(r"uci-(\d+)(-clm)?", str(fiche.get("id") or ""))
    if not m:
        return None
    return {"competition_id": int(m.group(1)), "name": fiche.get("source_name") or fiche.get("name"), "country": fiche.get("country"),
            "flag": fiche.get("flag"), "uci_class": fiche.get("uci_class"),
            "start_date": fiche.get("start_date"), "end_date": fiche.get("end_date")}


def run_archive(years: List[int], today: Optional[dt.date] = None, budget_min: float = 40,
                max_races: int = 0, only: str = "", budget_classements_min: float = 8) -> None:
    """Collecte les saisons passées `years` (de la plus récente à la plus ancienne) dans ARCHIVES_DIR/<année>/ :
    courses compactées, index, et, la saison terminée, classement UCI de fin de saison + fiches coureurs.
    Sans ASO, récits ni Gemini. Une saison `complete` n'est plus recollectée qu'au titre de la révision des temps (fiches `_temps_v` < TEMPS_VERSION
    avec temps manquants) ; sans fiche à réviser, aucune requête réseau.
    Commence par la rotation du calendrier (`migrer_saisons_anciennes` : copie vers les archives, data/ n'est jamais
    modifié). Ne touche pas aux autres saisons, à data/state.json ni à seasons.json.
    budget_classements_min : part du budget réservée à l'historique du classement UCI (E1c) : la collecte des courses s'arrête à
    budget_min - budget_classements_min, `collecter_classements` utilise le reste (sans effet si budget_min = 0 ou <= la réserve)."""
    today = today or dt.date.today()
    t0 = time.monotonic()
    migrer_saisons_anciennes(today)
    netutil.HOST_DELAYS["dataride.uci.org"] = 2.0   # rythme « archives » : 1 requête / 2 s

    reserve = budget_classements_min if budget_min and 0 < budget_classements_min < budget_min else 0

    def over_budget_total() -> bool:
        return bool(budget_min) and (time.monotonic() - t0) / 60 > budget_min

    def over_budget() -> bool:       # collecte des courses : s'arrête avant la réserve des classements
        return bool(budget_min) and (time.monotonic() - t0) / 60 > budget_min - reserve

    stopped = False
    count = 0
    limite = False
    for annee in sorted(set(years), reverse=True):
        dossier = os.path.join(ARCHIVES_DIR, str(annee))
        rdir = os.path.join(dossier, "races")
        spath = os.path.join(dossier, "state.json")
        state = _load(spath, {})
        if state.get("complete"):
            # Saison complète : jamais recollectée en entier. Révision locale des fiches dont les temps manquent
            # (lecteur de temps amélioré depuis leur collecte) ; aucune requête s'il n'y a rien à réviser.
            if stopped or limite:
                continue
            if not only and classement_a_relire(dossier, state):
                if over_budget():
                    stopped = True
                    continue
                relire_classement(annee, dossier, spath, state)
            reviser_vainqueurs_saison(rdir, dossier, annee, only)    # local, sans requête, idempotent
            modifiees = corriger_dossier(rdir, today, compacter=True)  # local aussi
            for fiche in championnats_a_reprendre(rdir, only):
                if over_budget():
                    stopped = True
                    break
                comp = comp_depuis_fiche(fiche)
                print(f"[ARCHIVES] {annee} · {comp['name']} : championnat à reprendre (une course par épreuve)")
                count += 1
                if _championnat_en_archive(comp, fiche.get("category"), fiche.get("selection_reason"), annee, rdir, today):
                    modifiees += 1
                else:
                    print(f"[WARN] [ARCHIVES] {annee} · {comp['name']} : source indisponible, fiches conservées")
                if max_races and count >= max_races:
                    limite = True
                    break
            if modifiees:
                reconstruire_saison_archive(dossier, annee)
            if stopped or limite:
                continue
            a_reviser = [f for f in a_reviser_saison(rdir, only) if not uci.est_championnat(f)]
            if not a_reviser:
                print(f"[ARCHIVES] {annee} : déjà complète, rien à réviser")
                continue
            n = 0
            for fiche in a_reviser:
                if over_budget():
                    stopped = True
                    break
                comp = comp_depuis_fiche(fiche)
                if comp is None:
                    continue
                print(f"[ARCHIVES] {annee} · {fiche.get('name')} : temps manquants, révision")
                count += 1
                race = collect_race(comp, fiche.get("category"), fiche.get("selection_reason"), None, today, [],
                                    None, archive=True)
                if race and race.get("_complete") is not False:
                    race["season"] = annee
                    race["_temps_v"] = TEMPS_VERSION   # même si des valeurs restent illisibles : pas de boucle
                    _dump(os.path.join(rdir, f"{fiche['id']}.json"), compact_race(race))
                    n += 1
                else:
                    print(f"[WARN] [ARCHIVES] {annee} · {fiche.get('name')} : révision sans résultat complet, fiche conservée")
                if max_races and count >= max_races:
                    limite = True
                    break
            print(f"[ARCHIVES] {annee} : révision des temps, {n} course(s) recollectée(s)")
            if n:
                idx = build_index(charger_courses_archive(dossier), annee, [], None)
                idx["archive"], idx["complete"] = True, True
                _dump_if_changed(os.path.join(dossier, "index.json"), idx)
            continue
        if stopped or limite:
            break
        sid = uci.get_season_id(annee)
        if sid is None:
            print(f"[WARN] [ARCHIVES] saison UCI {annee} introuvable : ignorée")
            continue
        comps = uci.list_competitions(sid)
        picked = selection.select(comps, [])
        picked_ids = {c["competition_id"] for c, _, _ in picked}
        if only:
            picked = [p for p in picked if only.lower() in p[0]["name"].lower()]
        picked.sort(key=lambda p: p[0].get("start_date") or "", reverse=True)
        top10_cache = dict(state.get("top10_checked") or {})
        os.makedirs(rdir, exist_ok=True)
        collectees = sondees = echecs = 0

        def ecrire(comp: Dict, category: str, reason: str, fetched: Optional[Dict] = None) -> bool:
            race = collect_race(comp, category, reason, None, today, [], fetched, archive=True)
            if not race:
                return False
            race["season"] = annee
            race["_temps_v"] = TEMPS_VERSION
            _dump(os.path.join(rdir, f"uci-{comp['competition_id']}.json"), compact_race(race))
            return True

        for comp, category, reason in picked:
            if over_budget():
                stopped = True
                break
            if uci.est_championnat(comp):
                anciennes = _fiches_championnat(rdir, comp["competition_id"])
                if anciennes and all(champ_a_jour(f) and not archive_a_recollecter(f) for f in anciennes.values()):
                    continue
                print(f"[COURSE] {annee} · {comp['name']} ({comp.get('uci_class')}, {comp.get('start_date')})")
                if _championnat_en_archive(comp, category, reason, annee, rdir, today):
                    collectees += 1
                else:
                    echecs += 1
                count += 1
                if max_races and count >= max_races:
                    limite = True
                    break
                continue
            existant = _load(os.path.join(rdir, f"uci-{comp['competition_id']}.json"), None)
            if existant is not None and existant.get("_complete") is not False:
                if not archive_a_recollecter(existant):
                    continue
                print(f"[ARCHIVES] {annee} · {comp['name']} : temps manquants, recollecte")
            print(f"[COURSE] {annee} · {comp['name']} ({comp.get('uci_class')}, {comp.get('start_date')})")
            if ecrire(comp, category, reason):
                collectees += 1
            else:
                echecs += 1
            count += 1
            if max_races and count >= max_races:
                limite = True
                break

        # .1 / .2 hors de France : retenues si un Français termine dans les 10 premiers (décision mémorisée).
        if not only and not stopped and not limite:
            for comp in sorted(comps, key=lambda c: c.get("start_date") or "", reverse=True):
                if over_budget():
                    stopped = True
                    break
                if comp["competition_id"] in picked_ids or comp.get("uci_class") not in TOP10_CLASSES:
                    continue
                cid = str(comp["competition_id"])
                if top10_cache.get(cid) is False:
                    continue
                existant = _load(os.path.join(rdir, f"uci-{cid}.json"), None)
                if existant is not None and existant.get("_complete") is not False and not archive_a_recollecter(existant):
                    continue
                data = uci.get_race(comp)
                sondees += 1
                if not data or not data.get("stages"):
                    continue
                probe = {"stages": data["stages"], "final": data.get("final"), "riders": data.get("riders") or {},
                         "race_type": data.get("race_type")}
                ok = selection.french_top10(probe)
                end = _date(comp.get("end_date"))
                if end and end < today and data.get("complete", True):
                    top10_cache[cid] = ok
                if ok:
                    cat = "." + comp["uci_class"].split(".")[1][0]
                    print(f"[COURSE] {annee} · {comp['name']} ({comp.get('uci_class')}, {comp.get('start_date')}) "
                          f"· Français dans le top 10")
                    if ecrire(comp, cat, "francais_top10", fetched=data):
                        collectees += 1
                    else:
                        echecs += 1
                    count += 1
                    if max_races and count >= max_races:
                        limite = True
                        break
                # sauvegarde régulière des décisions (reprise après interruption)
                if sondees % 20 == 0:
                    _dump_if_changed(spath, {"complete": False, "top10_checked": top10_cache}, ignore=())

        print(f"[ARCHIVES] {annee} : {len(picked)} retenues, {collectees} collectées, {sondees} sondées, "
              f"{echecs} sans résultat exploitable")
        courses = charger_courses_archive(dossier)
        # Saison terminée : tout parcouru sans arrêt (budget, limite, filtre) et saison close à la date du jour
        fin = (uci.season_bounds().get(annee) or (None, None))[1]
        close = (fin < today.isoformat()) if fin else annee < today.year   # bornes inconnues : année civile révolue
        termine = not (stopped or limite or only) and close
        if not (stopped or limite or only) and not close:
            print(f"[ARCHIVES] {annee} : saison pas encore close (fin {fin}) : non marquée complète")
        if termine:
            finish_archive_season(annee, dossier, courses)
        idx = build_index(courses, annee, [], None)
        idx["archive"], idx["complete"] = True, termine
        _dump_if_changed(os.path.join(dossier, "index.json"), idx)
        _dump_if_changed(spath, {"complete": termine, "top10_checked": top10_cache}, ignore=())

    if not only:
        # historique du classement UCI (E1c) : budget restant (la réserve), même si des courses restent à collecter ;
        # saisons demandées + saisons du Calendrier (courante comprise)
        r = collecter_classements(sorted(set(years) | set(saisons_calendrier())), today, over_budget_total)
        stopped = stopped or r["interrompu"]
    recap = write_archives_index()
    print(f"[ARCHIVES] récapitulatif : {[(s['season'], s['complete'], s['races']) for s in recap['seasons']]}")
    if stopped:
        print(f"[BUDGET] budget de {budget_min:.0f} min atteint : collecte interrompue, reprise au prochain passage")
    print(f"[FIN] archives {sorted(set(years), reverse=True)} : {count} course(s) collectée(s) ce passage")


# --------------------------------------------------------------------------- tests locaux

def _tests_editions() -> None:
    """cle_edition, alias, editions.json et carrières sur un dossier temporaire (aucun réseau)."""
    import tempfile
    k = cle_edition
    assert k("Paris - Roubaix", "FRA") == k("Paris-Roubaix", "fra") == "paris roubaix|FRA"
    assert k("Paris-Roubaix 2023", "FRA") == k("107e Paris-Roubaix", "FRA") == k("Paris–Roubaix", "FRA")
    assert k("Tour de France", "FRA") != k("Tour de France Saitama Criterium", "FRA")
    assert k("Tour de France", "FRA") != k("Tour de France", "BEL")
    assert k("Grand Prix de l'Essai", "BEL") == k("Grand Prix de l’Essai", "BEL") == k("GRAND PRIX DE L'ESSAI (2024)", "BEL")
    assert k("Liège-Bastogne-Liège", "BEL") == k("Liege - Bastogne - Liege", "BEL")
    assert k("Tour 2.1", "FRA") == "tour 2 1|FRA"          # un numéro sans suffixe d'ordinal n'est pas retiré
    assert k("", "FRA") is None and k("2023", "FRA") is None and k("Paris-Roubaix", "") is None
    with tempfile.TemporaryDirectory() as tmp:
        arch = os.path.join(tmp, "archives")
        def race(i, nom, pays, an, gagnant, fr=None, statut="finished"):
            ref = lambda rid, nm: {"id": rid, "name": nm, "nationality": "FRA", "flag": "fr", "is_french": True, "team": "T"}
            return {"id": i, "name": nom, "country": pays, "uci_class": "1.UWT", "category": "WT", "race_type": "one_day",
                    "start_date": f"{an}-04-10", "status": statut, "winner": ref(*gagnant) if gagnant else None,
                    "best_french": {"rider": ref(*fr), "rank": 2, "classification": "stage"} if fr else None}
        _dump(os.path.join(arch, "2023", "index.json"), {"races": [
            race("a", "Paris - Roubaix", "FRA", 2023, ("x-1", "X Un"), ("f-1", "F Un")),
            race("b", "Tour de France", "FRA", 2023, ("x-1", "X Un")),
            race("c", "Course en cours", "FRA", 2023, None, statut="in_progress")]})
        _dump(os.path.join(arch, "2024", "index.json"), {"races": [
            race("d", "Paris-Roubaix", "FRA", 2024, ("x-2", "X Deux")),
            race("e", "Roubaix Classique", "FRA", 2024, ("x-1", "X Un"))]})
        _dump(os.path.join(arch, "2022", "index.json"), {"races": []})
        # saison sportive = année civile de la date (la saison UCI du dossier n'est qu'un repli)
        assert annee_course({"start_date": "2010-10-16"}, 2011) == 2010 and annee_course({"start_date": "2011-03-05"}, 2011) == 2011
        assert annee_course({"end_date": "2010-10-16"}, 2011) == 2010 and annee_course({}, 2011) == 2011 and annee_course(None, 2011) == 2011
        assert annee_course({"start_date": "1999-01-01"}, 2011) == 2011 and annee_course({"start_date": "n/a"}, 2011) == 2011   # douteux : dossier
        ed = construire_editions(arch, {}, "t")
        assert [e["season"] for e in ed["courses"]["paris roubaix|FRA"]] == [2024, 2023]
        assert ed["courses"]["paris roubaix|FRA"][1]["best_french"]["rank"] == 2
        assert ed["courses"]["paris roubaix|FRA"][0]["best_french"] is None
        assert "course en cours|FRA" not in ed["courses"] and "tour de france|FRA" in ed["courses"]
        assert set(ed["courses"]["paris roubaix|FRA"][0]["winner"]) == {"id", "name", "nationality", "flag", "is_french"}
        ed2 = construire_editions(arch, {"roubaix classique|FRA": "paris roubaix|FRA"}, "t")       # alias : changement de nom
        assert [e["race_id"] for e in ed2["courses"]["paris roubaix|FRA"]] == ["d", "e", "a"] and ed2["alias"]
        # carrières
        def fiche(an, **ridrs):
            return {"season": an, "races": {"a": {"name": "Paris - Roubaix"}}, "riders": ridrs}
        def r(nom, team, stats, rang=None, results=()):
            d = {"name": nom, "nationality": "FRA", "flag": "fr", "team": team, "birth_date": "1990-01-01", "stats": stats, "results": list(results)}
            if rang:
                d["uci_rank"] = rang
            return d
        pod = lambda rk, d="2023-04-10": {"date": d, "race_id": "a", "stage_number": None, "label": "Course", "classification": "stage", "rank": rk}
        _dump(os.path.join(arch, "2023", "riders.json"), fiche(2023, **{
            "x-1": r("X Un", "T1", {"wins": 1, "top10": 3, "race_days": 9}, 4, [pod(1), pod(7)]), "z-9": r("Z Neuf", "T9", {"races": 2})}))
        _dump(os.path.join(arch, "2024", "riders.json"), fiche(2024, **{
            "x-1": r("X Un", "T2", {"podiums": 2}, None, [pod(3, "2024-04-10")]), "xx-1": r("X Un Bis", "T3", {"wins": 5}),
            "_bizarre": r("Bizarre", "T4", {})}))
        car = construire_carrieres(arch, {})
        assert set(car) == {"x", "z", "_"} and set(car["x"]) == {"x-1", "xx-1"}
        x = car["x"]["x-1"]
        assert list(x["seasons"]) == ["2024", "2023"] and x["name"] == "X Un" and x["birth_date"] == "1990-01-01"
        assert x["seasons"]["2023"] == {"team": "T1", "stats": {"wins": 1, "top10": 3, "race_days": 9}, "uci_rank": 4,
                                        "results": [{"date": "2023-04-10", "race_id": "a", "label": "Course", "classification": "stage",
                                                     "rank": 1, "race": "Paris - Roubaix"}]}      # le 7e n'est pas un podium
        assert "uci_rank" not in x["seasons"]["2024"] and x["seasons"]["2024"]["results"][0]["rank"] == 3
        # alias coureur : « xx-1 » est « x-1 » ; contradiction en 2024 (x-1 y figure déjà) : ignoré, rien de fusionné
        car2 = construire_carrieres(arch, {"xx-1": "x-1"})
        assert "xx-1" in car2["x"] and car2["x"]["x-1"]["seasons"]["2024"]["team"] == "T2"
        car3 = construire_carrieres(arch, {"z-9": "x-1"})       # x-1 figure déjà en 2023 : z-9 écarté (jamais deux fiches fusionnées)
        assert "z-9" in car3["z"] and list(car3["x"]["x-1"]["seasons"]) == ["2024", "2023"] and car3["x"]["x-1"]["seasons"]["2023"]["team"] == "T1"
        # fusion « même saison » explicite : les deux fiches de 2024 sont réunies (stats sommées), xx-1 disparaît
        car5 = construire_carrieres(arch, {"xx-1": "x-1"}, ["xx-1"])
        assert "xx-1" not in car5["x"] and car5["x"]["x-1"]["seasons"]["2024"]["stats"] == {"podiums": 2, "wins": 5}
        assert car5["x"]["x-1"]["seasons"]["2024"]["team"] == "T2" and len(car5["x"]["x-1"]["seasons"]["2024"]["results"]) == 1
        assert construire_carrieres(arch, {"xx-1": "x-1"}, ["autre"])["x"].keys() >= {"xx-1"}      # liste sans la source : refus par défaut
        _dump(os.path.join(tmp, "fu.json"), {"a": "b", FUSIONS_CLE: ["a", "zz"], "c": "d"})
        assert charger_alias(os.path.join(tmp, "fu.json")) == {"a": "b", "c": "d"} and charger_fusions(os.path.join(tmp, "fu.json")) == ["a", "zz"]
        assert fusions_valides({"a": "b"}, ["a", "zz"]) == {"a": "b"}
        assert charger_fusions(os.path.join(tmp, "absent.json")) == []
        car4 = construire_carrieres(arch, {"xx-1": "y-7"})      # alias vers un id sans autre fiche : renommage
        assert "y-7" in car4["y"] and "xx-1" not in car4["x"] and car4["y"]["y-7"]["seasons"]["2024"]["stats"] == {"wins": 5}
        assert lettre_carriere("_bizarre") == "_" and lettre_carriere("é-1") == "_" and lettre_carriere("a") == "a"
        assert charger_alias(os.path.join(tmp, "absent.json")) == {}
        _dump(os.path.join(tmp, "al.json"), {"a": "b", "b": "c", "d": "d", "e": 3, "f": "g"})
        assert charger_alias(os.path.join(tmp, "al.json")) == {"b": "c", "f": "g"}      # chaînage a->b->c refusé
        # écriture : seuls les fichiers qui changent sont réécrits ; lettre devenue vide supprimée
        write_archives_editions_carrieres(arch, "t1", {}, {})
        chemins = [os.path.join(arch, "editions.json")] + [os.path.join(arch, "carrieres", f) for f in ("x.json", "z.json", "_.json", "index.json")]
        assert all(os.path.exists(c) for c in chemins)
        os.utime(chemins[1], (1, 1))
        write_archives_editions_carrieres(arch, "t2", {}, {})
        assert os.path.getmtime(chemins[1]) == 1 and _load(chemins[0], {})["generated_at"] == "t1"
        os.remove(os.path.join(arch, "2023", "riders.json")); os.remove(os.path.join(arch, "2024", "riders.json"))
        _dump(os.path.join(arch, "2024", "riders.json"), fiche(2024, **{"x-1": r("X Un", "T2", {"podiums": 2})}))
        write_archives_editions_carrieres(arch, "t3", {}, {})
        assert not os.path.exists(chemins[2]) and not os.path.exists(chemins[3]) and os.path.exists(chemins[1])
        assert _load(chemins[4], {}) == {"alias": {}, "lettres": ["x"]}
    print("[OK] collector.py : éditions et carrières")


def _tests_classements_fin_calendrier() -> None:
    """classements_fin_calendrier + retrait de ranking-<S>.json (sans réseau, lecture et bornes injectées)."""
    import tempfile as _tf
    sauve = (DATA_DIR, RACES_DIR)
    bornes = {2026: ("2025-10-15", "2026-10-18"), 2027: ("2026-10-19", "2027-10-18")}
    rk = {"name": "UCI World Ranking", "date": "2026-10-13", "source": "x", "season": 2026,
          "rows": [{"rank": 1, "rider": "A B", "team": "Équipe A", "team_code": "EQA"}]}
    appels: List[int] = []

    def lire(season_year):
        appels.append(season_year)
        return rk

    def echec(season_year):
        appels.append(season_year)
        raise RuntimeError("panne")
    try:
        with _tf.TemporaryDirectory() as tmp:
            globals()["DATA_DIR"], globals()["RACES_DIR"] = tmp, os.path.join(tmp, "races")
            _dump(os.path.join(tmp, "ranking.json"), {"season": 2027, "rows": [{"rank": 1, "team_code": "ZZZ"}]})
            ch = os.path.join(tmp, "ranking-2026.json")
            auj = dt.date(2026, 11, 17)
            assert classements_fin_calendrier(auj, [2026, 2027], lire, bornes) == [2026] and appels == [2026]   # 2027 = saison du jour : ignorée
            assert _load(ch, {})["rows"][0]["team_code"] == "EQA" and _load(ch, {})["season"] == 2026
            assert classements_fin_calendrier(auj, [2026, 2027], lire, bornes) == [] and appels == [2026]       # immuable : aucune lecture
            os.remove(ch)
            appels.clear()
            assert classements_fin_calendrier(dt.date(2026, 10, 18), [2026], lire, bornes) == [] and appels == []   # fin = aujourd'hui : pas terminée
            assert classements_fin_calendrier(auj, [2030], lire, bornes) == [] and appels == []                   # saison inconnue des bornes
            assert classements_fin_calendrier(auj, [2026], echec, bornes) == [] and appels == [2026] and not os.path.exists(ch)   # échec : rien écrit
            _dump(ch, {"season": 2026, "rows": [{"rank": 1, "team": "X"}]})                                       # ancien sans team_code : relu
            appels.clear()
            assert classements_fin_calendrier(auj, [2026], lire, bornes) == [2026] and appels == [2026]
            assert _load(ch, {})["rows"][0]["team_code"] == "EQA"
            # retrait à la rotation
            _dump(os.path.join(tmp, "index-2026.json"), {})
            assert retirer_saisons_archivees([2026], {"seasons": [{"season": 2026, "complete": False}]}, {}) == [] and os.path.exists(ch)
            assert retirer_saisons_archivees([2026], {"seasons": [{"season": 2026, "complete": True}]}, {}) == [2026]
            assert not os.path.exists(ch) and os.path.exists(os.path.join(tmp, "ranking.json"))
            # fiches coureurs : une saison terminée prend son classement de fin de saison, pas celui du jour (saison suivante)
            global _ranking_du_jour
            sauve_rj = _ranking_du_jour
            jour = {"name": "UCI World Ranking", "date": "2026-11-17", "source": "x", "season": 2027, "rows": [{"rank": 1, "rider": "C D", "team_code": "ZZZ"}]}
            _ranking_du_jour = lambda today: jour
            try:
                _dump(ch, rk)                                                            # ranking-2026.json du 13/10
                rp = os.path.join(tmp, "riders-2026.json")
                write_riders_files([2026, 2027], 2026, {}, auj)                          # intersaison : 2026 encore courante
                assert _load(rp, {})["ranking"]["date"] == "2026-10-13"
                assert _load(os.path.join(tmp, "riders-2027.json"), {})["ranking"]["date"] == "2026-11-17"
                _dump(rp, dict(_load(rp, {}), ranking={"date": "2026-11-17"}))            # écrit autrefois avec le classement du jour
                write_riders_files([2026, 2027], 2027, {}, auj)                          # 2026 passée : recalculée une fois
                assert _load(rp, {})["ranking"]["date"] == "2026-10-13"
                m = os.path.getmtime(rp)
                os.utime(rp, (1, 1))
                write_riders_files([2026, 2027], 2027, {}, auj)                          # déjà au bon classement : intacte
                assert os.path.getmtime(rp) == 1 and m != 1
                os.remove(ch)
                os.remove(rp)
                write_riders_files([2026, 2027], 2027, {}, auj)                          # passée sans classement de fin : aucun
                assert _load(rp, {})["ranking"] is None
            finally:
                _ranking_du_jour = sauve_rj
    finally:
        globals()["DATA_DIR"], globals()["RACES_DIR"] = sauve


def _tests_classements() -> None:
    """Historique du classement UCI : choix, écriture, immuabilité, reprise sur budget, saison en cours (réponses simulées)."""
    import tempfile as _tf
    sauve = (DATA_DIR, ARCHIVES_DIR, uci.get_season_id, uci.season_bounds, uci_ranking.contexte_classement,
             uci_ranking.list_moments, uci_ranking.get_ranking_moment)
    appels: List[Any] = []
    mardis = [(dt.date(2025, 2, 4) + dt.timedelta(days=7 * k)).isoformat() for k in range(10)]    # 04/02 -> 08/04/2025
    moments = [{"moment_id": 500 + k, "date": d} for k, d in enumerate(mardis)]

    def contexte(annee, groupes=(1, 3)):
        return {"season": annee, "season_id": 90 + annee % 100, "group_id": 1, "ranking_id": 1, "name": "UCI World Ranking"}

    def lire_moment(annee, moment_id, group_id=1, taille=None):
        appels.append(moment_id)
        rows = [{"rank": k + 1, "rider": f"NOM{k} Pre", "birth_date": "1990-01-02", "points": 1000 - k, "team_code": "AAA",
                 "nationality": "FRA" if k % 400 == 399 else "BEL"} for k in range(800)]
        return {"name": "UCI World Ranking", "date": None, "moment_id": moment_id, "group_id": 1, "rows": rows}

    try:
        with _tf.TemporaryDirectory() as tmp:
            globals()["DATA_DIR"], globals()["ARCHIVES_DIR"] = os.path.join(tmp, "data"), os.path.join(tmp, "arch")
            uci.get_season_id = lambda annee: 90 + annee % 100
            uci.season_bounds = lambda: {2025: ("2024-10-15", "2025-10-14"), 2026: ("2025-10-15", "2026-10-18"), 2027: ("2026-10-19", "2027-10-18")}
            uci_ranking.contexte_classement = contexte
            uci_ranking.list_moments = lambda sid, rid: [dict(m) for m in moments]
            uci_ranking.get_ranking_moment = lire_moment
            wt = [{"name": "Course A", "uci_class": "1.UWT", "start_date": "2025-03-02", "end_date": "2025-03-02"},
                  {"name": "Course B", "uci_class": "2.UWT", "start_date": "2025-03-20", "end_date": "2025-03-25"},
                  {"name": "Course Pro", "uci_class": "1.Pro", "start_date": "2025-03-09", "end_date": "2025-03-09"}]
            _dump(os.path.join(ARCHIVES_DIR, "2025", "index.json"), {"season": 2025, "complete": True, "archive": True, "races": wt})
            d25 = dossier_classements(2025)
            r = collecter_classements([2025], dt.date(2026, 11, 14))
            assert r == {"ecrits": 5, "restants": 0, "interrompu": False}, r
            index = _load(os.path.join(d25, "index.json"), None)
            assert [e["date"] for e in index] == ["2025-02-25", "2025-03-04", "2025-03-25", "2025-04-01", "2025-04-08"], index
            assert index[1] == {"date": "2025-03-04", "raisons": ["après Course A"], "fichier": "2025-03-04.json"}
            assert index[3]["raisons"] == ["après Course B"] and index[2]["raisons"] == ["fin de mois"]
            f = _load(os.path.join(d25, "2025-03-04.json"), None)
            assert f["date"] == "2025-03-04" and f["nom"] == "UCI World Ranking" and f["moment_id"] == 504 and f["raisons"] == ["après Course A"]
            assert len(f["lignes"]) == 500 + 1 and f["lignes"][0] == [1, "nom0-pre-19900102", 1000, "AAA"], len(f["lignes"])   # 500 premières + 1 Français au-delà (rang 800)
            assert _load(os.path.join(d25, CLASSEMENTS_ETAT), {}) == {"complet": True, "groupe": 1, "source": "archive"}
            assert len(appels) == 5
            appels.clear()
            assert collecter_classements([2025], dt.date(2026, 11, 14))["ecrits"] == 0 and appels == []       # saison complète : aucune requête
            uci_ranking.contexte_classement = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("aucune requête attendue"))
            assert collecter_classements([2025], dt.date(2026, 11, 14))["ecrits"] == 0
            uci_ranking.contexte_classement = contexte

            # immuabilité : un instantané écrit n'est jamais relu ni réécrit, même si ses raisons changent (seul index.json suit)
            d24 = dossier_classements(2024)
            _dump(os.path.join(d24, "2025-03-04.json"), {"date": "2025-03-04", "sentinelle": True})
            _dump(os.path.join(ARCHIVES_DIR, "2024", "index.json"), {"season": 2024, "complete": True, "races": wt})
            r = collecter_classements([2024], dt.date(2025, 4, 20))
            assert r["ecrits"] == 4 and 504 not in appels and _load(os.path.join(d24, "2025-03-04.json"), {}).get("sentinelle") is True
            assert [e["date"] for e in _load(os.path.join(d24, "index.json"), [])][1] == "2025-03-04"
            assert not os.path.exists(os.path.join(d24, CLASSEMENTS_ETAT))      # bornes de saison inconnues : jamais déclarée définitive
            appels.clear()

            # reprise sur budget : 2 instantanés puis arrêt, le passage suivant complète sans rien relire
            shutil.rmtree(d25)
            compte = {"n": 0}

            def budget():
                return compte["n"] >= 2
            lire_ref = uci_ranking.get_ranking_moment

            def lire_compte(*a, **k):
                compte["n"] += 1
                return lire_ref(*a, **k)
            uci_ranking.get_ranking_moment = lire_compte
            r = collecter_classements([2025], dt.date(2026, 11, 14), budget)
            assert r == {"ecrits": 2, "restants": 3, "interrompu": True}, r
            assert appels == [509, 508], appels                                  # les plus récents d'abord
            assert not os.path.exists(os.path.join(d25, CLASSEMENTS_ETAT))
            assert len(_load(os.path.join(d25, "index.json"), [])) == 2
            appels.clear()
            uci_ranking.get_ranking_moment = lire_moment
            r = collecter_classements([2025], dt.date(2026, 11, 14))
            assert r["ecrits"] == 3 and r["restants"] == 0 and sorted(appels) == [503, 504, 507] and len(_load(os.path.join(d25, "index.json"), [])) == 5
            assert _load(os.path.join(d25, CLASSEMENTS_ETAT), {}).get("complet") is True

            # saison en cours (index du Calendrier) : mois non finis exclus, nouveaux instantanés ajoutés au fil des semaines
            _dump(os.path.join(DATA_DIR, "index-2025.json"), {"season": 2025, "races": wt})
            shutil.rmtree(os.path.join(ARCHIVES_DIR, "2025"))
            shutil.rmtree(d25)
            appels.clear()
            r = collecter_classements([2025], dt.date(2025, 3, 20))              # saison 2025 « en cours » au 20/03/2025
            assert sorted(e["date"] for e in _load(os.path.join(d25, "index.json"), [])) == ["2025-02-25", "2025-03-04"], r
            assert not os.path.exists(os.path.join(d25, CLASSEMENTS_ETAT))
            appels.clear()
            r = collecter_classements([2025], dt.date(2025, 4, 3))               # mars fini (25/03) + après Course B (01/04)
            assert sorted(appels) == [507, 508], appels
            assert [e["date"] for e in _load(os.path.join(d25, "index.json"), [])] == ["2025-02-25", "2025-03-04", "2025-03-25", "2025-04-01"]
            # moments illisibles : WARN, rien d'écrit, aucune exception
            uci_ranking.list_moments = lambda sid, rid: []
            assert collecter_classements([2023], dt.date(2026, 11, 14)) == {"ecrits": 0, "restants": 0, "interrompu": False}
            # saisons du Calendrier
            _dump(os.path.join(DATA_DIR, "seasons.json"), {"current": 2026, "available": [2026, 2027]})
            assert saisons_calendrier() == [2026, 2027]
    finally:
        (globals()["DATA_DIR"], globals()["ARCHIVES_DIR"], uci.get_season_id, uci.season_bounds, uci_ranking.contexte_classement,
         uci_ranking.list_moments, uci_ranking.get_ranking_moment) = sauve


def _tests_demi_etapes() -> None:
    """Demi-étapes d'un même jour (« Étape 3a » / « 3b ») : clés de notification distinctes, étapes sans suffixe inchangées."""
    race = {"id": "uci-1", "stages": [{"number": 3, "name": "Étape 3a"}, {"number": 3, "name": "Étape 3b"}, {"number": 4, "name": "Étape 4"},
                                      {"number": 0, "name": "Prologue"}, {"number": None, "name": "Course"}]}
    assert [stage_key(race, i) for i in range(5)] == ["uci-1:3a", "uci-1:3b", "uci-1:4", "uci-1:0", "uci-1:F"]
    idx = build_index([{"id": "uci-1", "name": "T", "race_type": "stage_race", "start_date": "2023-01-01", "end_date": "2023-01-05", "status": "finished",
                        "stages": [], "riders": {}}], 2023, [], None)
    assert isinstance(idx, dict)


def _tests_pannes() -> None:
    """Source facultative en panne : rien de publié n'est effacé (sans réseau)."""
    import tempfile
    sauve = globals()["DATA_DIR"], uci_ranking.get_ranking
    with tempfile.TemporaryDirectory() as tmp:
        globals()["DATA_DIR"] = tmp
        try:
            bloc = {"source": "lnc", "updated": "2026-10-04", "individual": [{"rank": 1}], "races": [{"name": "M", "date": "2026-10-04"}]}
            _dump(os.path.join(tmp, "index.json"), {"season": 2026, "fdj_united_series": bloc, "upcoming": [{"name": "U", "start_date": "2027-01-01"}]})
            _dump(os.path.join(tmp, "index-2027.json"), {"season": 2027, "upcoming": [{"name": "U", "start_date": "2027-01-01"}]})
            assert fdj_conserve(None, 2026) == bloc and fdj_conserve(None, 2027) is None
            neuf = dict(bloc, individual=[{"rank": 2}], races=[], updated=None)
            assert fdj_conserve(neuf, 2026) == dict(neuf, races=bloc["races"], updated="2026-10-04")
            assert len(a_venir_publiees()) == 1
            rk = {"season": 2027, "rows": [{"rank": i} for i in range(10)], "_fetched": "2026-12-01"}
            _dump(os.path.join(tmp, "ranking.json"), rk)
            for lu in (None, {"season": 2027, "rows": []}, {"season": 2027, "rows": rk["rows"][:5]}):
                uci_ranking.get_ranking = lambda **k: lu
                assert _ranking_du_jour(dt.date(2026, 12, 23))["rows"] == rk["rows"], lu
        finally:
            globals()["DATA_DIR"], uci_ranking.get_ranking = sauve


def _tests_jours() -> None:
    fr = {"id": "a", "name": "Jean A", "flag": "fr", "team": "Eq", "is_french": True}
    be = {"id": "b", "name": "Jan B", "flag": "be", "team": "Eq2"}
    res = lambda *ids: {"stage": [{"rank": i + 1, "rider_id": x} for i, x in enumerate(ids)], "gc": [{"rank": 1, "rider_id": ids[0]}]}
    tour = {"id": "uci-1", "name": "Tour X", "country": "FRA", "flag": "fr", "uci_class": "2.1", "category": ".1", "race_type": "stage_race",
            "status": "in_progress", "start_date": "2026-12-30", "end_date": "2027-01-02", "riders": {"a": fr, "b": be},
            "stages": [{"number": 1, "name": "Étape 1", "date": "2026-12-30", "type": "road", "start": "P", "finish": "Q", "results": res("b", "a")},
                       {"number": 2, "name": "Étape 2", "date": "2026-12-31", "type": "road", "cancelled": True, "results": {}}]}
    un = {"id": "uci-2", "name": "GP Y", "country": "BEL", "uci_class": "1.UWT", "category": "WT", "race_type": "one_day", "status": "finished",
          "start_date": "2026-12-30", "end_date": "2026-12-30", "riders": {"a": fr, "b": be}, "winner": be,
          "stages": [{"number": None, "name": "Course", "date": "2026-12-30", "type": "road", "results": res("b", "a")}]}
    avenir = [{"name": "Tour X", "country": "FRA", "start_date": "2026-12-30", "end_date": "2027-01-02", "category": ".1"},
              {"name": "Down Under", "country": "AUS", "start_date": "2027-01-19", "end_date": "2027-01-20", "category": "WT"}]
    j26 = construire_jours(2026, [tour, un, tour], avenir, dt.date(2026, 12, 30))
    assert [e["r"] for e in j26["jours"]["2026-12-30"]] == ["uci-2", "uci-1"] and list(j26["jours"]) == ["2026-12-30", "2026-12-31"], j26
    e = j26["jours"]["2026-12-30"][1]
    assert e["s"] == "1" and e["v"] == {"id": "b", "n": "Jan B", "f": "be", "eq": "Eq2"} and e["fr"] == {"id": "a", "n": "Jean A", "eq": "Eq", "rg": 2}
    assert e["lg"] == {"id": "b", "n": "Jan B", "f": "be"} and e["de"] == "P" and "km" not in e
    assert j26["jours"]["2026-12-31"] == [{"r": "uci-1", "s": "2", "l": "Étape 2", "t": "road", "st": "annule"}]
    assert "s" not in j26["jours"]["2026-12-30"][0] and j26["courses"]["uci-1"]["e"] == 1
    j27 = construire_jours(2027, [tour, un], avenir, dt.date(2026, 12, 30))
    assert list(j27["jours"]) == ["2027-01-01", "2027-01-02", "2027-01-19", "2027-01-20"], j27
    assert _avec_cle({"name": "Kuurne-Brussels-Kuurne", "country": "BEL"}, {"kuurne brussels kuurne|BEL": "kuurne brussel kuurne|BEL"})["k"] == "kuurne brussel kuurne|BEL"
    assert _avec_cle({"name": "Tour de Vendée", "country": None, "source": "lnc", "k": "vieux|X"}, {}) == {"name": "Tour de Vendée", "country": "FRA", "source": "lnc", "flag": "fr"}
    assert j27["courses"]["av-down-under-2027-01-19"]["av"] == 1 and j27["jours"]["2027-01-01"] == [{"r": "uci-1", "st": "prevu"}]
    tour_av = [{"name": "Tour de France", "start_date": "2027-07-02", "end_date": "2027-07-04", "parcours": "p"}]
    jp = construire_jours(2027, [], tour_av, dt.date(2027, 1, 1), {"p": {"etapes": [
        {"n": 1, "date": "2027-07-02", "de": "A", "vers": "B", "km": 185.0, "type": "Plat"},
        {"n": 2, "date": "2027-07-04", "de": "B", "vers": "C", "km": 38.0, "type": "C.l.m individuel"}]}})
    assert jp["jours"] == {"2027-07-02": [{"r": "av-tour-de-france-2027-07-02", "st": "prevu", "l": "Étape 1", "de": "A", "vers": "B", "km": 185.0}],
                           "2027-07-04": [{"r": "av-tour-de-france-2027-07-02", "st": "prevu", "l": "Étape 2", "de": "B", "vers": "C",
                                           "km": 38.0, "t": "itt"}]}, jp["jours"]
    ttt = dict(un, stages=[dict(un["stages"][0], type="ttt", results={"stage": [{"rank": 1, "rider_id": "a", "time_s": 9}]})],
               riders={"a": fr})
    assert construire_jours(2026, [ttt])["jours"]["2026-12-30"][0]["v"] == {"n": "Eq", "equipe": 1}
    renommee = construire_jours(2026, [ttt], alias={cle_edition(ttt.get("name"), ttt.get("country")) or "": "ancien nom|FRA"})
    assert [c.get("k") for c in renommee["courses"].values()] == (["ancien nom|FRA"] if cle_edition(ttt.get("name"), ttt.get("country")) else [None])


def _tests() -> None:
    _tests_jours()
    _tests_pannes()
    _tests_demi_etapes()
    _reel_classements = globals()["collecter_classements"]
    _appels_cl: List[Any] = []
    globals()["collecter_classements"] = lambda *a, **k: _appels_cl.append(a[0]) or {"ecrits": 0, "restants": 0, "interrompu": False}   # pas de réseau via run_archive
    # 1) aucun appel réseau à l'import (sous-processus dont les fonctions réseau lèvent une exception)
    code = ("import netutil\n"
            "def _non(*a, **k): raise RuntimeError('appel réseau à l import')\n"
            "netutil.fetch_text = netutil.fetch_json = netutil.post_form_json = _non\n"
            "import urllib.request\nurllib.request.urlopen = _non\n"
            "import collector\n")
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                       cwd=os.path.dirname(os.path.abspath(__file__)))
    assert r.returncode == 0, r.stderr
    # 1b) archive_a_recollecter
    ok = {"rank": 1, "rider_id": "a", "time_s": 100, "gap_s": 0}
    sans = {"rank": 2, "rider_id": "b", "gap_s": 5}                       # classé, ni statut ni time_s
    abandon = {"status": "DNF", "rider_id": "c"}                            # statut : normal sans temps
    assert not archive_a_recollecter({"stages": [{"type": "road", "results": {"stage": [ok, abandon], "gc": [ok]}}], "final": {"gc": [ok]}})
    assert archive_a_recollecter({"stages": [{"type": "road", "results": {"stage": [ok, sans]}}]})
    assert archive_a_recollecter({"stages": [{"type": "itt", "results": {"gc": [ok, sans]}}]})
    assert archive_a_recollecter({"stages": [{"results": {"gc": [sans]}}]})                       # type absent = route
    assert not archive_a_recollecter({"stages": [{"type": "ttt", "results": {"stage": [sans], "gc": [sans]}}]})
    assert not archive_a_recollecter({"stages": [{"type": "road", "results": {"points": [sans], "teams": [sans]}}]})
    assert archive_a_recollecter({"stages": [], "final": {"gc": [ok, sans]}})
    assert archive_a_recollecter({"stages": [], "final": {"stage": [sans]}})
    assert not archive_a_recollecter({"stages": [{"type": "road", "results": {"gc": [{"rank": None, "rider_id": "d"}]}}]})
    assert not archive_a_recollecter({"stages": [{"type": "road", "results": {"gc": [sans]}}], "_temps_v": TEMPS_VERSION})
    assert archive_a_recollecter({"stages": [{"type": "road", "results": {"gc": [sans]}}], "_temps_v": TEMPS_VERSION - 1})
    assert not archive_a_recollecter({"stages": [{"type": "road", "results": {"stage": [ok, {"rank": None, "status": "DNF", "rider_id": "e"}]}}]})
    assert not archive_a_recollecter({}) and not archive_a_recollecter({"stages": None, "final": None})
    # 2) compact_race
    def L(n, **extra):
        return [dict({"rank": i + 1, "rider_id": f"r{i}", "gap_s": None, "status": None, "time_s": i}, **extra) for i in range(n)]
    race = {
        "id": "uci-1", "name": "Test", "_complete": True, "season": 2023,
        "stages": [
            {"number": 1, "_aso_done": True, "route": None,
             "results": {"stage": L(100), "gc": L(100), "points": L(80), "kom": L(50), "vide": []}},
            {"number": 2, "_aso_done": True, "results": {"stage": L(100), "gc": L(100), "points": L(80)}},
        ],
        "final": {"gc": L(100), "points": L(80)},
        "riders": {"r0": {"id": "r0", "name": "A", "bib": None, "is_french": False}},
    }
    avant = copy.deepcopy(race)
    c = compact_race(race)
    assert race == avant                                              # entrée intacte
    e1, e2 = c["stages"]
    assert len(e1["results"]["stage"]) == 100 and len(e1["results"]["gc"]) == 100
    assert len(e1["results"]["points"]) == ANNEX_TOP and len(e1["results"]["kom"]) == ANNEX_TOP
    assert e1["results"]["vide"] == []
    assert len(e2["results"]["points"]) == 80                         # dernière étape : annexes complètes
    assert len(c["final"]["points"]) == 80 and len(c["final"]["gc"]) == 100
    assert "_aso_done" not in e1 and "_aso_done" not in e2
    assert all(None not in r.values() for res in (e1["results"], e2["results"], c["final"]) for lg in res.values() for r in lg)
    assert "gap_s" not in e1["results"]["stage"][0] and e1["results"]["stage"][0]["time_s"] == 0
    assert c["riders"]["r0"] == {"id": "r0", "name": "A", "is_french": False}
    assert c["_complete"] is True and c["season"] == 2023
    assert "route" in e1 and e1["route"] is None                      # seules les lignes de classement et riders sont nettoyées
    assert compact_race({"id": "x", "stages": [], "final": None, "riders": {}})["final"] is None
    # 3) rotation N / N-1 sur un dossier temporaire (aucun réseau : classement UCI et fin de saison remplacés)
    import tempfile
    sauve = (DATA_DIR, RACES_DIR, ARCHIVES_DIR, finish_archive_season, _ranking_du_jour)
    sauve_cfc = classements_fin_calendrier
    sauve_ix = charger_index_archives
    globals_ = globals()
    try:
        with tempfile.TemporaryDirectory() as tmp:
            globals_["DATA_DIR"] = tmp
            globals_["RACES_DIR"] = os.path.join(tmp, "races")
            globals_["ARCHIVES_DIR"] = os.path.join(tmp, "archives")

            def course(cid, annee, vainqueur_fr=False):
                rid = "a-b-19900101"
                return {"id": cid, "name": f"Course {cid}", "season": annee, "race_type": "one_day", "uci_class": "1.UWT",
                        "category": "WT", "start_date": f"{annee}-03-01", "end_date": f"{annee}-03-01", "status": "finished",
                        "stages": [{"number": None, "date": f"{annee}-03-01", "name": "Course",
                                    "results": {"stage": [{"rank": 1, "status": None, "bib": None, "rider_id": rid, "time_s": 100}]}}],
                        "final": None, "_complete": True,
                        "riders": {rid: {"id": rid, "name": "A B", "nationality": "FRA" if vainqueur_fr else "BEL",
                                         "flag": "fr", "is_french": vainqueur_fr, "team": None}}}

            def bouchon_fin(annee, dossier, courses=None):
                _dump(os.path.join(dossier, "riders.json"), {"season": annee, "riders": {}})
                return {"ranking": None, "riders": {}}

            globals_["finish_archive_season"] = bouchon_fin
            globals_["_ranking_du_jour"] = lambda today: None
            globals_["classements_fin_calendrier"] = lambda *a, **k: []   # jamais de réseau dans ces tests
            auj = dt.date(2028, 6, 1)
            assert migrer_saisons_anciennes(auj) == []                   # pas de seasons.json : rien
            for cid, an in (("uci-1", 2028), ("uci-2", 2027), ("uci-3", 2026), ("uci-4", 2026)):
                _dump(os.path.join(RACES_DIR, f"{cid}.json"), course(cid, an, vainqueur_fr=(cid == "uci-3")))
            def idx(an, fin, avenir=()):
                _dump(os.path.join(tmp, f"index-{an}.json"),
                      {"season": an, "races": [{"id": "x", "start_date": f"{an}-03-01", "end_date": fin}],
                       "upcoming": [{"name": "U", "start_date": d, "end_date": d} for d in avenir]})
                _dump(os.path.join(tmp, f"riders-{an}.json"), {"season": an, "riders": {}})
            idx(2028, "2028-03-01", avenir=("2028-09-01",))   # 2028 : course à venir -> pas terminée
            idx(2027, "2027-10-20")                            # 2027 : terminée depuis longtemps
            idx(2026, "2026-10-20")
            _dump(os.path.join(tmp, "seasons.json"), {"current": 2028, "available": [2028, 2027, 2026]})
            # fonction pure : règle des 14 jours, courses à venir, index absent ou vide
            d = dt.date
            ix_ = {2027: {"races": [{"end_date": "2027-10-20"}], "upcoming": []}}
            assert saisons_a_archiver([2026], ix_, d(2027, 11, 3)) == []                  # 14 jours exactement : pas encore
            # intersaison : journée libre pour archives.yml seulement sans course proche (en cours, finie ou à venir à 3 jours près)
            cal = {2027: {"races": [{"start_date": "2026-10-21", "end_date": "2026-10-25", "status": "finished"}],
                          "upcoming": [{"start_date": "2027-01-19", "end_date": "2027-01-24"}]}}
            assert not periode_de_courses(cal, d(2026, 11, 17)) and not periode_de_courses(cal, d(2027, 1, 15))
            assert periode_de_courses(cal, d(2027, 1, 16)) and periode_de_courses(cal, d(2027, 1, 20)) and periode_de_courses(cal, d(2027, 1, 27))
            assert periode_de_courses(cal, d(2026, 10, 28)) and not periode_de_courses(cal, d(2026, 10, 29))
            assert periode_de_courses({2027: {"races": [{"start_date": "2026-01-01", "status": "in_progress"}]}}, d(2026, 11, 17))
            assert periode_de_courses({}, d(2026, 11, 17)) and periode_de_courses({2027: {"races": []}}, d(2026, 11, 17))   # rien de lisible : prudence
            assert saisons_a_archiver([2026], ix_, d(2027, 11, 4)) == [2026]
            assert saisons_a_archiver([2026], {2027: {"races": [{"start_date": "2027-10-20"}]}}, d(2027, 11, 4)) == [2026]   # start_date à défaut
            assert saisons_a_archiver([2026], {2027: {"races": [{"end_date": "2027-03-01"}], "upcoming": [{"end_date": "2027-12-01"}]}}, d(2027, 11, 4)) == []
            assert saisons_a_archiver([2026], {2027: {"races": [{"end_date": "2027-03-01"}], "upcoming": [{"end_date": "2027-12-01"}]}}, d(2028, 1, 1)) == [2026]   # tout est passé
            assert saisons_a_archiver([2026], {}, d(2030, 1, 1)) == []                      # index absent
            assert saisons_a_archiver([2026], {2027: {"races": [], "upcoming": []}}, d(2030, 1, 1)) == []   # index vide
            assert saisons_a_archiver([2025, 2026, 2027], {2026: ix_[2027], 2027: ix_[2027]}, d(2028, 1, 1)) == [2025, 2026]
            # une course de 2026 déjà présente en archive ne doit pas être écrasée
            _dump(os.path.join(ARCHIVES_DIR, "2026", "races", "uci-4.json"), {"id": "uci-4", "marque": "existante", "season": 2026,
                                                                              "name": "X", "race_type": "one_day", "stages": [], "riders": {}})
            assert migrer_saisons_anciennes(auj) == [2026]               # 2027 terminée ; 2028 non -> 2027 reste
            # la migration ne supprime plus rien dans data/ (c'est retirer_saisons_archivees, côté dépôt principal)
            assert all(os.path.exists(os.path.join(RACES_DIR, f"uci-{i}.json")) for i in (1, 2, 3, 4))
            assert os.path.exists(os.path.join(tmp, "index-2026.json")) and os.path.exists(os.path.join(tmp, "riders-2026.json"))
            a26 = os.path.join(ARCHIVES_DIR, "2026")
            assert _load(os.path.join(a26, "races", "uci-4.json"), {}).get("marque") == "existante"
            assert _load(os.path.join(a26, "races", "uci-3.json"), {})["riders"]["a-b-19900101"].get("team", "absent") == "absent"   # compacté
            ix = _load(os.path.join(a26, "index.json"), {})
            assert ix["archive"] is True and ix["complete"] is True and ix["season"] == 2026
            assert _load(os.path.join(a26, "state.json"), {}) == {"complete": True, "top10_checked": {}}
            assert os.path.exists(os.path.join(a26, "riders.json"))
            assert migrer_saisons_anciennes(auj) == []                   # déjà migrée : ignorée (pas de nouvelle requête)
            # fin de saison : data/ranking-<S>.json réutilisé sans requête
            _dump(os.path.join(tmp, "ranking-2031.json"), {"season": 2031, "rows": [{"rank": 1, "team_code": "AAA"}]})
            _dump(os.path.join(tmp, "ranking-2032.json"), {"season": 2032, "rows": [{"rank": 1, "team": "sans code"}]})
            assert lire_classement_fin_saison(2031)["rows"][0]["team_code"] == "AAA"
            os.remove(os.path.join(tmp, "ranking-2031.json")); os.remove(os.path.join(tmp, "ranking-2032.json"))
            # retirer_saisons_archivees (index public injecté, aucun réseau)
            noms = {2026: ["uci-3.json", "uci-4.json"]}
            assert retirer_saisons_archivees([2026], None, noms) == []                                     # index injoignable
            assert retirer_saisons_archivees([2026], {"seasons": "x"}, noms) == []
            assert retirer_saisons_archivees([2026], {"seasons": [{"season": 2026, "complete": False}]}, noms) == []   # pas complète
            assert retirer_saisons_archivees([2026], {"seasons": [{"season": 2025, "complete": True}]}, noms) == []    # absente
            assert os.path.exists(os.path.join(RACES_DIR, "uci-3.json")) and os.path.exists(os.path.join(tmp, "index-2026.json"))
            assert retirer_saisons_archivees([2026], {"seasons": [{"season": 2026, "complete": True}]}, noms) == [2026]
            assert not os.path.exists(os.path.join(RACES_DIR, "uci-3.json")) and not os.path.exists(os.path.join(RACES_DIR, "uci-4.json"))
            assert not os.path.exists(os.path.join(tmp, "index-2026.json")) and not os.path.exists(os.path.join(tmp, "riders-2026.json"))
            assert os.path.exists(os.path.join(RACES_DIR, "uci-1.json")) and os.path.exists(os.path.join(RACES_DIR, "uci-2.json"))
            assert os.path.exists(os.path.join(tmp, "index-2027.json")) and os.path.exists(os.path.join(tmp, "riders-2028.json"))
            assert retirer_saisons_archivees([2026], {"seasons": [{"season": 2026, "complete": True}]}, noms) == [2026]   # idempotent
            # 2028 terminée depuis plus de 14 jours -> 2027 part aussi ; échec de la fin de saison : rien n'est supprimé
            idx(2028, "2028-10-25")
            def echec(annee, dossier, courses=None):
                raise RuntimeError("panne")
            globals_["finish_archive_season"] = echec
            assert migrer_saisons_anciennes(dt.date(2028, 11, 8)) == []          # 14 jours exactement : pas encore
            assert migrer_saisons_anciennes(dt.date(2028, 11, 9)) == [] and os.path.exists(os.path.join(RACES_DIR, "uci-2.json"))   # panne
            globals_["finish_archive_season"] = bouchon_fin
            assert migrer_saisons_anciennes(dt.date(2028, 11, 9)) == [2027]
            assert os.path.exists(os.path.join(RACES_DIR, "uci-2.json")) and os.path.exists(os.path.join(ARCHIVES_DIR, "2027", "races", "uci-2.json"))
            recap = write_archives_index("2028-01-01T00:00:00Z")
            assert [s["season"] for s in recap["seasons"]] == [2027, 2026] and all(s["complete"] for s in recap["seasons"])
            # write_season_indexes : une saison dont la suivante est terminée n'est plus listée
            _dump(os.path.join(RACES_DIR, "uci-6.json"), course("uci-6", 2026))
            _dump(os.path.join(RACES_DIR, "uci-7.json"), course("uci-7", 2027))
            futur = {"name": "U", "start_date": "2028-09-01", "end_date": "2028-09-01"}
            globals_["charger_index_archives"] = lambda: None        # archives injoignables : rien n'est supprimé
            cal = {2028: build_index([course("uci-1", 2028)], 2028, [futur], None)}
            write_season_indexes(2028, cal, auj)
            assert _load(os.path.join(tmp, "seasons.json"), {}) == {"current": 2028, "available": [2028, 2027]}   # 2027 terminée -> 2026 sortie
            assert os.path.exists(os.path.join(RACES_DIR, "uci-6.json"))           # ... mais ses fichiers restent
            globals_["charger_index_archives"] = lambda: {"seasons": [{"season": 2026, "complete": True}, {"season": 2027, "complete": False}]}
            write_season_indexes(2028, cal, auj)
            assert not os.path.exists(os.path.join(RACES_DIR, "uci-6.json")) and not os.path.exists(os.path.join(tmp, "riders-2026.json"))
            assert os.path.exists(os.path.join(RACES_DIR, "uci-7.json"))           # 2027 : pas complète côté archives
            cal = {2028: build_index([course("uci-1", 2028)], 2028, [], None)}
            write_season_indexes(2028, cal, dt.date(2028, 6, 1))    # 2028 sans course à venir, terminée depuis le 2028-03-01
            assert _load(os.path.join(tmp, "seasons.json"), {})["available"] == [2028]   # 2027 sortie à son tour
            assert os.path.exists(os.path.join(RACES_DIR, "uci-7.json"))
            globals_["charger_index_archives"] = lambda: {"seasons": [{"season": 2027, "complete": True}]}
            write_season_indexes(2028, cal, dt.date(2028, 6, 1))
            assert not os.path.exists(os.path.join(RACES_DIR, "uci-7.json")) and not os.path.exists(os.path.join(tmp, "index-2027.json"))
            _dump(os.path.join(RACES_DIR, "uci-7.json"), course("uci-7", 2027))
            _dump(os.path.join(tmp, "index-2027.json"), {"season": 2027, "races": [{"id": "x", "start_date": "2027-03-01", "end_date": "2027-10-20"}], "upcoming": []})
            globals_["charger_index_archives"] = lambda: None
            write_season_indexes(2028, cal, dt.date(2028, 3, 10))   # moins de 14 jours après la dernière course de 2028
            assert _load(os.path.join(tmp, "seasons.json"), {})["available"] == [2028, 2027]
            # intersaison : la saison suivante (calculée) reste listée
            write_season_indexes(2027, {2027: build_index([course("uci-7", 2027)], 2027, [], None),
                                        2028: build_index([], 2028, [futur], None)}, dt.date(2027, 12, 1))
            assert _load(os.path.join(tmp, "seasons.json"), {})["available"] == [2028, 2027]
    finally:
        globals_["DATA_DIR"], globals_["RACES_DIR"], globals_["ARCHIVES_DIR"], globals_["finish_archive_season"], globals_["_ranking_du_jour"] = sauve
        globals_["classements_fin_calendrier"] = sauve_cfc
        globals_["charger_index_archives"] = sauve_ix
    import tempfile as _tf
    # 3b) vainqueur d'une course par étapes terminée : général FINAL prioritaire, révision locale des archives
    def etapes_course(gc_dern, final_gc, statut="finished"):
        ref = lambda i, fr=False: {"id": i, "name": i.upper(), "nationality": "FRA" if fr else "BEL", "is_french": fr}
        return {"id": "uci-9", "name": "Tour X", "race_type": "stage_race", "status": statut, "start_date": "2011-08-20",
                "end_date": "2011-09-11", "riders": {"a": ref("a"), "b": ref("b", True), "c": ref("c")},
                "stages": [{"number": 1, "date": "2011-09-10", "results": {"stage": [{"rank": 1, "rider_id": "c"}], "gc": gc_dern}},
                           {"number": 2, "date": "2011-09-11", "results": {"stage": [{"rank": 1, "rider_id": "c"}], "gc": gc_dern}}],
                "final": {"gc": final_gc} if final_gc is not None else None}
    # général d'étape sans rang 1 (déclassement) : le final désigne le vainqueur
    r = etapes_course([{"rank": 2, "rider_id": "b"}, {"rank": 3, "rider_id": "a"}], [{"rank": 1, "rider_id": "b"}, {"rank": 2, "rider_id": "a"}])
    finalize_race(r, dt.date(2011, 9, 20))
    assert r["winner"]["id"] == "b" and r["leader"]["id"] == "b" and r["best_french"]["rank"] == 1, r["winner"]
    # dernière étape listée différente du final (demi-étapes mal ordonnées) : le final l'emporte
    r = etapes_course([{"rank": 1, "rider_id": "c"}, {"rank": 2, "rider_id": "b"}], [{"rank": 1, "rider_id": "a"}, {"rank": 2, "rider_id": "b"}])
    finalize_race(r, dt.date(2011, 9, 20))
    assert r["winner"]["id"] == "a" and r["leader"]["id"] == "a" and r["best_french"]["rank"] == 2
    # final sans rang 1 : comportement historique ; sans final : général de la dernière étape ; en cours : leader seulement, winner vide
    r = etapes_course([{"rank": 1, "rider_id": "c"}], [{"rank": 2, "rider_id": "a"}])
    finalize_race(r, dt.date(2011, 9, 20))
    assert r["winner"]["id"] == "c"
    r = etapes_course([{"rank": 1, "rider_id": "c"}], None)
    finalize_race(r, dt.date(2011, 9, 20))
    assert r["winner"]["id"] == "c"
    r = etapes_course([{"rank": 1, "rider_id": "c"}], [{"rank": 1, "rider_id": "a"}], statut="in_progress")
    finalize_race(r, dt.date(2011, 9, 11))      # final présent => terminée par définition
    assert r["status"] == "finished" and r["winner"]["id"] == "a"
    r = etapes_course([{"rank": 1, "rider_id": "c"}], None)
    finalize_race(r, dt.date(2011, 9, 10))
    assert r["status"] == "in_progress" and r["winner"] is None and r["leader"]["id"] == "c"
    # révision locale : réécrit seulement les fiches fausses, idempotente
    with _tf.TemporaryDirectory() as tmp:
        dos = os.path.join(tmp, "2011")
        faux = etapes_course([{"rank": 2, "rider_id": "b"}], [{"rank": 1, "rider_id": "b"}, {"rank": 2, "rider_id": "a"}])
        faux.update({"season": 2011, "winner": None, "leader": None, "best_french": None})
        juste = etapes_course([{"rank": 1, "rider_id": "a"}], [{"rank": 1, "rider_id": "a"}])
        juste.update({"id": "uci-10", "season": 2011, "winner": {"id": "a", "name": "A"}, "leader": {"id": "a", "name": "A"}, "best_french": None})
        _dump(os.path.join(dos, "races", "uci-9.json"), compact_race(faux))
        _dump(os.path.join(dos, "races", "uci-10.json"), compact_race(juste))
        avant = open(os.path.join(dos, "races", "uci-10.json"), "rb").read()
        assert reviser_vainqueurs_saison(os.path.join(dos, "races"), dos, 2011) == 1
        assert _load(os.path.join(dos, "races", "uci-9.json"), {})["winner"]["id"] == "b"
        assert open(os.path.join(dos, "races", "uci-10.json"), "rb").read() == avant
        ix = _load(os.path.join(dos, "index.json"), {})
        assert {x["id"]: (x.get("winner") or {}).get("id") for x in ix["races"]} == {"uci-9": "b", "uci-10": "a"}
        assert reviser_vainqueurs_saison(os.path.join(dos, "races"), dos, 2011) == 0     # idempotent
        # demi-étapes mal ordonnées : ordre rétabli (a avant b), fiche réécrite une seule fois ; le final désigne le vainqueur
        dem = etapes_course([{"rank": 1, "rider_id": "c"}], [{"rank": 1, "rider_id": "a"}])
        dem["id"] = "uci-11"
        dem["stages"] = [{"number": 3, "date": "2016-03-31", "name": "Étape 3b", "results": {"gc": [{"rank": 1, "rider_id": "c"}]}},
                         {"number": 3, "date": "2016-03-31", "name": "Étape 3a", "results": {"gc": [{"rank": 1, "rider_id": "b"}]}}]
        dem.update({"season": 2011, "winner": {"id": "a"}, "leader": {"id": "a"}})
        _dump(os.path.join(dos, "races", "uci-11.json"), compact_race(dem))
        assert reviser_vainqueurs_saison(os.path.join(dos, "races"), dos, 2011) == 1
        assert [x["name"] for x in _load(os.path.join(dos, "races", "uci-11.json"), {})["stages"]] == ["Étape 3a", "Étape 3b"]
        assert reviser_vainqueurs_saison(os.path.join(dos, "races"), dos, 2011) == 0
    # 4) révision des temps d'une saison complète (uci bouchonné, dossier temporaire)
    sauve = (DATA_DIR, RACES_DIR, ARCHIVES_DIR, uci.get_race, uci.get_season_id, uci.list_competitions, uci.season_bounds)
    try:
        with _tf.TemporaryDirectory() as tmp:
            globals()["DATA_DIR"], globals()["RACES_DIR"] = tmp, os.path.join(tmp, "races")
            globals()["ARCHIVES_DIR"] = os.path.join(tmp, "archives")
            rid = "a-b-19900101"
            def fiche(cid, annee, tv, classe=True):
                ligne = {"rank": 2, "rider_id": "c-d-19910202"} if classe else {"status": "DNF", "rider_id": "c-d-19910202"}
                return {"id": f"uci-{cid}", "name": f"Course {cid}", "country": "FRA", "flag": "fr", "uci_class": "1.Pro",
                        "category": "Pro", "selection_reason": "france", "race_type": "one_day", "season": annee,
                        "start_date": f"{annee}-03-0{cid}", "end_date": f"{annee}-03-0{cid}", "_complete": True,
                        **({"_temps_v": tv} if tv is not None else {}),
                        "stages": [{"date": f"{annee}-03-0{cid}", "name": "Course",
                                    "results": {"stage": [{"rank": 1, "rider_id": rid, "time_s": 100}, ligne]}}],
                        "riders": {rid: {"id": rid, "name": "A B", "nationality": "FRA", "is_french": True}}}
            d24 = os.path.join(ARCHIVES_DIR, "2024")
            _dump(os.path.join(d24, "races", "uci-1.json"), fiche(1, 2024, 2))                 # à réviser
            _dump(os.path.join(d24, "races", "uci-2.json"), fiche(2, 2024, 2, classe=False))   # statut : rien à faire
            _dump(os.path.join(d24, "races", "uci-3.json"), fiche(3, 2024, TEMPS_VERSION))      # déjà à la version courante
            _dump(os.path.join(d24, "races", "uci-4.json"), fiche(4, 2024, None))               # sans marque, à réviser
            _dump(os.path.join(d24, "state.json"), {"complete": True, "top10_checked": {}})
            _dump(os.path.join(d24, "riders.json"), {"season": 2024, "riders": {}})
            _dump(os.path.join(d24, "ranking.json"), {"season": 2024, "ranking": [1]})
            assert [f["id"] for f in a_reviser_saison(os.path.join(d24, "races"))] == ["uci-4", "uci-1"]
            assert [f["id"] for f in a_reviser_saison(os.path.join(d24, "races"), "course 1")] == ["uci-1"]
            assert comp_depuis_fiche({"id": "uci-12", "name": "N"})["competition_id"] == 12 and comp_depuis_fiche({"id": "x"}) is None
            appels: List[int] = []
            def get_race_bouchon(comp):
                appels.append(comp["competition_id"])
                if comp["competition_id"] == 4:   # une valeur reste illisible : la fiche est marquée quand même
                    ligne = {"rank": 2, "rider_id": "c-d-19910202"}
                else:
                    ligne = {"rank": 2, "rider_id": "c-d-19910202", "time_s": 130, "gap_s": 30}
                return {"stages": [{"number": None, "date": comp["start_date"], "name": "Course",
                                    "results": {"stage": [{"rank": 1, "status": None, "bib": None, "rider_id": rid, "time_s": 100}, ligne]}}],
                        "final": None, "race_type": "one_day", "stages_total": None, "complete": True,
                        "riders": {rid: {"id": rid, "name": "A B", "nationality": "FRA", "is_french": True},
                                   "c-d-19910202": {"id": "c-d-19910202", "name": "C D", "nationality": "BEL", "is_french": False}}}
            uci.get_race = get_race_bouchon
            uci.get_season_id = uci.list_competitions = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("réseau"))
            uci.season_bounds = lambda: {}
            ref_riders = open(os.path.join(d24, "riders.json"), "rb").read()
            run_archive([2024], today=dt.date(2026, 11, 14), budget_min=0)
            assert sorted(appels) == [1, 4], appels
            f1 = _load(os.path.join(d24, "races", "uci-1.json"), {})
            assert f1["_temps_v"] == TEMPS_VERSION and f1["stages"][0]["results"]["stage"][1]["time_s"] == 130 and f1["season"] == 2024
            assert f1["category"] == "Pro" and f1["selection_reason"] == "france" and f1["_complete"] is True
            assert _load(os.path.join(d24, "races", "uci-4.json"), {})["_temps_v"] == TEMPS_VERSION   # illisible mais marquée
            assert _load(os.path.join(d24, "races", "uci-2.json"), {}).get("_temps_v") == 2           # intacte
            assert _load(os.path.join(d24, "state.json"), {})["complete"] is True
            assert open(os.path.join(d24, "riders.json"), "rb").read() == ref_riders                   # riders / ranking inchangés
            assert _load(os.path.join(d24, "ranking.json"), {}) == {"season": 2024, "ranking": [1]}
            ix = _load(os.path.join(d24, "index.json"), {})
            assert ix["complete"] is True and ix["archive"] is True and ix["season"] == 2024
            appels.clear()
            run_archive([2024], today=dt.date(2026, 11, 14), budget_min=0)                               # second appel : rien à faire
            assert appels == []
            # max_races limite les révisions
            _dump(os.path.join(d24, "races", "uci-5.json"), fiche(5, 2024, 1))
            _dump(os.path.join(d24, "races", "uci-6.json"), fiche(6, 2024, 1))
            run_archive([2024], today=dt.date(2026, 11, 14), budget_min=0, max_races=1)
            assert appels == [6], appels
            # réserve E1c : la collecte des courses s'arrête à budget - réserve, collecter_classements est quand même appelé (budget total non épuisé)
            appels.clear()
            vus_budget: List[bool] = []
            vrai_mono, horloge = time.monotonic, {"t": 0.0}
            def mono_faux():
                return horloge["t"]
            cl_bouchon = globals()["collecter_classements"]
            globals()["collecter_classements"] = lambda annees, today, ob=lambda: False: vus_budget.append(ob()) or {"ecrits": 0, "restants": 0, "interrompu": False}
            try:
                time.monotonic = mono_faux
                orig_migr = globals()["migrer_saisons_anciennes"]
                globals()["migrer_saisons_anciennes"] = lambda today: horloge.__setitem__("t", 3 * 60.0)   # 3 min écoulées : > 10 - 8, < 10
                run_archive([2024], today=dt.date(2026, 11, 14), budget_min=10, budget_classements_min=8)
            finally:
                time.monotonic = vrai_mono
                globals()["migrer_saisons_anciennes"] = orig_migr
                globals()["collecter_classements"] = cl_bouchon
            assert appels == [] and vus_budget == [False], (appels, vus_budget)      # courses restantes non collectées, classements appelés
    finally:
        globals()["DATA_DIR"], globals()["RACES_DIR"], globals()["ARCHIVES_DIR"] = sauve[:3]
        uci.get_race, uci.get_season_id, uci.list_competitions, uci.season_bounds = sauve[3:]
    # 5) relecture des codes d'équipe (TeamCode) d'un classement archivé sans la clé `team_code`
    sauve_lc = lire_classement_fin_saison
    try:
        with _tf.TemporaryDirectory() as tmp:
            d = os.path.join(tmp, "2024")
            sp = os.path.join(d, "state.json")
            ancien = {"name": "UCI World Ranking", "date": "2024-10-14", "season": 2024, "rows": [{"rank": 1, "rider": "A B", "team": "X"}]}
            _dump(os.path.join(d, "ranking.json"), ancien)
            etat = {"complete": True, "top10_checked": {}}
            _dump(sp, etat)
            assert classement_a_relire(d, etat) and not classement_a_relire(os.path.join(tmp, "absent"), etat)
            assert not classement_a_relire(d, dict(etat, team_code_relu=True))
            globals()["lire_classement_fin_saison"] = lambda annee: None          # lecture impossible : rien n'est posé, retenté
            assert relire_classement(2024, d, sp, etat) is False and "team_code_relu" not in _load(sp, {})
            neuf = dict(ancien, rows=[{"rank": 1, "rider": "A B", "team": "X", "team_code": "XXX"}])
            globals()["lire_classement_fin_saison"] = lambda annee: dict(neuf, name="Autre classement")
            assert relire_classement(2024, d, sp, etat) is False                   # autre groupe UCI : ranking.json conservé
            assert _load(os.path.join(d, "ranking.json"), {}) == ancien and _load(sp, {})["team_code_relu"] is True
            _dump(sp, etat)
            globals()["lire_classement_fin_saison"] = lambda annee: neuf
            assert relire_classement(2024, d, sp, etat) is True
            assert _load(os.path.join(d, "ranking.json"), {})["rows"][0]["team_code"] == "XXX"
            assert not classement_a_relire(d, _load(sp, {}))                       # une fois par saison
            # intégré à run_archive : saison complète, budget respecté, aucune requête de course
            sauve2 = (DATA_DIR, RACES_DIR, ARCHIVES_DIR, uci.get_race, uci.season_bounds)
            try:
                globals()["DATA_DIR"], globals()["RACES_DIR"], globals()["ARCHIVES_DIR"] = tmp, os.path.join(tmp, "races"), os.path.join(tmp, "arch")
                da = os.path.join(ARCHIVES_DIR, "2023")
                _dump(os.path.join(da, "ranking.json"), ancien)
                _dump(os.path.join(da, "state.json"), {"complete": True, "top10_checked": {}})
                _dump(os.path.join(da, "riders.json"), {"season": 2023, "riders": {}})
                appels_lc: List[int] = []
                globals()["lire_classement_fin_saison"] = lambda annee: appels_lc.append(annee) or neuf
                uci.season_bounds = lambda: {}
                run_archive([2023], today=dt.date(2026, 11, 14), budget_min=0)
                assert appels_lc == [2023] and _load(os.path.join(da, "ranking.json"), {})["rows"][0]["team_code"] == "XXX"
                assert _load(os.path.join(da, "riders.json"), {}) == {"season": 2023, "riders": {}}   # riders.json non recalculé
                run_archive([2023], today=dt.date(2026, 11, 14), budget_min=0)
                assert appels_lc == [2023]                                          # pas de seconde relecture
            finally:
                globals()["DATA_DIR"], globals()["RACES_DIR"], globals()["ARCHIVES_DIR"], uci.get_race, uci.season_bounds = sauve2
    finally:
        globals()["lire_classement_fin_saison"] = sauve_lc
    globals()["collecter_classements"] = _reel_classements
    assert _appels_cl and all(2023 in a or 2024 in a for a in _appels_cl), _appels_cl      # run_archive appelle l'historique du classement
    _tests_classements()
    _tests_classements_fin_calendrier()
    _tests_editions()
    _tests_championnats()
    _tests_ttt()
    print("[OK] collector.py : tests locaux réussis")


def _tests_ttt() -> None:
    """Chrono par équipes : la victoire est à l'équipe (fiche, index, fiches coureurs, résumé, encyclopédie, reprise)."""
    import tempfile
    import encyclopedie

    def ref(nom, equipe, nat="BEL"):
        return {"id": nom, "name": nom, "nationality": nat, "flag": "be", "is_french": nat == "FRA", "team": equipe,
                "birth_date": "2000-01-01"}

    def l(rid, rang, t=3600, gap=0):
        return {"rider_id": rid, "rank": rang, "status": None, "time_s": t, "gap_s": gap}

    riders_ = {"a": ref("a", "Équipe Une"), "b": ref("b", None, "FRA"), "c": ref("c", "France", "FRA"), "d": ref("d", None, "FRA")}
    rows = [l("a", 1), l("b", None), l("c", 2, 3610, 10), l("d", None, 3610, 10)]
    une = {"id": "uci-1", "name": "Chrono Test", "country": "BEL", "uci_class": "2.1", "category": ".1", "season": 2024,
           "race_type": "one_day", "status": "finished", "start_date": "2024-05-01", "end_date": "2024-05-01",
           "riders": riders_, "stages": [{"number": None, "name": "Course", "date": "2024-05-01", "type": "ttt",
                                          "results": {"stage": rows}}]}
    ancienne = copy.deepcopy(une)                       # fiche écrite par l'ancienne règle
    ancienne["winner"] = riders_["a"]
    ancienne["stages"][0].update(ai_summary="a s'impose", summary_source="gemini")
    finalize_race(une, dt.date(2026, 1, 1))
    assert une["winner"] == {"name": "Équipe Une", "equipe": True}, une["winner"]
    assert une["best_french"]["rider"]["name"] == "France" and une["best_french"]["rank"] == 2
    assert une["stages"][0]["french_highlights"] == []
    idx = build_index([une], 2024, [], None)
    assert idx["latest"][0]["winner"]["name"] == "Équipe Une" and idx["french_wins"] == []
    texte = agents_flash.build_fallback_summary(une, 0)
    assert texte.startswith("Chrono Test : Équipe Une remporte le contre-la-montre par équipes, en 1 h 00 min 00 s."), texte
    assert "s'impose" not in texte and "France (à 10" in texte, texte
    note = agents_flash.build_notification([(une, 0)])
    assert "victoire de l'équipe Équipe Une" in note["title"] and "Français)" not in note["message"], note
    fiches = riders.build_riders([une], None, season=2024)["riders"]
    for f in fiches.values():
        assert not f.get("results") and set(f["stats"]) == {"race_days", "races"}, f
    # équipe absente de la source, nommée par corrections_etapes.json ; jamais à la place d'un libellé existant
    avant, uci._CORR_ETAPES = uci._CORR_ETAPES, {"uci-1": {"2024-05-01": {"equipes": {"1": "Équipe Sourcée", "2": "Autre"}, "source": "s"}}}
    try:
        r = copy.deepcopy(une)
        r["riders"]["a"]["team"] = None
        assert uci.corriger_fiche(r) and not uci.corriger_fiche(r)
        finalize_race(r, dt.date(2026, 1, 1))
        assert r["winner"]["name"] == "Équipe Sourcée" and r["riders"]["c"]["team"] == "France"
    finally:
        uci._CORR_ETAPES = avant
    # indéterminable ou contradictoire : aucun vainqueur
    for equipe_b in ("Autre Équipe", None):
        r = copy.deepcopy(une)
        r["riders"]["b"]["team"] = equipe_b
        if equipe_b is None:
            r["riders"]["a"]["team"] = None
        finalize_race(r, dt.date(2026, 1, 1))
        assert r["winner"] is None, r["winner"]
        assert agents_flash.build_fallback_summary(r, 0).startswith("Chrono Test : contre-la-montre par équipes.")
    with tempfile.TemporaryDirectory() as tmp:
        rdir = os.path.join(tmp, "arch", "2024", "races")
        os.makedirs(rdir)
        os.makedirs(os.path.join(tmp, "data"))
        _dump(os.path.join(rdir, "uci-1.json"), compact_race(ancienne))
        assert corriger_dossier(rdir, dt.date(2026, 1, 1), compacter=True) == 1
        assert corriger_dossier(rdir, dt.date(2026, 1, 1), compacter=True) == 0
        neuve = _load(os.path.join(rdir, "uci-1.json"), None)
        assert neuve["winner"]["equipe"] and neuve["stages"][0]["summary_source"] == "fallback"
        reconstruire_saison_archive(os.path.join(tmp, "arch", "2024"), 2024)
        sortie = os.path.join(tmp, "entites")
        encyclopedie.construire(os.path.join(tmp, "arch"), os.path.join(tmp, "data"), sortie, verbose=False)
        eq = _load(os.path.join(sortie, "equipes", "2024.json"), None)
        e = next(v for v in eq.values() if v.get("name") == "Équipe Une") if "equipes" not in eq else eq["equipes"]
        assert e["totaux"]["wins"] == 1 and "rider_id" not in e["victoires"][0], e
        ep = next(iter(_load(os.path.join(sortie, "courses", "c.json"), None).values()))
        assert ep["editions"][0]["podium"][0] == {"rank": 1, "name": "Équipe Une", "equipe": True}, ep["editions"][0]
        assert ep["records"]["victoires_par_coureur"] == []


def _tests_championnats() -> None:
    """Championnat réuni par DataRide (réponses simulées) : une fiche par épreuve hommes élite, ancienne fiche féminine
    reprise une fois, retirée si la compétition n'a aucune épreuve hommes."""
    import tempfile

    def race(i, cat, typ):
        return {"Id": i, "CategoryCode": cat, "RaceTypeCode": typ, "RaceCode": "F", "RaceName": cat,
                "StartDate": "/Date(1727697600000)/"}

    def ligne(prenom, nom, rang, temps):
        return {"DisplayName": f"{nom.upper()} {prenom}", "IndividualDisplayName": f"{nom.upper()} {prenom}",
                "FirstName": prenom, "LastName": nom, "NationName": "BEL", "NationFullName": "Belgium",
                "Rank": rang, "SortOrder": rang, "ResultValue": temps, "BirthDate": "/Date(946684800000)/"}

    vainqueurs = {2: ("Remco", "Evenepoel"), 3: ("Femme", "Deux"), 4: ("Tadej", "Pogacar")}

    def faux_post(chemin, form, nom=""):
        d = dict(form) if not isinstance(form, str) else {}
        if "Races" in chemin:
            lignes = [race(3, "Women Elite", "IRR"), race(2, "Men Elite", "ITT"), race(4, "Men Elite", "IRR")]
            if d.get("competitionId") == 6:
                lignes = [race(3, "Women Elite", "IRR")]
            return {"data": lignes, "total": len(lignes)}
        if "Events" in chemin:
            return [{"EventId": int(d["raceId"]), "EventName": "Stage Classification"}]
        eid = int(d.get("eventId") or 0)
        return {"data": [ligne(*vainqueurs[eid], 1, "1:00:00")], "total": 1}

    vrai_post = uci._post
    uci._post = faux_post
    try:
        with tempfile.TemporaryDirectory() as tmp:
            rdir = os.path.join(tmp, "races")
            os.makedirs(rdir)
            ancienne = {"id": "uci-5", "name": "World Championships", "uci_class": "CM", "country": "CHE",
                        "category": "Champ.", "selection_reason": "championnat", "start_date": "2024-09-29",
                        "end_date": "2024-09-29", "race_type": "one_day", "season": 2024, "stages": []}
            _dump(os.path.join(rdir, "uci-5.json"), ancienne)
            _dump(os.path.join(rdir, "uci-6.json"), dict(ancienne, id="uci-6"))
            a_faire = championnats_a_reprendre(rdir)
            assert [r["id"] for r in a_faire] == ["uci-5", "uci-6"], a_faire
            for r in a_faire:
                assert _championnat_en_archive(comp_depuis_fiche(r), "Champ.", "championnat", 2024, rdir, dt.date(2026, 1, 1))
            assert sorted(os.listdir(rdir)) == ["uci-5-clm.json", "uci-5.json"], os.listdir(rdir)
            route, clm = (_load(os.path.join(rdir, f), None) for f in ("uci-5.json", "uci-5-clm.json"))
            assert route["name"] == "Championnats du monde · course en ligne" and route["winner"]["name"] == "Tadej Pogacar", route
            assert clm["name"] == "Championnats du monde · contre-la-montre" and clm["winner"]["name"] == "Remco Evenepoel", clm
            assert route["source_name"] == "World Championships" and comp_depuis_fiche(clm)["competition_id"] == 5
            assert cle_edition(route["name"], "CHE") != cle_edition(clm["name"], "CHE")
            assert championnats_a_reprendre(rdir) == []          # une seule fois
    finally:
        uci._post = vrai_post


if __name__ == "__main__":
    if "--test" in sys.argv:
        _tests()
    else:
        print("usage : python collector.py --test (le collecteur se lance via run_pipeline.py)")
