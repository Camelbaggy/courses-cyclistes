#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
`data/evenements.json` : les faits du cyclisme prêts à notifier (serveur de notifications de l'appli, serveur-notifs/src/velo.js de
coupes-europe). Tout est calculé ici depuis les fiches publiées ; le serveur filtre et assemble, il ne compose aucun fait.

  courses : courses autour d'aujourd'hui (de J-3 à J+8) et leur dernier résultat ;
  alertes : une par course et par étape disputée, gardée 48 h après le premier passage qui la publie (`vu`) ;
            `profils` = réglages « Français » qui la retiennent (essentiel, francais, passionne), `tags` = catégories,
            `fin` = résultat final, `c` = {rider_id: rôles} (victoire, podium, general, maillot, final, abandon), `n` = noms des
            abandons non français.
La mémoire `data/evenements_vus.json` évite toute nouvelle alerte quand l'UCI corrige plus tard ; premier passage : rien n'est annoncé.

Essais sans réseau : `python evenements.py --test`.
"""

from __future__ import annotations

import argparse
import datetime as dt
import glob
import json
import os
import sys
from typing import Any, Dict, List, Optional

import collector
import netutil
import uci

DATA_DIR = "data"
BASE_PAGE = "https://camelbaggy.github.io/courses-cyclistes/"
VERSION = 1
RECENT_JOURS = 2                 # un résultat plus vieux n'est jamais annoncé (rattrapage)
DUREE_ALERTE_H = 48
MEMOIRE_JOURS = 15
AVANT_JOURS, APRES_JOURS = 3, 8  # fenêtre de la section `courses`
HEURE_RAPPEL_UTC = 17            # veille d'une grande course : 18 h ou 19 h à Paris
TAILLE_MAX = 600_000             # plafond lu par le serveur

GRANDS_TOURS = {"tour de france", "giro d italia", "la vuelta ciclista a espana"}
MONUMENTS = ("milano sanremo", "ronde van vlaanderen", "paris roubaix", "liege bastogne liege", "il lombardia")
CHAMPIONNATS_MAJEURS = ("championnats du monde", "championnats d europe", "championnats de france")
MAILLOTS = (("points", "du classement par points"), ("mountain", "du classement de la montagne"), ("youth", "du classement des jeunes"))
ABANDONS = {"DNF": "Abandon", "DNS": "Non-partant", "OTL": "Hors délai"}


def _norme(nom: Optional[str]) -> str:
    return " ".join("".join(c if c.isalnum() else " " for c in netutil.normalize(nom or "")).split())


def _majeur(nom: str) -> bool:
    return nom.startswith(CHAMPIONNATS_MAJEURS)


def tags_course(nom: Optional[str], cat: Optional[str]) -> List[str]:
    n = _norme(nom)
    tags = []
    if n in GRANDS_TOURS:
        tags.append("grand_tour")
    if n.startswith(MONUMENTS) and cat == "WT" and "femmes" not in n:
        tags.append("monument")
    if cat == "Champ.":
        tags.append("championnat")
    if cat in ("WT", "Pro", "FDJ"):
        tags.append(cat.lower())
    return tags


def cle_course(nom: Optional[str], pays: Optional[str], alias: Dict[str, str]) -> Optional[str]:
    k = collector.cle_edition(nom, pays)
    return alias.get(k, k)


def _ordre(n: int) -> str:
    return "1er" if n == 1 else f"{n}e"


def _nom(ref: Optional[Dict], pays: bool = False) -> str:
    if not ref or not ref.get("name"):
        return ""
    return f"{ref['name']} ({ref['nationality']})" if pays and ref.get("nationality") else ref["name"]


def _ref(race: Dict, row: Dict) -> Optional[Dict]:
    return (race.get("riders") or {}).get(row.get("rider_id"))


def _podium(race: Dict, rows: List[Dict]) -> List[tuple]:
    """[(rang, id, fiche)] des rangs 1 à 3 d'un classement individuel."""
    top = sorted((r for r in rows or [] if r.get("rank") in (1, 2, 3)), key=lambda r: r["rank"])
    return [(r["rank"], r["rider_id"], _ref(race, r)) for r in top if _nom(_ref(race, r))]


def _texte_podium(podium: List[tuple]) -> str:
    return " · ".join(f"{rg}. {_nom(ref, pays=True)}" for rg, _, ref in podium)


def _leader(rows: List[Dict]) -> Optional[str]:
    return next((r.get("rider_id") for r in rows or [] if r.get("rank") == 1), None)


def alerte_etape(race: Dict, idx: int, alias: Dict[str, str], aujourdhui: dt.date) -> Optional[Dict]:
    """Alerte (sans `vu`) de l'étape `idx` d'une fiche, ou None : étape annulée, sans vainqueur, ou dernière étape sans général."""
    etapes = race.get("stages") or []
    st = etapes[idx]
    multi = race.get("race_type") == "stage_race"
    date = st.get("date") or (None if multi else race.get("start_date"))
    if st.get("cancelled") or not collector._date(date):
        return None
    res = st.get("results") or {}
    rows = res.get("stage") or ([] if multi else (race.get("final") or {}).get("stage") or [])
    ttt = uci.est_ttt(st)
    vainqueur = collector._vainqueur_classement(race, st, rows)
    if not vainqueur or not _nom(vainqueur):
        return None
    riders = race.get("riders") or {}
    francais = lambda rid: bool((riders.get(rid) or {}).get("is_french"))
    cat, nom = race.get("category"), race.get("name") or ""
    finie = race.get("status") == "finished"
    dernier = multi and idx == collector._derniere_disputee(race) and (finie or date >= (race.get("end_date") or "9999"))
    final_rows: List[Dict] = []
    if dernier:
        final_rows = collector._gc_vainqueur(race, finie)
        if not _leader(final_rows) and not finie:
            return None                          # général final pas encore publié : attendre (une seule alerte par jour)
    roles: Dict[str, List[str]] = {}

    def role(rid: str, r: str) -> None:
        if rid in riders and r not in roles.setdefault(rid, []):
            roles[rid].append(r)

    faits: List[Dict] = []

    def fait(t: str, texte: str, ids: List[str] = (), inclus: bool = False) -> None:
        f: Dict[str, Any] = {"t": t, "texte": texte}
        if ids:
            f["coureurs"] = list(ids)
        if inclus:
            f["r"] = 1                           # déjà dans le texte d'un fait précédent
        faits.append(f)

    bf = None if ttt else collector._best_french_row(race, rows)
    best = bf["rank"] if bf else None
    gc = [] if not multi else collector._gc_after(race, idx)
    avant = next((etapes[i] for i in range(idx - 1, -1, -1) if not etapes[i].get("cancelled")), None)
    avant_res = (avant or {}).get("results") or {}
    tete = _leader(final_rows if dernier else gc)
    prise_gc = bool(multi and tete and francais(tete) and tete != _leader(avant_res.get("gc")))

    # résultat du jour
    podium = [] if ttt else _podium(race, rows)
    if ttt:
        fait("resultat", f"1. {vainqueur['name']}")
    elif not multi:
        fait("resultat", _texte_podium(podium), [rid for _, rid, _ in podium])
    else:
        texte = f"1. {_nom(vainqueur, pays=True)}"
        if tete and not dernier and not prise_gc and _nom(riders.get(tete)):
            texte += f". Général : {riders[tete]['name']}"
        fait("resultat", texte, [rid for rg, rid, _ in podium if rg == 1])
    for rg, rid, ref in podium:
        role(rid, "podium")
        if rg == 1:
            role(rid, "victoire")
        dans = not multi or rg == 1
        if francais(rid):
            if rg == 1:
                fait("victoire_fr", f"1. {_nom(ref, pays=True)}", [rid], True)
            else:
                fait("podium_fr", f"{ref['name']} {_ordre(rg)}", [rid], dans)

    # général, classement final, maillots
    pod_final: List[tuple] = []
    vict_fin = False
    if dernier:
        pod_final = _podium(race, final_rows)
        if pod_final:
            fait("final", "Classement final : " + _texte_podium(pod_final), [rid for _, rid, _ in pod_final])
            for rg, rid, _ in pod_final:
                role(rid, "final")
                if rg == 1:
                    role(rid, "victoire")
                    role(rid, "general")
                    vict_fin = francais(rid)
                else:
                    role(rid, "podium")
                if francais(rid):
                    fait("general_fr", f"{riders[rid]['name']} {_ordre(rg)} au général", [rid], True)
    elif multi and tete and _nom(riders.get(tete)) and tete != _leader(avant_res.get("gc")):
        role(tete, "general")
        if prise_gc:
            fait("general_fr", f"{riders[tete]['name']} prend la tête du général", [tete])
    prise_maillot = False
    if multi:
        pris: Dict[str, List[str]] = {}
        for cle, libelle in MAILLOTS:
            porteur = _leader(res.get(cle))
            if porteur and _nom(riders.get(porteur)) and porteur != _leader(avant_res.get(cle)):
                role(porteur, "maillot")
                if francais(porteur) and not dernier:
                    prise_maillot = True
                    pris.setdefault(porteur, []).append(libelle)
        for porteur, l in pris.items():
            liste = l[0] if len(l) == 1 else ", ".join(l[:-1]) + " et " + l[-1]
            fait("maillot_fr", f"{riders[porteur]['name']} prend la tête {liste}", [porteur])

    bf_fiche = riders.get(bf["rider_id"]) if bf else None
    if _nom(bf_fiche) and best > 3:              # 1er à 3e : déjà dit par victoire_fr / podium_fr
        fait("meilleur_francais", f"Meilleur Français : {bf_fiche['name']} ({_ordre(best)})", [bf["rider_id"]])

    # abandons (statuts publiés par l'étape)
    noms: Dict[str, str] = {}
    partis: Dict[str, List[str]] = {}
    for r in rows:
        rid, code = r.get("rider_id"), r.get("status")
        if code in ABANDONS and _nom(riders.get(rid)) and not ttt:
            role(rid, "abandon")
            if francais(rid):
                partis.setdefault(ABANDONS[code], []).append(rid)
            else:
                noms[rid] = riders[rid]["name"]
    for libelle, ids in partis.items():
        liste = ", ".join(riders[i]["name"] for i in ids[:3]) + (f" et {len(ids) - 3} autres" if len(ids) > 3 else "")
        fait("abandon_fr", f"{libelle} : {liste}", ids)

    norme = _norme(nom)
    tags = tags_course(nom, cat)
    majeur = cat == "Champ." and _majeur(norme)
    gros = cat in ("WT", "Pro", "FDJ") or majeur
    pod_fin = dernier and any(francais(rid) for _, rid, _ in pod_final)
    essentiel = (gros and (best == 1 or vict_fin)) or ("grand_tour" in tags and dernier) or "monument" in tags or majeur \
        or (cat == "WT" and (prise_gc or pod_fin))
    lesfrancais = essentiel or (gros and best is not None and best <= 3) or best == 1 or norme == "tour de france" \
        or (gros and prise_gc) or (cat == "WT" and prise_maillot) or (gros and pod_fin)
    passionne = lesfrancais or cat == "WT" or (cat in ("Pro", "FDJ") and (dernier or not multi)) \
        or (best is not None and best <= 3) or pod_fin
    profils = [p for p, ok in (("essentiel", essentiel), ("francais", lesfrancais), ("passionne", passionne)) if ok]

    ref_st = uci.ref_etape(st) if multi else "F"
    titre = nom
    if multi:
        libelle = st.get("name") or (f"Étape {st['number']}" if st.get("number") else "Prologue")
        titre = f"{nom} · {libelle[0].lower() + libelle[1:]}"
    a: Dict[str, Any] = {"id": f"{race['id']}:{ref_st}", "d": date, "k": cle_course(nom, race.get("country"), alias), "cat": cat,
                         "tags": tags, "profils": profils, "titre": titre, "faits": faits,
                         "lien": f"?velo=course/{race['id']}" + (f"/{ref_st}" if multi else "")}
    if dernier or not multi:
        a["fin"] = 1
    if roles:
        a["c"] = roles
    if noms:
        a["n"] = noms
    return a


def alerte_rappel(meta: Dict, rid: str, alias: Dict[str, str], maintenant: dt.datetime) -> Optional[Dict]:
    """Veille d'une grande course (grand tour, monument, championnat majeur) : la date seule, jamais d'heure."""
    debut = collector._date(meta.get("d"))
    if not debut or maintenant.hour < HEURE_RAPPEL_UTC or debut != maintenant.date() + dt.timedelta(days=1):
        return None
    tags = tags_course(meta.get("n"), meta.get("cat"))
    if not ({"grand_tour", "monument"} & set(tags) or (meta.get("cat") == "Champ." and _majeur(_norme(meta.get("n"))))):
        return None
    jour = "1er" if debut.day == 1 else str(debut.day)
    return {"id": f"{rid}:rappel", "d": meta["d"], "k": cle_course(meta.get("n"), meta.get("p"), alias), "cat": meta.get("cat"),
            "tags": tags, "profils": [], "titre": meta["n"],
            "faits": [{"t": "rappel", "texte": f"Départ le {jour} {MOIS[debut.month - 1]}"}]}


MOIS = ("janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août", "septembre", "octobre", "novembre", "décembre")


def _personne(ref: Optional[Dict], rang: Optional[int] = None) -> Optional[Dict]:
    """{id, n, nat, eq, fr, rang} d'une entrée du calendrier par jour (collector._coureur_jour)."""
    if not ref:
        return None
    return collector._plein({"id": ref.get("id"), "n": ref.get("n"), "nat": ref.get("f"), "eq": ref.get("eq"),
                             "fr": True if ref.get("fr") else None, "rang": rang, "equipe": ref.get("equipe")})


# Nom du maillot de leader des grands tours ; ailleurs « Général ».
MAILLOT_LEADER = {"tour de france": "Jaune", "giro d italia": "Rose", "la vuelta ciclista a espana": "Rouge"}
PCM_IMAGE = "https://pcmmod.com/img/backup_graph_element/{}.png"
RANGS_PUBLIES = 20               # rangs publiés pour les coureurs favoris : les 20 premiers et tous les Français


class Maillots:
    """Adresse du maillot d'une équipe ou d'une sélection, d'après les tables publiées (mêmes règles que la page : table manuelle, code UCI de la
    saison, nom exact ; PCM Mod puis WorldDB). Rien de deviné : plusieurs candidats ou aucun = pas de maillot."""

    def __init__(self, racine: str = None, data_dir: str = DATA_DIR):
        self.racine = os.path.join(racine or collector.RACINE, "maillots")
        self.codes: Dict[str, set] = {}
        for f in sorted(glob.glob(os.path.join(data_dir, "ranking*.json"))):
            for r in (collector._load(f, {}) or {}).get("rows") or []:
                if r.get("team") and r.get("team_code"):
                    self.codes.setdefault(netutil.slugify(r["team"]), set()).add(r["team_code"])
        self._lu: Dict[str, Any] = {}

    def _fichier(self, rel: str) -> Any:
        if rel not in self._lu:
            self._lu[rel] = collector._load(os.path.join(self.racine, rel), None)
        return self._lu[rel]

    def equipe(self, nom: Optional[str], saison: int) -> Optional[str]:
        if not nom:
            return None
        slug = netutil.slugify(nom)
        liste = self._fichier(f"pcmmod/{saison}.json") or []
        manuel = (self._fichier("pcmmod/manuel.json") or {}).get(f"{slug}-{saison}")
        codes = self.codes.get(slug, set())
        if manuel:
            n, code = manuel if isinstance(manuel, list) else (manuel, None)
            choix = [x for x in liste if x[0] == n and (not code or x[1] == code)]
        else:
            choix = [x for x in liste if x[1] in codes]
            if len(choix) > 1:
                choix = [x for x in choix if x[2] == slug]
            if not choix and not any(x[1] in codes for x in liste):
                choix = [x for x in liste if x[2] == slug]
        if len(choix) == 1:
            return PCM_IMAGE.format(choix[0][3])
        worlddb = (self._fichier("index.json") or {}).get("equipes") or {}
        for code, e in worlddb.items():
            if e.get("slug") == slug and (not codes or code in codes):
                return f"{BASE_PAGE}maillots/equipes/{code}.webp"
        return None

    def nation(self, drapeau: Optional[str]) -> Optional[str]:
        choix = [x for x in self._fichier("pcmmod/nations.json") or [] if x[1] == drapeau]
        return PCM_IMAGE.format(choix[0][2]) if len(choix) == 1 else None


def nom_court(nom: str, rider_id: Optional[str]) -> str:
    """Nom de famille d'après l'identifiant UCI (« nom-prenom-AAAAMMJJ ») ; sans correspondance exacte, le nom complet."""
    mots = (nom or "").split()
    base = (rider_id or "").rsplit("-", 1)[0]
    for k in range(1, len(mots)):
        if netutil.slugify(" ".join(mots[k:] + mots[:k])) == base:
            return " ".join(mots[k:])
    return nom


def _coureur_course(race: Dict, ref: Optional[Dict], maillots: Optional[Maillots], rang: Optional[int] = None) -> Optional[Dict]:
    """Personne d'une ligne de widget : _personne + nom court (`c`) et maillot (`m`). `ref` = entrée du calendrier par jour."""
    p = _personne(ref, rang)
    if not p:
        return None
    if not p.get("equipe"):
        p["c"] = nom_court(p["n"], p.get("id"))
    if maillots and race:
        saison = (collector._date(race.get("start_date")) or dt.date.today()).year
        if p.get("equipe"):
            m = maillots.equipe(p["n"], saison)
        else:
            equipe = ((race.get("riders") or {}).get(p.get("id")) or {}).get("team")
            m = maillots.equipe(equipe, saison)
            # championnat entre sélections : tenue nationale (les championnats nationaux se courent sous les maillots des équipes)
            n = _norme(race.get("name"))
            if not m and race.get("category") == "Champ." and n.startswith(("championnats du monde", "championnats d europe", "jeux olympiques")):
                m = maillots.nation(p.get("nat"))
        if m:
            p["m"] = m
    return p


def _rangs(rows: List[Dict], riders: Dict) -> Dict[str, int]:
    return {r["rider_id"]: r["rank"] for r in rows or [] if r.get("rider_id") and isinstance(r.get("rank"), int)
            and (r["rank"] <= RANGS_PUBLIES or (riders.get(r["rider_id"]) or {}).get("is_french"))}


def detail_course(race: Dict, etape: Optional[str], maillots: Optional[Maillots]) -> Dict:
    """Compléments d'une course d'après sa fiche : rangs de la dernière étape courue (`rg`), classement final d'une course par étapes finie
    (`fin`), podium d'un championnat."""
    riders = race.get("riders") or {}
    multi = race.get("race_type") == "stage_race"
    st = next((s for s in race.get("stages") or [] if multi and uci.ref_etape(s) == etape), None) if multi \
        else next(iter(race.get("stages") or []), None)
    res = (st or {}).get("results") or {}
    rows = res.get("stage") or ([] if multi else (race.get("final") or {}).get("stage") or [])
    sortie: Dict[str, Any] = {}
    jour = lambda row: {"id": row["rider_id"], "n": (riders.get(row["rider_id"]) or {}).get("name"),
                        "f": (riders.get(row["rider_id"]) or {}).get("flag"),
                        "fr": 1 if (riders.get(row["rider_id"]) or {}).get("is_french") else None}
    if st is not None and not uci.est_ttt(st):
        sortie["rg"] = _rangs(rows, riders)
        if race.get("category") == "Champ." and not multi:
            pod = [_coureur_course(race, jour({"rider_id": rid}), maillots, rg) for rg, rid, _ in _podium(race, rows)]
            sortie["podium"] = [p for p in pod if p]
    if multi and race.get("status") == "finished" and st is not None and \
            etape == uci.ref_etape(race["stages"][collector._derniere_disputee(race)]):
        gc = collector._gc_vainqueur(race, True)
        v = next((r for r in gc if r.get("rank") == 1 and r.get("rider_id") in riders), None)
        fr = min((r for r in gc if isinstance(r.get("rank"), int) and (riders.get(r.get("rider_id")) or {}).get("is_french")),
                 key=lambda r: r["rank"], default=None)
        if v:
            fin = {"v": _coureur_course(race, jour(v), maillots, 1),
                   "mfr": _coureur_course(race, jour(fr), maillots, fr["rank"]) if fr else None, "rg": _rangs(gc, riders)}
            sortie["fin"] = {x: y for x, y in fin.items() if y}
    return {x: y for x, y in sortie.items() if y}


def courses_fenetre(fiches: List[Dict], a_venir: List[Dict], alias: Dict[str, str], aujourdhui: dt.date,
                    maillots: Optional[Maillots] = None) -> List[Dict]:
    """Section `courses` : calendrier par jour (collector.construire_jours) de J-3 à J+8, une entrée par course."""
    du = (aujourdhui - dt.timedelta(days=AVANT_JOURS)).isoformat()
    au = (aujourdhui + dt.timedelta(days=APRES_JOURS)).isoformat()
    iso = aujourdhui.isoformat()
    metas: Dict[str, Dict] = {}
    jours: Dict[str, List[tuple]] = {}
    par_id = {r.get("id"): r for r in fiches}
    for annee in range(int(du[:4]), int(au[:4]) + 1):
        doc = collector.construire_jours(annee, fiches, a_venir, aujourdhui)
        metas.update(doc["courses"])
        for date, entrees in doc["jours"].items():
            if du <= date <= au:
                for e in entrees:
                    jours.setdefault(e["r"], []).append((date, e))
    sortie = []
    for rid, lot in jours.items():
        m = metas[rid]
        lot.sort(key=lambda x: (x[0], x[1].get("s") or ""))
        finis = [x for x in lot if x[1].get("st") == "fini" and x[0] <= iso]
        date, e = finis[-1] if finis else next((x for x in lot if x[0] >= iso and x[1].get("st") != "annule"), lot[-1])
        etat = "F" if (m.get("a") or date) < iso or (finis and finis[-1][0] >= (m.get("a") or finis[-1][0])) \
            else "A" if (m.get("d") or date) > iso or m.get("av") else "E"
        c: Dict[str, Any] = {"k": cle_course(m.get("n"), m.get("p"), alias), "id": None if m.get("av") else rid, "n": m.get("n"),
                             "cat": m.get("cat"), "classe": m.get("cl"), "pays": m.get("f"), "du": m.get("d"), "au": m.get("a"),
                             "type": "etapes" if m.get("e") else "jour", "s": etat}
        fiche = par_id.get(rid) or {}
        tags = tags_course(m.get("n"), m.get("cat"))
        if tags:
            c["tags"] = tags
        if _norme(m.get("n")) in MAILLOT_LEADER:
            c["maillot_leader"] = MAILLOT_LEADER[_norme(m.get("n"))]
        # total d'étapes : publié par la fiche, sinon connu seulement une fois la course finie (plus grand numéro d'étape) ; jamais deviné en cours
        total = fiche.get("stages_total") or (fiche.get("status") == "finished" and
                                              max((st.get("number") or 0 for st in fiche.get("stages") or []), default=0))
        if m.get("e") and total:
            c["etapes"] = total
        c["jours"] = sorted({d for d, x in lot if x.get("st") != "annule"})   # jours de course de la fenêtre
        if e.get("s"):
            c["etape"] = collector._plein({"n": e["s"], "d": date, "type": e.get("t"), "depart": e.get("de"), "arrivee": e.get("vers")})
        if finis:
            c["dv"] = date                                                    # jour du dernier résultat
            c["v"] = _coureur_course(fiche, e.get("v"), maillots)
            c["gc"] = _coureur_course(fiche, e.get("lg"), maillots)
            c["mfr"] = _coureur_course(fiche, e.get("fr"), maillots, (e.get("fr") or {}).get("rg"))
            c.update(detail_course(fiche, e.get("s"), maillots))
        sortie.append({x: y for x, y in c.items() if y not in (None, "")})
    return sorted(sortie, key=lambda c: (c.get("du") or "", c["n"], c.get("id") or ""))


def construire(fiches: List[Dict], a_venir: List[Dict], memoire: Optional[Dict], maintenant: dt.datetime,
               alias: Optional[Dict[str, str]] = None, muet: bool = False, maillots: Optional[Maillots] = None) -> tuple:
    """(document, mémoire). Pure. `memoire` None = premier passage : tout est noté comme vu, rien n'est annoncé."""
    alias = alias or {}
    premier = memoire is None
    vus = dict((memoire or {}).get("vus") or {})
    aujourdhui = maintenant.date()
    iso = maintenant.strftime("%Y-%m-%dT%H:%M:%SZ")
    limite = (maintenant - dt.timedelta(hours=DUREE_ALERTE_H)).strftime("%Y-%m-%dT%H:%M:%SZ")
    depuis = (aujourdhui - dt.timedelta(days=RECENT_JOURS)).isoformat()

    candidats: List[Dict] = []
    for race in fiches:
        for idx, st in enumerate(race.get("stages") or []):
            date = st.get("date") or race.get("start_date") or ""
            if depuis <= date <= aujourdhui.isoformat():
                a = alerte_etape(race, idx, alias, aujourdhui)
                if a:
                    candidats.append(a)
    courses = courses_fenetre(fiches, a_venir, alias, aujourdhui, maillots)
    for c in courses:
        rid = c.get("id") or f"av-{netutil.slugify(c['n'])}-{c.get('du')}"
        a = alerte_rappel({"n": c["n"], "d": c.get("du"), "cat": c.get("cat"), "p": c["k"].rsplit("|", 1)[-1] if c.get("k") else None},
                          rid, alias, maintenant)
        if a:
            a["k"] = c.get("k")
            candidats.append(a)

    alertes = []
    for a in candidats:
        connu = vus.get(a["id"])
        if connu is None:
            connu = vus[a["id"]] = {"vu": None if premier or muet else iso, "d": a["d"]}
        if connu.get("vu") and connu["vu"] > limite:
            alertes.append({"id": a["id"], "vu": connu["vu"], **{k: v for k, v in a.items() if k != "id" and v is not None}})
    garde = (aujourdhui - dt.timedelta(days=MEMOIRE_JOURS)).isoformat()
    vus = {k: v for k, v in sorted(vus.items()) if (v.get("d") or "") >= garde}
    doc = {"version": VERSION, "sport": "cyclisme", "genere": iso, "base": BASE_PAGE, "courses": courses,
           "alertes": sorted(alertes, key=lambda a: (a["vu"], a["id"]))}
    return doc, {"version": VERSION, "vus": vus}


def ecrire(data_dir: str = DATA_DIR, maintenant: Optional[dt.datetime] = None, muet: bool = False) -> bool:
    """Écrit `evenements.json` (seulement si le contenu change) et la mémoire des alertes vues. Vrai si le fichier a changé."""
    maintenant = maintenant or dt.datetime.now(dt.timezone.utc)
    fiches = [r for r in (collector._load(f, None) for f in sorted(glob.glob(os.path.join(data_dir, "races", "*.json")))) if r]
    index = collector._load(os.path.join(data_dir, "index.json"), {}) or {}
    a_venir = list(index.get("upcoming") or [])
    for f in sorted(glob.glob(os.path.join(data_dir, "index-*.json"))):
        a_venir += [u for u in (collector._load(f, {}) or {}).get("upcoming") or [] if u not in a_venir]
    chemin_vus = os.path.join(data_dir, "evenements_vus.json")
    alias = collector.charger_alias(os.path.join(collector.RACINE, "alias_courses.json"))
    doc, memoire = construire(fiches, a_venir, collector._load(chemin_vus, None), maintenant, alias, muet,
                             Maillots(data_dir=data_dir))
    taille = len(json.dumps(doc, ensure_ascii=False).encode("utf-8"))
    if taille > TAILLE_MAX:
        print(f"[WARN] evenements.json : {taille} octets, au-delà des {TAILLE_MAX} lus par le serveur")
    collector._dump_if_changed(chemin_vus, memoire, ignore=())
    change = collector._dump_if_changed(os.path.join(data_dir, "evenements.json"), doc, ignore=("genere",))
    print(f"[EVENEMENTS] {len(doc['courses'])} course(s), {len(doc['alertes'])} alerte(s), {taille // 1024} Ko")
    return change


# --------------------------------------------------------------------------- essais

def _tests() -> None:
    import tempfile
    qui = lambda i, n, nat="FRA": {"id": i, "name": n, "nationality": nat, "flag": nat[:2].lower(), "is_french": nat == "FRA", "team": "Eq"}
    riders = {r["id"]: r for r in (qui("a", "Paul Essai"), qui("b", "Bob Autre", "NED"), qui("c", "Carl Trois", "DEN"), qui("d", "Denis Quatre"))}
    L = lambda i, rang, statut=None: {"rider_id": i, "rank": rang, "status": statut}

    def etape(n, date, ordre, gc=None, mont=None, **plus):
        res = {"stage": [L(i, k + 1) for k, i in enumerate(ordre)], "gc": [L(i, k + 1) for k, i in enumerate(gc or [])],
               "mountain": [L(i, k + 1) for k, i in enumerate(mont or [])]}
        return {"number": n, "name": f"Étape {n}", "date": date, "type": "road", "results": res, **plus}

    tour = {"id": "uci-1", "name": "Tour de France", "country": "FRA", "category": "WT", "uci_class": "2.UWT", "race_type": "stage_race",
            "status": "in_progress", "start_date": "2027-07-03", "end_date": "2027-07-05", "riders": riders,
            "stages": [etape(1, "2027-07-03", "bac", gc="bac", mont="b"),
                       etape(2, "2027-07-04", "abc", gc="abc", mont="a")]}
    t = lambda j, h=18: dt.datetime(2027, 7, j, h, tzinfo=dt.timezone.utc)

    # premier passage : rien n'est annoncé
    doc, mem = construire([tour], [], None, t(3))
    assert doc["alertes"] == [] and mem["vus"]["uci-1:1"]["vu"] is None and doc["courses"][0]["s"] == "E"
    doc, mem = construire([tour], [], mem, t(4))
    assert [a["id"] for a in doc["alertes"]] == ["uci-1:2"]
    a = doc["alertes"][0]
    assert a["vu"] == "2027-07-04T18:00:00Z" and a["titre"] == "Tour de France · étape 2" and a["k"] == "tour de france|FRA"
    assert [f["t"] for f in a["faits"]] == ["resultat", "victoire_fr", "podium_fr", "general_fr", "maillot_fr"] or \
        [f["t"] for f in a["faits"]] == ["resultat", "victoire_fr", "general_fr", "maillot_fr"], a["faits"]
    assert a["faits"][0]["texte"] == "1. Paul Essai (FRA)"
    assert a["profils"] == ["essentiel", "francais", "passionne"] and "fin" not in a and a["c"]["a"][:2] == ["podium", "victoire"]
    assert "Paul Essai prend la tête du classement de la montagne" in [f["texte"] for f in a["faits"]]
    # correction tardive : même identifiant, même `vu`, pas de nouvelle alerte ; au-delà de 48 h elle disparaît
    tour["stages"][1]["results"]["stage"] = [L("b", 1), L("a", 2)]
    doc, mem = construire([tour], [], mem, t(4, 20))
    assert [(x["id"], x["vu"]) for x in doc["alertes"]] == [("uci-1:2", "2027-07-04T18:00:00Z")]
    assert construire([tour], [], mem, t(7, 19))[0]["alertes"] == []

    # dernier jour : sans général final, on attend ; puis final ; abandon
    tour["stages"].append(etape(3, "2027-07-05", "cb"))
    tour["stages"][2]["results"]["stage"].append(L("d", None, "DNF"))
    doc, mem = construire([tour], [], mem, t(5))
    assert "uci-1:3" not in mem["vus"]
    tour["final"] = {"gc": [L("a", 1), L("b", 2), L("c", 3)]}
    tour["status"] = "finished"
    doc, mem = construire([tour], [], mem, t(5, 19))
    a = next(x for x in doc["alertes"] if x["id"] == "uci-1:3")
    assert a["fin"] == 1 and "Classement final : 1. Paul Essai (FRA)" in [f["texte"] for f in a["faits"] if f["t"] == "final"][0]
    assert [f["texte"] for f in a["faits"] if f["t"] == "abandon_fr"] == ["Abandon : Denis Quatre"] and "essentiel" in a["profils"]
    assert doc["courses"][0]["s"] == "F"

    # course d'un jour, contre-la-montre par équipes, étape annulée, muet
    jour = {"id": "uci-2", "name": "Paris-Roubaix", "country": "FRA", "category": "WT", "race_type": "one_day", "status": "finished",
            "start_date": "2027-07-05", "end_date": "2027-07-05", "riders": riders, "final": None,
            "stages": [etape(None, "2027-07-05", "bcad")]}
    b = alerte_etape(jour, 0, {}, t(5).date())
    assert b["id"] == "uci-2:F" and b["lien"] == "?velo=course/uci-2" and b["fin"] == 1 and b["tags"] == ["monument", "wt"]
    assert b["faits"][0]["texte"] == "1. Bob Autre (NED) · 2. Carl Trois (DEN) · 3. Paul Essai (FRA)"
    assert [f["t"] for f in b["faits"]] == ["resultat", "podium_fr"] and b["faits"][1]["r"] == 1
    annulee = dict(tour, stages=[etape(1, "2027-07-05", "ab", cancelled=True)])
    assert alerte_etape(annulee, 0, {}, t(5).date()) is None
    ttt = dict(tour, id="uci-3", final=None, status="in_progress", end_date="2027-07-09",
               stages=[etape(1, "2027-07-05", "ab", type_="x")])
    ttt["stages"][0]["type"] = "ttt"
    ttt["stages"][0]["results"]["stage"] = [{"rider_id": "a", "rank": 1, "time_s": 10, "gap_s": 0}]
    c = alerte_etape(ttt, 0, {}, t(5).date())
    assert c is None or (not any(f["t"] == "victoire_fr" for f in c["faits"]) and "victoire" not in str(c.get("c")))
    assert construire([jour], [], {"vus": {}}, t(5), muet=True)[0]["alertes"] == []

    # rappel la veille d'une grande course à venir (calendrier), date seule
    avenir = [{"name": "Il Lombardia", "country": "ITA", "uci_class": "1.UWT", "category": "WT", "start_date": "2027-07-06",
               "end_date": "2027-07-06", "flag": "it"}]
    assert construire([], avenir, {"vus": {}}, t(5, 12))[0]["alertes"] == []
    doc, _ = construire([], avenir, {"vus": {}}, t(5, 18))
    assert doc["courses"][0]["s"] == "A" and "id" not in doc["courses"][0]
    assert doc["alertes"][0]["faits"] == [{"t": "rappel", "texte": "Départ le 6 juillet"}] and "lien" not in doc["alertes"][0]

    # compléments des widgets : rangs, classement final, podium de championnat, nom court, maillots
    w = courses_fenetre([tour], [], {}, t(5).date())[0]
    assert w["etapes"] == 3
    assert "etapes" not in courses_fenetre([dict(tour, status="in_progress")], [], {}, t(5).date())[0]
    assert w["maillot_leader"] == "Jaune" and w["dv"] == "2027-07-05" and "grand_tour" in w["tags"]
    assert w["fin"]["v"]["id"] == "a" and w["fin"]["mfr"]["rang"] == 1 and w["fin"]["rg"]["a"] == 1 and w["rg"] == {"c": 1, "b": 2}
    champ = dict(jour, name="Championnats du monde", category="Champ.")
    w = courses_fenetre([champ], [], {}, t(5).date())[0]
    assert [p["rang"] for p in w["podium"]] == [1, 2, 3]
    assert nom_court("Wout Van Aert", "van-aert-wout-19940915") == "Van Aert" and nom_court("Lenny Sydney Martinez", "martinez-lenny-sydney-20030711") == "Martinez"
    assert nom_court("Paul Essai", "a") == "Paul Essai"
    with tempfile.TemporaryDirectory() as d:
        os.makedirs(os.path.join(d, "pcm", "maillots", "pcmmod"))
        collector._dump(os.path.join(d, "pcm", "maillots", "pcmmod", "2027.json"), [["Equipe Une", "AAA", "equipe-une", 7], ["Autre", "BBB", "autre", 8]])
        collector._dump(os.path.join(d, "ranking.json"), {"rows": [{"team": "Autre nom UCI", "team_code": "BBB"}]})
        m = Maillots(os.path.join(d, "pcm"), d)
        assert m.equipe("Équipe Une", 2027) == PCM_IMAGE.format(7) and m.equipe("Autre nom UCI", 2027) == PCM_IMAGE.format(8)
        assert m.equipe("Inconnue", 2027) is None and m.equipe(None, 2027) is None

    with tempfile.TemporaryDirectory() as d:
        os.makedirs(os.path.join(d, "races"))
        collector._dump(os.path.join(d, "races", "uci-2.json"), jour)
        assert ecrire(d, t(5)) is True and ecrire(d, t(5, 19)) is False     # réécrit seulement si le contenu change
        assert collector._load(os.path.join(d, "evenements.json"), {})["version"] == 1
    print("[OK] evenements.py : essais réussis")


def main() -> int:
    p = argparse.ArgumentParser(description="data/evenements.json (notifications cyclisme)")
    p.add_argument("--test", action="store_true")
    p.add_argument("--data", default=DATA_DIR)
    a = p.parse_args()
    if a.test:
        _tests()
    else:
        ecrire(a.data)
    return 0


if __name__ == "__main__":
    sys.exit(main())
