#!/usr/bin/env python3
"""Encyclopédie du cyclisme (étape E1a) : fichiers d'entités générés à partir des archives et du Calendrier.

`construire(archives_dir, data_dir)` lit TOUTES les saisons connues :
- archives : `<archives_dir>/<année>/races/*.json` (+ `riders.json`, `ranking.json`) ;
- Calendrier : `<data_dir>/races/*.json` (saison = champ `season`, à défaut `index-<année>.json`), `riders-<année>.json`,
  `ranking.json` ;
et écrit dans `<archives_dir>/entites/` (JSON compact, seulement si le contenu change, ordre déterministe) :

    coureurs/<lettre>.json     {rider_id: fiche}           lettre = 1re lettre a-z du rider_id canonique, sinon « _ »
    equipes/<année>.json       {id d'équipe-saison: fiche} + equipes/index.json (liste compacte) + equipes/lignees.json (QID -> lignée Wikidata)  + equipes/lignees_index.json
    coureurs/index.json, courses/index.json  index compacts pour les pages de liste
    courses/<lettre>.json      {clé d'édition: fiche}      lettre = 1re lettre a-z de la clé, sinon « _ »
    coureurs_historiques/<NN>.json  {« wd-Q… »: fiche légère}  coureurs d'avant nos données (palmarès Wikidata) ; NN = 2 derniers chiffres du QID
    saisons/<année>.json       statistiques de la saison
    pays.json                  par code ISO3 (UCI / CIO)
    recherche/<lettre>.json    entrées de recherche indexées par la 1re lettre de CHAQUE mot du libellé
    index.json                 compteurs, saisons couvertes, sources, limites

Schéma détaillé : docs/SPEC.md §4.4. Règles (zéro hallucination) :
- tout vient des fiches de course ; seules valeurs dérivées : sommes, comptages, tris (calculs déterministes) ;
- une clé absente reste absente (jamais de valeur de substitution) ; `code_uci` d'une équipe-saison = `TeamCode` UNIQUE des coureurs classés
  de la saison dont le libellé d'équipe a le même slug (plusieurs codes : absent + anomalie) ;
  `historique` des courses, `palmares_historique` des coureurs et `coureurs_historiques/` viennent du cache `entites/historique/` (module
  historique : palmarès Wikidata, statuts ok / non_attribue / conflit / inconnu, jamais tranchés) et ne couvrent QUE les années absentes de nos éditions UCI ; `lignee` (QID Wikidata), `wikidata` d'un
  coureur et `equipes/lignees.json` viennent du CACHE `entites/wikidata/` (module wikidata, E1b : rapprochements stricts, jamais devinés) ;
- identités : `rider_id` exact + `alias_coureurs.json` (même règle de contradiction que `collector.construire_carrieres`) ;
  courses : `collector.cle_edition` + `alias_courses.json` ; jamais de rapprochement flou ;
- les statistiques d'une saison sont recalculées course par course avec les fonctions de `riders.py` (mêmes
  définitions que `riders.json`, dont elles sont vérifiées en fin de génération : voir `rapport["coherence"]`).

Traitement course par course : une fiche de course (≈ 100 Ko) est chargée, réduite à ce qui est utile, puis libérée.
Seuls les cumuls (coureurs, équipes de la saison en cours de traitement, courses) restent en mémoire.

    python encyclopedie.py --test
    python encyclopedie.py <archives_dir> <data_dir> [--sortie DIR]
"""
import argparse
import collections
import datetime as dt
import json
import os
import re
import sys
import tempfile
import time
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

import collector
import historique
import netutil
import pays
import riders
import selection
import transferts_cq
import sources_historiques
import uci
import wikidata

TOP = 30                          # saisons : taille des classements (équipes, coureurs)
TOP_PAYS = 10                     # pays : meilleurs coureurs
FINAUX_PODIUM = 3

# --------------------------------------------------------------------------- grands tours
# Clés d'édition EXACTES (collector.cle_edition après alias) des trois grands tours ; jamais de motif flou : « Tour de
# France Saitama Criterium » (autre clé, course d'un jour) n'en fait pas partie. Les deux premières variantes de la
# Vuelta sont celles présentes dans editions.json (le nom UCI a changé de casse, pas de clé) ; les suivantes sont des
# graphies plausibles, absentes des données actuelles (listées pour les saisons 2011-2018 en cours de collecte).
# suffixes des clés d'édition des championnats internationaux et des Jeux (alias_courses.json) : pas des codes pays
ORGANISMES = frozenset({"UCI", "CIO", "UEC", "CAC", "ACC", "OCC", "PAM"})
GRANDS_TOURS = {
    "tour": ("tour de france|FRA",),
    "giro": ("giro d italia|ITA",),
    "vuelta": ("la vuelta ciclista a espana|ESP", "vuelta a espana|ESP", "la vuelta a espana|ESP"),
}
# Classes UCI d'un grand tour (2.UWT depuis 2015 ; les autres libellés historiques de DataRide par prudence).
CLASSES_GRAND_TOUR = ("2.UWT", "2.WT", "2.HC", "2.HIS", "2.CH")
_GT_PAR_CLE = {cle: gt for gt, cles in GRANDS_TOURS.items() for cle in cles}

# --------------------------------------------------------------------------- pays
# code UCI / CIO -> (nom français, nom anglais tel que l'UCI l'écrit dans les libellés d'équipe, autres graphies).
# Sert à (1) afficher un nom, (2) reconnaître une SÉLECTION NATIONALE : libellé d'équipe égal (normalisé) au nom du pays
# de TOUS ses coureurs de la saison. Un code absent de la table reste affiché par son code seul.
PAYS_NOMS: Dict[str, Tuple[str, ...]] = {
    "AFG": ("Afghanistan", "Afghanistan"), "AIA": ("Anguilla", "Anguilla"), "ALB": ("Albanie", "Albania"),
    "ALG": ("Algérie", "Algeria"), "AND": ("Andorre", "Andorra"), "ANG": ("Angola", "Angola"),
    "ANT": ("Antigua-et-Barbuda", "Antigua and Barbuda"), "ARG": ("Argentine", "Argentina"),
    "ARM": ("Arménie", "Armenia"), "ARU": ("Aruba", "Aruba"), "AUS": ("Australie", "Australia"),
    "AUT": ("Autriche", "Austria"), "AZE": ("Azerbaïdjan", "Azerbaijan"), "BAH": ("Bahamas", "Bahamas"),
    "BAN": ("Bangladesh", "Bangladesh"), "BAR": ("Barbade", "Barbados"), "BDI": ("Burundi", "Burundi"),
    "BEL": ("Belgique", "Belgium"), "BEN": ("Bénin", "Benin"), "BER": ("Bermudes", "Bermuda"),
    "BHU": ("Bhoutan", "Bhutan"), "BIH": ("Bosnie-Herzégovine", "Bosnia and Herzegovina"),
    "BIZ": ("Belize", "Belize"), "BLR": ("Biélorussie", "Belarus"), "BOL": ("Bolivie", "Bolivia"),
    "BOT": ("Botswana", "Botswana"), "BRA": ("Brésil", "Brazil"), "BRN": ("Bahreïn", "Bahrain"),
    "BRU": ("Brunei", "Brunei"), "BUL": ("Bulgarie", "Bulgaria"), "BUR": ("Burkina Faso", "Burkina Faso"),
    "CAM": ("Cambodge", "Cambodia"), "CAN": ("Canada", "Canada"), "CAY": ("Îles Caïmans", "Cayman Islands"),
    "CGO": ("Congo", "Congo", "Republic of the Congo"), "CHA": ("Tchad", "Chad"), "CHI": ("Chili", "Chile"),
    "CHN": ("Chine", "China", "République populaire de Chine"), "CIV": ("Côte d'Ivoire", "Cote D'ivoire", "Ivory Coast"),
    "CMR": ("Cameroun", "Cameroon"), "COD": ("RD Congo", "DRC Congo", "Democratic Republic of the Congo"),
    "COL": ("Colombie", "Colombia"), "COM": ("Comores", "Comoros"), "CPV": ("Cap-Vert", "Cape Verde"),
    "CRC": ("Costa Rica", "Costa Rica"), "CRO": ("Croatie", "Croatia"), "CUB": ("Cuba", "Cuba"),
    "CUR": ("Curaçao", "Curacao"), "CYP": ("Chypre", "Cyprus"), "CZE": ("Tchéquie", "Czechia", "Czech Republic"),
    "DEN": ("Danemark", "Denmark"), "DJI": ("Djibouti", "Djibouti"), "DMA": ("Dominique", "Dominica"),
    "DOM": ("République dominicaine", "Dominican Republic"), "ECU": ("Équateur", "Ecuador"),
    "EGY": ("Égypte", "Egypt"), "ERI": ("Érythrée", "Eritrea"), "ESA": ("Salvador", "El Salvador"),
    "ESP": ("Espagne", "Spain"), "EST": ("Estonie", "Estonia"), "ETH": ("Éthiopie", "Ethiopia"),
    "FIJ": ("Fidji", "Fiji"), "FIN": ("Finlande", "Finland"), "FRA": ("France", "France"),
    "GAB": ("Gabon", "Gabon"), "GAM": ("Gambie", "Gambia"), "GBR": ("Grande-Bretagne", "Great Britain", "Royaume-Uni"),
    "GEO": ("Géorgie", "Georgia"), "GER": ("Allemagne", "Germany"), "GHA": ("Ghana", "Ghana"),
    "GRE": ("Grèce", "Greece"), "GRN": ("Grenade", "Grenada"), "GUA": ("Guatemala", "Guatemala"),
    "GUI": ("Guinée", "Guinea"), "GUM": ("Guam", "Guam"), "GUY": ("Guyana", "Guyana"), "HAI": ("Haïti", "Haiti"),
    "HKG": ("Hong Kong", "Hong Kong, China", "Hong Kong"), "HON": ("Honduras", "Honduras"),
    "HUN": ("Hongrie", "Hungary"), "INA": ("Indonésie", "Indonesia"), "IND": ("Inde", "India"),
    "IRI": ("Iran", "Iran"), "IRL": ("Irlande", "Ireland"), "IRQ": ("Irak", "Iraq"), "ISL": ("Islande", "Iceland"),
    "ISR": ("Israël", "Israel"), "ITA": ("Italie", "Italy"), "IVB": ("Îles Vierges britanniques", "British Virgin Islands"),
    "JAM": ("Jamaïque", "Jamaica"), "JOR": ("Jordanie", "Jordan"), "JPN": ("Japon", "Japan"),
    "KAZ": ("Kazakhstan", "Kazakhstan"), "KEN": ("Kenya", "Kenya"), "KGZ": ("Kirghizistan", "Kyrgyzstan"),
    "KOR": ("Corée du Sud", "Korea", "South Korea"), "KOS": ("Kosovo", "Kosovo"), "KSA": ("Arabie saoudite", "Saudi Arabia"),
    "KUW": ("Koweït", "Kuwait"), "LAO": ("Laos", "Laos"), "LAT": ("Lettonie", "Latvia"),
    "LBA": ("Libye", "Libya"), "LBN": ("Liban", "Lebanon"), "LBR": ("Libéria", "Liberia"), "LCA": ("Sainte-Lucie", "Saint Lucia"),
    "LES": ("Lesotho", "Lesotho"), "LIE": ("Liechtenstein", "Liechtenstein"), "LTU": ("Lituanie", "Lithuania"),
    "LUX": ("Luxembourg", "Luxembourg"), "MAC": ("Macao", "Macao, China", "Macau"), "MAD": ("Madagascar", "Madagascar"),
    "MAR": ("Maroc", "Morocco"), "MAS": ("Malaisie", "Malaysia"), "MDA": ("Moldavie", "Moldova"),
    "MEX": ("Mexique", "Mexico"), "MGL": ("Mongolie", "Mongolia"), "MKD": ("Macédoine du Nord", "North Macedonia"),
    "MLI": ("Mali", "Mali"), "MLT": ("Malte", "Malta"), "MNE": ("Monténégro", "Montenegro"), "MON": ("Monaco", "Monaco"),
    "MOZ": ("Mozambique", "Mozambique"), "MRI": ("Maurice", "Mauritius"), "MYA": ("Birmanie", "Myanmar"),
    "NAM": ("Namibie", "Namibia"), "NCA": ("Nicaragua", "Nicaragua"), "NED": ("Pays-Bas", "Netherlands"),
    "NEP": ("Népal", "Nepal"), "NGR": ("Nigeria", "Nigeria"), "NIG": ("Niger", "Niger"), "NOR": ("Norvège", "Norway"),
    "NZL": ("Nouvelle-Zélande", "New Zealand"), "OMA": ("Oman", "Oman"), "PAK": ("Pakistan", "Pakistan"),
    "PAN": ("Panama", "Panama"), "PAR": ("Paraguay", "Paraguay"), "PER": ("Pérou", "Peru"), "PHI": ("Philippines", "Philippines"),
    "PLE": ("Palestine", "Palestine"), "PNG": ("Papouasie-Nouvelle-Guinée", "Papua New Guinea"), "POL": ("Pologne", "Poland"),
    "POR": ("Portugal", "Portugal"), "PRK": ("Corée du Nord", "North Korea"), "PUR": ("Porto Rico", "Puerto Rico"),
    "QAT": ("Qatar", "Qatar"), "REF": ("Équipe des réfugiés", "Refugee Team"), "ROU": ("Roumanie", "Romania"),
    "RSA": ("Afrique du Sud", "South Africa"), "RUS": ("Russie", "Russia"), "RWA": ("Rwanda", "Rwanda"),
    "SEN": ("Sénégal", "Senegal"), "SEY": ("Seychelles", "Seychelles"), "SIN": ("Singapour", "Singapore"),
    "SLE": ("Sierra Leone", "Sierra Leone"), "SLO": ("Slovénie", "Slovenia"), "SMR": ("Saint-Marin", "San Marino"),
    "SOM": ("Somalie", "Somalia"), "SRB": ("Serbie", "Serbia"), "SRI": ("Sri Lanka", "Sri Lanka"),
    "STP": ("Sao Tomé-et-Principe", "Sao Tome and Principe"), "SUD": ("Soudan", "Sudan"), "SUI": ("Suisse", "Switzerland"),
    "SUR": ("Suriname", "Suriname"), "SVK": ("Slovaquie", "Slovakia"), "SWE": ("Suède", "Sweden"),
    "SXM": ("Saint-Martin (partie néerlandaise)", "Sint Maarten"), "SYR": ("Syrie", "Syria"),
    "TAN": ("Tanzanie", "Tanzania"), "THA": ("Thaïlande", "Thailand"), "TJK": ("Tadjikistan", "Tajikistan"),
    "TKM": ("Turkménistan", "Turkmenistan"), "TOG": ("Togo", "Togo"), "TPE": ("Taïwan", "Chinese Taipei"),
    "TTO": ("Trinité-et-Tobago", "Trinidad and Tobago"), "TUN": ("Tunisie", "Tunisia"), "TUR": ("Turquie", "Türkiye", "Turkey"),
    "UAE": ("Émirats arabes unis", "United Arab Emirates", "UAE"), "UGA": ("Ouganda", "Uganda"), "UKR": ("Ukraine", "Ukraine"),
    "URU": ("Uruguay", "Uruguay"), "USA": ("États-Unis", "United States", "USA"), "UZB": ("Ouzbékistan", "Uzbekistan"),
    "VAT": ("Vatican", "Vatican City"), "GBS": ("Guinée-Bissau", "Guinea-Bissau"), "GEQ": ("Guinée équatoriale", "Equatorial Guinea"),
    "MAW": ("Malawi", "Malawi"), "PLW": ("Palaos", "Palau"), "SSD": ("Soudan du Sud", "South Sudan"), "VEN": ("Venezuela", "Venezuela"), "VIE": ("Viêt Nam", "Vietnam"),
    "VIN": ("Saint-Vincent-et-les-Grenadines", "Saint Vincent and the Grenadines"), "ZAM": ("Zambie", "Zambia"),
    "ZIM": ("Zimbabwe", "Zimbabwe"),
}
# nom de pays normalisé (netutil.normalize) -> codes qui le portent (anglais UCI, graphies et noms français)
_PAYS_PAR_NOM: Dict[str, Set[str]] = {}
for _code, _noms in PAYS_NOMS.items():
    for _n in _noms:
        _PAYS_PAR_NOM.setdefault(netutil.normalize(_n), set()).add(_code)

# Classements annexes pris en compte pour le palmarès : tous ceux de riders._agreger (étape + finaux).
ABANDONS = riders.STATUTS_ABANDON


# --------------------------------------------------------------------------- utilitaires

def _lettre(txt: Optional[str]) -> str:
    c = (txt or "")[:1]
    return c if "a" <= c <= "z" else "_"


def _sans_vide(d: Dict[str, Any]) -> Dict[str, Any]:
    return {k: v for k, v in d.items() if v is not None}


def _est_nationale(libelle: str, nationalites: Iterable[Optional[str]]) -> Optional[str]:
    """Code pays si `libelle` est une SÉLECTION NATIONALE, sinon None. Règle (documentée, testée) : le libellé,
    normalisé, est le nom (anglais UCI, français ou graphie connue) d'un pays ET tous les coureurs qui le portent cette
    saison ont la nationalité correspondante. Un club dont le nom ressemble à un pays mais qui aligne d'autres
    nationalités n'est donc pas une sélection ; un libellé sans table de nom reste une équipe de marque (jamais deviné)."""
    codes = _PAYS_PAR_NOM.get(netutil.normalize(libelle))
    nats = set(nationalites)
    if not codes or len(nats) != 1:
        return None
    nat = next(iter(nats))
    return nat if nat in codes else None


_RE_FEMININ = re.compile(r"\b(women|woman|femme|femmes|feminin|feminine|feminines)\b")


def _niveau_equipe(libelle: str) -> Optional[str]:
    """Niveau UCI d'UNE classe Wikidata (P31) d'une lignée : « WT » (WorldTeam), « Pro » (ProTeam / Professional Continental),
    « Cont » (Continental), sinon None (groupes sportifs, clubs, équipes féminines… : jamais devinés)."""
    n = netutil.normalize(libelle)
    if _RE_FEMININ.search(n):
        return None
    sq = n.replace(" ", "")
    if "worldteam" in sq or "worldtour" in sq:
        return "WT"
    if "proteam" in sq or "professionalcontinental" in sq or "continentaleprofessionnelle" in sq:
        return "Pro"
    if "continental" in sq:
        return "Cont"
    return None


def _niveaux_lignee(classes: Optional[Iterable[str]]) -> List[str]:
    """Niveaux distincts (ordre WT, Pro, Cont) portés par les classes P31 d'une lignée. P31 n'est PAS daté dans notre cache :
    une lignée qui a été Continental puis ProTeam porte les deux niveaux ; « cat » n'est donné que s'il n'y en a qu'un."""
    vus = {_niveau_equipe(c) for c in classes or ()}
    return [n for n in ("WT", "Pro", "Cont") if n in vus]


def _code_pays_wikidata(pays: Optional[Dict[str, Any]]) -> Optional[str]:
    """Code ISO3 (PAYS_NOMS) du pays P17 d'une lignée, seulement si le libellé français correspond à UN SEUL code."""
    codes = _PAYS_PAR_NOM.get(netutil.normalize((pays or {}).get("libelle") or ""))
    return next(iter(codes)) if codes and len(codes) == 1 else None


def _dk(race: Dict[str, Any]) -> Tuple[str, str]:
    return (race.get("start_date") or "", race.get("id") or "")


def _etape_ttt_course(race: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """L'étape unique d'une course d'un jour disputée en contre-la-montre par équipes (sinon None)."""
    et = riders._etapes(race)
    return et[-1] if et and race.get("race_type") != "stage_race" and uci.est_ttt(et[-1]) else None


def _classement_podium(race: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Lignes classées (rang 1..3, sans statut) du classement qui désigne le vainqueur d'une édition : général final
    d'une course par étapes terminée, classement de la course pour un jour. Rien d'autre (pas de classement annexe)."""
    if race.get("status") not in (None, "finished"):
        return []
    if race.get("race_type") == "stage_race":
        rows = riders._classements_finaux(race).get("gc") or []
    else:
        et = riders._etapes(race)
        rows = riders._classement_course(race, et[-1]) if et else []
    sel = [r for r in rows if r.get("rank") is not None and r.get("status") is None and 1 <= r["rank"] <= FINAUX_PODIUM]
    return sorted(sel, key=lambda r: (r["rank"], r.get("rider_id") or ""))


def _ref_podium(refs: Dict[str, Any], rid: str, rang: int) -> Dict[str, Any]:
    ref = refs.get(rid) or {}
    return _sans_vide({"rank": rang, "id": rid, "name": ref.get("name"), "nat": ref.get("nationality"),
                       "flag": ref.get("flag"), "team": ref.get("team")})


def _statuts_abandon(race: Dict[str, Any]) -> Dict[str, str]:
    """rider_id -> statut (DNF, OTL, DSQ) du premier abandon constaté sur une étape (course par étapes)."""
    out: Dict[str, str] = {}
    for et in riders._etapes(race):
        for r in ((et.get("results") or {}).get("stage") or []):
            if r.get("status") in ABANDONS and r.get("rider_id") and r["rider_id"] not in out:
                out[r["rider_id"]] = r["status"]
    return out


def _grand_tour(cle: Optional[str], race: Dict[str, Any]) -> Optional[str]:
    """'tour' | 'giro' | 'vuelta' si la course (clé d'édition après alias) est un grand tour : clé EXACTE de GRANDS_TOURS,
    course par étapes terminée, classe de CLASSES_GRAND_TOUR."""
    gt = _GT_PAR_CLE.get(cle or "")
    if gt and race.get("race_type") == "stage_race" and race.get("uci_class") in CLASSES_GRAND_TOUR \
            and race.get("status") in (None, "finished"):
        return gt
    return None


# --------------------------------------------------------------------------- lecture des sources

def _annee(nom: str) -> Optional[int]:
    return int(nom) if nom.isdigit() and len(nom) == 4 else None


def lister_sources(archives_dir: str, data_dir: str) -> Tuple[Dict[int, Dict[str, Any]], int]:
    """({saison: {"races": [chemins], "archive": bool, "riders": chemin|None, "ranking": chemin|None, "etat": dict,
    "entrantes": int, "sortantes": int}}, inconnues) : chemins des fiches de course d'une saison (archives d'abord ; une course de
    même identifiant dans le Calendrier est ignorée), de son `riders*.json` et de son classement UCI.

    SAISON SPORTIVE = ANNÉE CIVILE de la date de la course (décision du 18/11/2026) : la saison UCI commence mi-octobre, DataRide range donc
    des courses de fin d'année (Giro di Lombardia du 16/10/2010 dans l'archive 2011) dans la saison suivante. Ici une fiche est rattachée à
    l'année de sa `start_date` (dates lues dans l'index de saison, sans ouvrir les fiches ; date absente = saison du dossier). Le STOCKAGE
    ne change pas. `riders.json` / `ranking.json` / `state.json` (rang UCI et classement de fin de saison UCI, `complete`) restent associés
    à la saison UCI de leur dossier : la saison 2010 garde le rang UCI de fin 2010, même pour un coureur dont une course est reportée
    depuis l'archive 2011. `entrantes` / `sortantes` = courses reçues d'un autre dossier / parties vers une autre saison.
    Les fiches du Calendrier sont rangées par `season` (à défaut : `index-<année>.json` qui la liste ; sans saison connue, fiche ignorée
    et comptée dans `inconnues`)."""
    out: Dict[int, Dict[str, Any]] = {}

    def saison(an: int, archive: bool) -> Dict[str, Any]:
        return out.setdefault(an, {"races": [], "archive": archive, "riders": None, "ranking": None, "etat": {},
                                   "entrantes": 0, "sortantes": 0})

    if os.path.isdir(archives_dir):
        for nom in sorted(os.listdir(archives_dir)):
            an = _annee(nom)
            dossier = os.path.join(archives_dir, nom)
            if an is None or not os.path.isdir(dossier):
                continue
            rdir = os.path.join(dossier, "races")
            fichiers = sorted(os.path.join(rdir, f) for f in os.listdir(rdir) if f.endswith(".json")) if os.path.isdir(rdir) else []
            rk = os.path.join(dossier, "ranking.json")
            rd = os.path.join(dossier, "riders.json")
            s = saison(an, True)
            s.update({"archive": True, "riders": rd if os.path.exists(rd) else None, "ranking": rk if os.path.exists(rk) else None,
                      "etat": collector._load(os.path.join(dossier, "state.json"), {}) or {}})
            ix = collector._load(os.path.join(dossier, "index.json"), {}) or {}
            dates = {r["id"]: r for r in ix.get("races") or [] if isinstance(r, dict) and r.get("id")}
            for f in fichiers:
                cible = collector.annee_course(dates.get(os.path.basename(f)[:-5]) or {}, an)
                saison(cible, True)["races"].append(f)
                if cible != an:
                    s["sortantes"] += 1
                    out[cible]["entrantes"] += 1
    # Calendrier
    par_index: Dict[str, Tuple[int, Dict[str, Any]]] = {}
    if os.path.isdir(data_dir):
        for f in sorted(os.listdir(data_dir)):
            m = re.fullmatch(r"index-(\d{4})\.json", f)
            if m:
                ix = collector._load(os.path.join(data_dir, f), {}) or {}
                for r in ix.get("races") or []:
                    if r.get("id"):
                        par_index.setdefault(r["id"], (int(m.group(1)), r))
    rdir = os.path.join(data_dir, "races")
    inconnues = 0
    if os.path.isdir(rdir):
        deja = {os.path.basename(p) for s in out.values() for p in s["races"]}
        for f in sorted(os.listdir(rdir)):
            if not f.endswith(".json") or f in deja:
                continue
            rid = f[:-5]
            an, meta = par_index.get(rid) or (None, {})
            if an is None:
                an = (collector._load(os.path.join(rdir, f), {}) or {}).get("season")
            if not isinstance(an, int):
                inconnues += 1
                continue
            cible = collector.annee_course(meta, an)
            saison(cible, False)["races"].append(os.path.join(rdir, f))
            if cible != an:
                saison(an, False)["sortantes"] += 1
                out[cible]["entrantes"] += 1
    for an in [a for a, s in out.items() if not s["archive"] and not s["races"]]:
        del out[an]          # saison du Calendrier dont toutes les courses datent d'une autre année : pas de saison sportive vide
    for an, s in out.items():
        if not s["riders"]:
            p = os.path.join(data_dir, f"riders-{an}.json")
            s["riders"] = p if os.path.exists(p) else None
        if not s["ranking"]:
            # classement de fin de saison enregistré (data/ranking-<an>.json) d'abord, puis classement du jour
            for nom in (f"ranking-{an}.json", "ranking.json"):
                p = os.path.join(data_dir, nom)
                rk = collector._load(p, None) if os.path.exists(p) else None
                if rk and rk.get("season") == an:   # seulement pour la saison que le fichier désigne
                    s["ranking"] = p
                    break
    return out, inconnues


# --------------------------------------------------------------------------- cumul d'une saison

class _Saison:
    """Cumuls d'une saison pendant la lecture de ses fiches (identifiants BRUTS : l'alias s'applique à la fin)."""

    def __init__(self, annee: int):
        self.annee = annee
        self.coureurs: Dict[str, Dict[str, Any]] = {}
        self.palmares: Dict[str, List[Dict[str, Any]]] = collections.defaultdict(list)
        self.grands_tours: Dict[str, List[Dict[str, Any]]] = collections.defaultdict(list)
        self.editions: List[Dict[str, Any]] = []          # un par course terminée
        self.categories: collections.Counter = collections.Counter()
        self.en_cours = 0
        self.courses_total = 0
        # équipes : slug -> {"libelles": Counter, "eff": {rid: [jours, victoires, généraux]}, "victoires": [], "gt": {gt: meilleur}}
        self.equipes: Dict[str, Dict[str, Any]] = {}
        self.sans_cle = 0
        self.sans_equipe = 0
        self.gt_vus: List[Dict[str, Any]] = []
        self.corrections: Dict[str, Dict[str, Dict[str, str]]] = {}     # rid brut -> {champ: {uci, source}} (corrections_coureurs.json)

    def equipe(self, libelle: str) -> Optional[Dict[str, Any]]:
        slug = netutil.slugify(libelle)
        if not slug:
            return None
        e = self.equipes.get(slug)
        if e is None:
            e = self.equipes[slug] = {"libelles": collections.Counter(), "eff": {}, "victoires": [], "gt": {}}
        e["libelles"][libelle] += 1
        return e


def _fusionner_ids(race: Dict[str, Any], fus: Dict[str, str]) -> Tuple[Dict[str, Any], Dict[str, str]]:
    """Fusion « même saison » explicite (`_fusion_meme_saison`) : dans cette fiche, l'identifiant source devient l'identifiant canonique
    (clés de `riders`, `id` des refs, `rider_id` des lignes) ; les cumuls de la saison réunissent donc les deux identifiants (stats,
    palmarès, équipes). Si les deux identifiants figurent dans la même course, rien n'est changé (double comptage possible : `[WARN]`)
    et la règle de contradiction s'applique ensuite. Retourne (fiche, {source: canonique} effectivement appliqués)."""
    refs = race.get("riders") or {}
    actifs: Dict[str, str] = {}
    for src, canon in fus.items():
        if src in refs:
            if canon in refs:
                print(f"[WARN] encyclopédie : fusion « {src} » -> « {canon} » ignorée dans {race.get('id')} (les deux figurent dans la course)")
            else:
                actifs[src] = canon
    if not actifs:
        return race, {}

    def tr(o: Any, parent: Optional[str] = None) -> Any:
        if isinstance(o, dict):
            return {(actifs.get(k, k) if parent == "riders" else k):
                    (actifs.get(v, v) if k in ("rider_id", "id") and isinstance(v, str) else tr(v, k)) for k, v in o.items()}
        if isinstance(o, list):
            return [tr(x, parent) for x in o]
        return o
    return tr(race), actifs


def _traiter_course(S: _Saison, race: Dict[str, Any], alias_courses: Dict[str, str], fus: Optional[Dict[str, str]] = None) -> None:
    """Réduit une fiche de course et l'ajoute aux cumuls de la saison."""
    refs = race.get("riders") or {}
    corr = uci.corrections_coureurs()
    if corr and any(rid in corr for rid in refs):
        # erreurs de source documentées : les fiches d'archive déjà écrites gardent la valeur UCI, l'entité porte la valeur corrigée
        refs = dict(refs)
        for rid in [r for r in refs if r in corr]:
            refs[rid] = dict(refs[rid])
            for c in uci.corriger_ref(rid, refs[rid]):
                S.corrections.setdefault(rid, {})[c["champ"]] = {"uci": c["uci"], "source": c["source"]}
        race = dict(race, riders=refs)
    if fus:
        race, actifs = _fusionner_ids(race, fus)
        refs = race.get("riders") or {}
        S.corrections = {actifs.get(k, k): v for k, v in S.corrections.items()}      # clés = identifiants après fusion
    dk = _dk(race)
    fini = race.get("status") in (None, "finished")
    S.courses_total += 1
    if fini:
        S.categories[race.get("category") or "?"] += 1
    else:
        S.en_cours += 1
    cle = collector.cle_edition(race.get("name"), race.get("country"))
    cle = alias_courses.get(cle, cle) if cle else None
    if not cle:
        S.sans_cle += 1
    agg = riders._agreger([race])
    meta_pal = {"season": S.annee, "race_id": race.get("id"), "course": cle, "category": race.get("category"),
                "uci_class": race.get("uci_class")}
    for rid, f in agg.items():
        a = S.coureurs.get(rid)
        if a is None:
            a = S.coureurs[rid] = {"stats": collections.Counter(), "_dk": None, "equipes": {}}
        plus_recent = a["_dk"] is None or dk >= a["_dk"]      # la fiche la plus récente l'emporte, sans effacer par du vide
        for k in ("name", "nationality", "flag", "birth_date", "team"):
            if f.get(k) and (plus_recent or not a.get(k)):
                a[k] = f[k]
        if plus_recent:
            a["_dk"] = dk
        for k, v in f["stats"].items():
            a["stats"][k] += v
        eq = None
        if f.get("team"):
            a["equipes"][f["team"]] = min(dk, a["equipes"].get(f["team"], dk))
            eq = S.equipe(f["team"])
        elif f["stats"].get("race_days"):
            S.sans_equipe += 1
        if eq is not None:
            c = eq["eff"].setdefault(rid, [0, 0, 0])
            c[0] += f["stats"].get("race_days", 0)
            c[1] += f["stats"].get("wins", 0)
            c[2] += f["stats"].get("gc_wins", 0)
        for x in f["results"]:
            if x["rank"] > 3:
                continue
            S.palmares[rid].append(_sans_vide(dict(
                date=x["date"], race_id=meta_pal["race_id"], course=cle, label=x["label"],
                classification=x["classification"], rank=x["rank"], category=meta_pal["category"],
                uci_class=meta_pal["uci_class"], season=S.annee)))
            if eq is not None and x["rank"] == 1 and x["classification"] in ("stage", "gc"):
                eq["victoires"].append(_sans_vide({"date": x["date"], "race_id": race.get("id"), "course": cle,
                                                   "label": x["label"], "classification": x["classification"],
                                                   "rider_id": rid}))
    # victoires d'équipe des chronos par équipes (aucun coureur ne les porte à son nom)
    for et in riders._etapes(race):
        if not uci.est_ttt(et):
            continue
        equipe = uci.vainqueur_ttt(riders._classement_course(race, et), refs)
        eq = S.equipe(equipe["name"]) if equipe else None
        if eq is None:
            continue
        numero = et.get("number")
        eq["ttt"] = eq.get("ttt", 0) + 1
        eq["victoires"].append(_sans_vide({
            "date": et.get("date") or race.get("start_date") or "", "race_id": race.get("id"), "course": cle,
            "label": "Course" if numero is None else (et.get("name") or f"Étape {numero}"), "classification": "stage"}))
    if not fini:
        return
    # édition : podium + meilleur Français
    course_ttt = _etape_ttt_course(race)
    if course_ttt is not None:
        podium = [_sans_vide({"rank": p["rank"], "name": p["equipe"]["name"], "equipe": True,
                              "nat": p["equipe"].get("nationality"), "flag": p["equipe"].get("flag")})
                  for p in uci.podium_ttt(riders._classement_course(race, course_ttt), refs, FINAUX_PODIUM) if p["equipe"]]
    else:
        podium = [_ref_podium(refs, r["rider_id"], r["rank"]) for r in _classement_podium(race) if r.get("rider_id")]
    bf = race.get("best_french") or {}
    best = None
    if bf.get("rider"):
        br = bf["rider"]
        best = _sans_vide({"id": br.get("id"), "name": br.get("name"), "flag": br.get("flag"), "rank": bf.get("rank"),
                           "classification": bf.get("classification")})
    S.editions.append({"cle": cle, "nom": race.get("name"), "pays": race.get("country"), "flag": race.get("flag"),
                       "classe": race.get("uci_class"), "type": race.get("race_type"),
                       "edition": _sans_vide({"season": S.annee, "race_id": race.get("id"),
                                              "start_date": race.get("start_date"), "end_date": race.get("end_date"),
                                              "podium": podium or None, "best_french": best})})
    gt = _grand_tour(cle, race)
    if gt:
        rows = riders._classements_finaux(race).get("gc") or []
        abandons = _statuts_abandon(race)
        classes = set()
        for r in rows:
            rid = r.get("rider_id")
            if not rid:
                continue
            classes.add(rid)
            if r.get("rank") is not None and r.get("status") is None:
                S.grands_tours[rid].append({"season": S.annee, "course": gt, "race_id": race.get("id"), "rank": r["rank"]})
                eq = S.equipes.get(netutil.slugify((refs.get(rid) or {}).get("team") or ""))
                if eq is not None:
                    best_gt = eq["gt"].get(gt)
                    if best_gt is None or (r["rank"], rid) < (best_gt["rank"], best_gt["rider_id"]):
                        eq["gt"][gt] = {"rank": r["rank"], "rider_id": rid, "race_id": race.get("id")}
            elif r.get("status"):
                S.grands_tours[rid].append({"season": S.annee, "course": gt, "race_id": race.get("id"), "status": r["status"]})
        for rid, st in abandons.items():     # partants non classés au général final : abandon constaté sur une étape
            if rid not in classes:
                S.grands_tours[rid].append({"season": S.annee, "course": gt, "race_id": race.get("id"), "status": st})
        S.gt_vus.append({"course": gt, "race_id": race.get("id"), "name": race.get("name"), "cle": cle})


# --------------------------------------------------------------------------- fin de saison

def _mapping_alias(S: _Saison, alias: Dict[str, str], avertir: List[str]) -> Dict[str, str]:
    """Identifiant canonique de chaque coureur de la saison. Même règle que collector.construire_carrieres : identifiants
    canoniques d'abord ; un alias qui ferait figurer deux fois le même coureur la même saison est ignoré (rien fusionné)."""
    vus: Dict[str, str] = {}
    mapping: Dict[str, str] = {}
    for rid in sorted(S.coureurs, key=lambda k: (k in alias, k)):
        cid = alias.get(rid, rid)
        if cid in vus:
            avertir.append(f"alias « {rid} » -> « {cid} » ignoré en {S.annee} (le coureur canonique y figure déjà)")
            cid = rid
            if cid in vus:
                continue
        vus[cid] = rid
        mapping[rid] = cid
    return mapping


def _uci_saison(S: _Saison, src: Dict[str, Any]) -> Tuple[Dict[str, Tuple[Optional[int], Any]], Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
    """({rid brut: (rang, points)}, méta du classement, riders.json lu). Priorité à `riders.json` / `riders-<année>.json`
    (c'est ce qu'affichent les fiches actuelles), sinon rapprochement du `ranking.json` de la saison avec
    `riders._rapprocher` ; sinon rien (absent)."""
    rj = collector._load(src["riders"], None) if src.get("riders") else None
    if rj and isinstance(rj.get("riders"), dict):
        res = {rid: (f.get("uci_rank"), f.get("uci_points")) for rid, f in rj["riders"].items() if f.get("uci_rank") is not None}
        if res or not src.get("ranking"):
            return res, (rj.get("ranking") or None), rj
    rk = collector._load(src["ranking"], None) if src.get("ranking") else None
    if rk and rk.get("rows"):
        fiches = {rid: {"name": a.get("name"), "nationality": a.get("nationality"), "birth_date": a.get("birth_date")}
                  for rid, a in S.coureurs.items()}
        riders._rapprocher(fiches, rk)
        res = {rid: (f.get("uci_rank"), f.get("uci_points")) for rid, f in fiches.items() if f.get("uci_rank") is not None}
        return res, {"name": rk.get("name"), "date": rk.get("date"), "source": rk.get("source")}, rj
    return {}, None, rj


# --------------------------------------------------------------------------- construction

def _codes_equipes(src: Dict[str, Any]) -> Dict[str, Set[str]]:
    """{slug du libellé d'équipe: {TeamCode}} des coureurs classés du classement UCI de la saison (même normalisation que l'id d'équipe-saison)."""
    rk = collector._load(src["ranking"], None) if src.get("ranking") else None
    out: Dict[str, Set[str]] = {}
    for r in (rk.get("rows") if isinstance(rk, dict) else None) or []:
        slug = netutil.slugify(r.get("team") or "")
        code = str(r.get("team_code") or "").strip()
        if slug and code:
            out.setdefault(slug, set()).add(code)
    return out


def construire(archives_dir: str, data_dir: str, sortie: Optional[str] = None, now: Optional[str] = None,
               alias_coureurs: Optional[Dict[str, str]] = None, alias_courses: Optional[Dict[str, str]] = None,
               verbose: bool = True, wikidata_dir: Optional[str] = None, fusions: Optional[Iterable[str]] = None,
               historique_dir: Optional[str] = None, bdd_pre2009_dir: Optional[str] = None) -> Dict[str, Any]:
    """Génère `sortie` (défaut `<archives_dir>/entites`). Retourne un rapport (compteurs, tailles, anomalies).
    `wikidata_dir` : cache Wikidata lu (défaut `<sortie>/wikidata`) ; `historique_dir` : cache de l'historique (palmarès Wikidata, module
    `historique`) lu (défaut `<sortie>/historique`) ; `bdd_pre2009_dir` : base historique pré-2009 (défaut `<archives_dir>/sources/bdd_pre2009`)."""
    t0 = time.time()
    sortie = sortie or os.path.join(archives_dir, "entites")
    WD = wikidata.charger_cache(wikidata_dir or os.path.join(sortie, "wikidata"))
    HIST = historique.charger_cache(historique_dir or os.path.join(sortie, "historique"))
    LIGNEES_EQ: Dict[str, List[Tuple[int, str]]] = {}      # QID de lignée -> [(saison, id d'équipe-saison)]
    ar = collector.charger_alias(collector.ALIAS_COUREURS) if alias_coureurs is None else alias_coureurs
    ac = collector.charger_alias(collector.ALIAS_COURSES) if alias_courses is None else alias_courses
    if fusions is None and alias_coureurs is None:
        fusions = collector.charger_fusions(collector.ALIAS_COUREURS)
    fus = collector.fusions_valides(ar, fusions)      # fusions « même saison » explicitement autorisées
    now = now or dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    sources, inconnues = lister_sources(archives_dir, data_dir)
    niveaux_cq = transferts_cq.index_niveaux()         # niveau d'une équipe PAR SAISON (CQ Ranking) ; inconnu = absent
    annees = sorted(sources)

    COUR: Dict[str, Dict[str, Any]] = {}
    COURSES: Dict[str, Dict[str, Any]] = {}
    PAYS: Dict[str, Dict[str, Any]] = {}
    EQ_RECH: Dict[str, Dict[str, Any]] = {}          # slug du libellé -> entrée de recherche
    EQ_INDEX: List[Dict[str, Any]] = []
    EQ_INDEX_BY_ID: Dict[str, Dict[str, Any]] = {}
    SOEURS_PAR_AN: Dict[int, Dict[str, str]] = {}
    anomalies: Dict[str, Any] = collections.defaultdict(list)
    rapport: Dict[str, Any] = {"saisons": annees, "inconnues": inconnues,
                               "courses_reportees": sum(sources[a]["entrantes"] for a in annees)}     # rangées dans un autre dossier que l'année de leur date
    gt_par_saison: Dict[int, List[str]] = {}
    coherence = {"coureurs_compares": 0, "ecarts": 0, "exemples": []}
    HISTORIQUE: Dict[str, Dict[str, int]] = {}      # rider_id canonique -> {date: rang UCI} (instantanés E1c)
    equipes_ecrites: Set[str] = set()
    EQ_PAR_AN: Dict[int, Dict[str, Dict[str, Any]]] = {}     # année -> {id d'équipe-saison: fiche} (écrites après la dernière saison : `meme_nom`, `mouvements`)
    LIGNEE_DE: Dict[str, str] = {}                            # id d'équipe-saison -> QID de lignée (rapprochée par Wikidata)
    saisons_ecrites: Set[str] = set()
    equipes_total = 0
    nationales = 0
    editions_total = 0
    fichiers_ecrits = 0

    def ecrire(chemin: str, data: Any, ignore: Tuple[str, ...] = ()) -> None:
        nonlocal fichiers_ecrits
        fichiers_ecrits += bool(_ecrire_si_change(chemin, data, ignore))

    for an in annees:
        src = sources[an]
        S = _Saison(an)
        vus: Set[str] = set()
        for chemin in src["races"]:
            race = collector._load(chemin, None)
            if not race or not race.get("id") or race["id"] in vus:
                continue
            vus.add(race["id"])
            _traiter_course(S, race, ac, fus)
            del race
        avert: List[str] = []
        mapping = _mapping_alias(S, ar, avert)
        brut_de = {c: r for r, c in mapping.items()}
        for w in avert:
            print(f"[WARN] encyclopédie : {w}")
        anomalies["alias_ignores"].extend(avert)
        uci_res, uci_meta, rj = _uci_saison(S, src)
        codes_saison = _codes_equipes(src)
        cm = lambda rid: mapping.get(rid, rid)   # noqa: E731
        instantanes = _lire_instantanes(archives_dir, an, lambda rid, d, rang: HISTORIQUE.setdefault(cm(rid), {}).__setitem__(d, rang))

        # cohérence avec riders.json (mêmes définitions : stats identiques attendues)
        if rj and isinstance(rj.get("riders"), dict) and (src["entrantes"] or src["sortantes"]):
            coherence["saisons_reportees"] = coherence.get("saisons_reportees", 0) + 1     # stats de riders.json = saison UCI : non comparables
        elif rj and isinstance(rj.get("riders"), dict):
            for rid, f in rj["riders"].items():
                a = S.coureurs.get(rid)
                if a is None:
                    continue
                coherence["coureurs_compares"] += 1
                mine = {k: v for k, v in a["stats"].items() if v}
                if mine != {k: v for k, v in (f.get("stats") or {}).items() if v}:
                    coherence["ecarts"] += 1
                    if len(coherence["exemples"]) < 5:
                        coherence["exemples"].append({"saison": an, "id": rid, "encyclopedie": mine, "riders_json": f.get("stats")})

        # ---- équipes-saisons
        equipes: Dict[str, Dict[str, Any]] = {}
        slug_vers_id: Dict[str, str] = {}
        slug_nationale: Dict[str, str] = {}
        slug_nom: Dict[str, str] = {}
        for slug, e in S.equipes.items():
            nom = sorted(e["libelles"].items(), key=lambda kv: (-kv[1], kv[0]))[0][0]
            tid = f"{slug}-{an}"
            slug_vers_id[slug] = tid
            eff: Dict[str, List[int]] = {}
            for rid, v in e["eff"].items():
                c = eff.setdefault(cm(rid), [0, 0, 0])
                for i in range(3):
                    c[i] += v[i]
            nats = [(S.coureurs.get(r) or {}).get("nationality") for r in e["eff"]]
            nat = _est_nationale(nom, nats)
            effectif = sorted(
                ({"rider_id": cid, **_sans_vide({"name": S.coureurs[brut_de.get(cid, cid)].get("name"),
                                                  "flag": S.coureurs[brut_de.get(cid, cid)].get("flag")}),
                  "jours": v[0], "wins": v[1]} for cid, v in eff.items()),
                key=lambda x: (-x["jours"], -x["wins"], x.get("name") or "", x["rider_id"]))
            vict = [dict(v, rider_id=cm(v["rider_id"])) if v.get("rider_id") else dict(v) for v in e["victoires"]]
            vict.sort(key=lambda v: (v["date"], v["race_id"], v["classification"], v.get("rider_id") or ""), reverse=True)
            fiche = {"name": nom, "season": an}
            slug_nom[slug] = nom
            if nat:
                fiche["nationale"] = True
                fiche["pays"] = nat
                slug_nationale[slug] = nat
            elif len(codes_saison.get(slug) or ()) == 1:
                fiche["code_uci"] = next(iter(codes_saison[slug]))
            elif codes_saison.get(slug):
                anomalies["code_uci_multiple"].append(f"{an} {nom} {sorted(codes_saison[slug])}")
                fiche["codes_uci"] = sorted(codes_saison[slug])        # plusieurs codes la même saison (changement de nom en cours d'année…)
            niv = None if nat else transferts_cq.niveau_equipe(niveaux_cq, an, e["libelles"])
            if niv:
                fiche["niveau"] = niv
            lig = (WD["equipes"].get(tid) or {}).get("qid")
            if lig:
                fiche["lignee"] = lig
                LIGNEE_DE[tid] = lig
                LIGNEES_EQ.setdefault(lig, []).append((an, tid))
            fiche["effectif"] = effectif
            fiche["victoires"] = vict
            if e["gt"]:
                fiche["grands_tours"] = {gt: dict(v, rider_id=cm(v["rider_id"])) for gt, v in sorted(e["gt"].items())}
            fiche["totaux"] = {"wins": sum(v[1] for v in eff.values()) + e.get("ttt", 0), "gc_wins": sum(v[2] for v in eff.values()),
                               "riders": len(eff), "jours": sum(v[0] for v in eff.values())}
            if len(e["libelles"]) > 1:
                fiche["libelles"] = sorted(e["libelles"])     # variantes de casse / ponctuation fusionnées (même slug)
                anomalies["equipes_libelles_fusionnes"].append(f"{an} {sorted(e['libelles'])}")
            equipes[tid] = fiche
            nationales += bool(nat)
            # recherche (regroupée par libellé : slug sans année)
            ent = EQ_RECH.get(slug)
            if ent is None:
                ent = EQ_RECH[slug] = {"n": nom, "t": "e", "id": tid, "y": [an, an]}
            else:                    # saisons traitées par année croissante : la plus récente donne le libellé et l'id
                ent["y"][1] = an
                ent["n"], ent["id"] = nom, tid
            if nat:
                ent["nat"] = True
                code_flag = _drapeau_pays(S, nat)
                if code_flag:
                    ent["f"] = code_flag
            ent_idx = _sans_vide({"id": tid, "name": nom, "season": an, "wins": fiche["totaux"]["wins"],
                                  "riders": fiche["totaux"]["riders"], "nationale": True if nat else None,
                                  "pays": nat, "lignee": lig, "niveau": niv})
            EQ_INDEX.append(ent_idx)
            EQ_INDEX_BY_ID[tid] = ent_idx
        equipes = dict(sorted(equipes.items()))
        soeurs = _soeurs_renommees_saison(equipes)
        SOEURS_PAR_AN[an] = soeurs
        _heriter_lignees_renommees(an, equipes, LIGNEE_DE, LIGNEES_EQ, EQ_INDEX, soeurs=soeurs, eq_index_by_id=EQ_INDEX_BY_ID)
        for tid, sr in soeurs.items():               # même effectif sous un autre nom la même saison (Ineos Grenadiers -> Netcompany Ineos 2026) : même niveau
            if not equipes[tid].get("niveau") and equipes[sr].get("niveau") and not equipes[tid].get("nationale"):
                equipes[tid]["niveau"] = EQ_INDEX_BY_ID[tid]["niveau"] = equipes[sr]["niveau"]
        equipes_total += len(equipes)
        EQ_PAR_AN[an] = equipes
        equipes_ecrites.add(f"{an}.json")
        id_equipe_de = lambda label: slug_vers_id.get(netutil.slugify(label or ""))   # noqa: E731

        # ---- coureurs
        wins_par_pays: collections.Counter = collections.Counter()
        wins_fr = 0
        top_coureurs: List[Tuple[int, str, str, Optional[str]]] = []
        pays_saison: Dict[str, Dict[str, int]] = {}
        for rid, a in S.coureurs.items():
            cid = cm(rid)
            c = COUR.get(cid)
            if c is None:
                c = COUR[cid] = {"saisons": {}, "palmares": [], "grands_tours": [], "_stats": collections.Counter()}
            for k in ("name", "nationality", "flag", "birth_date"):
                if a.get(k):
                    c[k] = a[k]
            for champ, v in sorted(S.corrections.get(rid, {}).items()):
                lst = c.setdefault("corrections", [])
                if not any(x["champ"] == champ for x in lst):
                    lst.append({"champ": champ, "uci": v["uci"], "source": v["source"]})
            s: Dict[str, Any] = {}
            if a["equipes"]:
                # équipe principale = équipe de marque (pas une sélection nationale) aux plus nombreux jours de course
                # de la saison (égalité : la plus récente) ; sélection seulement si c'est la seule équipe connue
                par_slug: Dict[str, List[Any]] = {}
                for label, d0 in a["equipes"].items():
                    sl = netutil.slugify(label)
                    par_slug.setdefault(sl, []).append(d0)
                cands = [(S.equipes[sl]["eff"].get(rid, [0])[0], max(ds), sl) for sl, ds in par_slug.items() if sl in S.equipes]
                pool = [c for c in cands if c[2] not in slug_nationale] or cands
                if pool:
                    sl = max(pool)[2]
                    s["team"] = slug_nom[sl]
                    s["equipe"] = slug_vers_id[sl]
                    if s["equipe"] in LIGNEE_DE:
                        s["lignee"] = LIGNEE_DE[s["equipe"]]
                    if len(cands) > 1:      # plusieurs équipes la même saison (transfert, sélection nationale) : toutes, par ordre d'apparition
                        s["equipes"] = [slug_vers_id[c[2]] for c in sorted(cands, key=lambda c: (min(par_slug[c[2]]), c[2]))]
            stats = {k: v for k, v in a["stats"].items() if v}
            if stats:
                s["stats"] = stats
            rk = uci_res.get(rid)
            if rk:
                s["uci_rank"], pts = rk
                if pts is not None:
                    s["uci_points"] = pts
            c["saisons"][str(an)] = s
            c["palmares"].extend(S.palmares.get(rid, ()))
            c["grands_tours"].extend(S.grands_tours.get(rid, ()))
            for k in ("wins", "podiums", "gc_wins"):
                c["_stats"][k] += a["stats"].get(k, 0)
            nat = a.get("nationality")
            if nat:
                p = pays_saison.setdefault(nat, {"coureurs": 0, "victoires": 0, "podiums": 0})
                p["coureurs"] += 1
                p["victoires"] += a["stats"].get("wins", 0)
                p["podiums"] += a["stats"].get("podiums", 0)
                wins_par_pays[nat] += a["stats"].get("wins", 0)
                if nat == "FRA":
                    wins_fr += a["stats"].get("wins", 0)
            if a["stats"].get("wins"):
                top_coureurs.append((a["stats"]["wins"], a.get("name") or "", cid, nat))
            if not a.get("birth_date"):
                anomalies["sans_date_naissance"].append(cid)
            if not a.get("nationality"):
                anomalies["sans_nationalite"].append(cid)
        for nat, p in pays_saison.items():
            P = PAYS.setdefault(nat, {"saisons": {}, "flags": collections.Counter(), "wins": {}})
            P["saisons"][str(an)] = p
        for rid, a in S.coureurs.items():
            nat = a.get("nationality")
            if nat:
                if a.get("flag"):
                    PAYS[nat]["flags"][a["flag"]] += 1
                if a["stats"].get("wins"):
                    PAYS[nat]["wins"][cm(rid)] = PAYS[nat]["wins"].get(cm(rid), 0) + a["stats"]["wins"]

        # ---- courses (éditions)
        for ed in S.editions:
            cle = ed["cle"]
            e = dict(ed["edition"])
            if e.get("podium"):
                e["podium"] = [dict(p, id=cm(p["id"])) if p.get("id") else p for p in e["podium"]]
            if e.get("best_french") and e["best_french"].get("id"):
                e["best_french"] = dict(e["best_french"], id=cm(e["best_french"]["id"]))
            editions_total += 1
            if not cle:
                anomalies["editions_sans_cle"].append(f"{an} {ed['nom']!r} {ed['pays']!r}")
                continue
            pays_cle = cle.rsplit("|", 1)[1]
            organisme = pays_cle in ORGANISMES        # championnat international : clé par organisme, pas de pays fixe
            C = COURSES.setdefault(cle, {"noms": {}, "pays": "" if organisme else pays_cle, "flag": None, "classes": {},
                                          "type": None, "_type_an": 0, "editions": []})
            C["noms"].setdefault(ed["nom"], set()).add(an)
            if ed.get("flag") and not C["flag"] and not organisme:
                C["flag"] = ed["flag"]
            if ed.get("classe"):
                C["classes"].setdefault(str(an), ed["classe"])
            if ed.get("type") and an >= C["_type_an"]:
                C["type"], C["_type_an"] = ed["type"], an
            C["editions"].append(e)

        # ---- fichier de saison
        gt_par_saison[an] = sorted(g["course"] + ":" + str(g["race_id"]) for g in S.gt_vus)
        equipes_top = sorted(((f["totaux"]["wins"], f["name"], tid) for tid, f in equipes.items() if f["totaux"]["wins"]),
                             key=lambda t: (-t[0], t[1], t[2]))[:TOP]
        top_coureurs.sort(key=lambda t: (-t[0], t[1], t[2]))
        saison = {"season": an,
                  "courses": {"total": S.courses_total - S.en_cours,
                              "par_categorie": dict(sorted(S.categories.items())),
                              **({"en_cours": S.en_cours} if S.en_cours else {})},
                  "victoires_par_pays": dict(sorted(((k, v) for k, v in wins_par_pays.items() if v), key=lambda kv: (-kv[1], kv[0]))),
                  "victoires_par_equipe": [{"id": tid, "name": n, "wins": w} for w, n, tid in equipes_top],
                  "coureurs_victorieux": [_sans_vide({"id": cid, "name": n or None, "nat": nat, "wins": w})
                                          for w, n, cid, nat in top_coureurs[:TOP]],
                  "victoires_francaises": wins_fr,
                  "classement_uci": _sans_vide({"present": bool(uci_meta), "name": (uci_meta or {}).get("name"),
                                                "date": (uci_meta or {}).get("date"),
                                                "final": True if (src["archive"] and uci_meta and src.get("etat", {}).get("complete")) else None,
                                                "classes": len(uci_res) or None}),
                  "instantanes_uci": instantanes or None,
                  "complete": True if src.get("etat", {}).get("complete") else None,
                  "source": "archives" if src["archive"] else "calendrier"}
        saison = _sans_vide(saison)
        ecrire(os.path.join(sortie, "saisons", f"{an}.json"), saison)
        saisons_ecrites.add(f"{an}.json")
        if S.sans_cle:
            anomalies["courses_sans_cle"].append(f"{an} : {S.sans_cle}")
        if S.sans_equipe:
            anomalies["rows_sans_equipe"].append(f"{an} : {S.sans_equipe}")
        if verbose:
            print(f"[ENCYCLOPEDIE] {an} : {S.courses_total} course(s), {len(S.coureurs)} coureur(s), {len(equipes)} équipe(s)")
        del S

    # ---- base historique pré-2009 (sources/bdd_pre2009/) : fusionnée avant l'historique Wikidata pour éviter les doublons d'années
    editions_pre2009_dir = os.path.join(sortie, "editions_pre2009")
    PRE2009 = sources_historiques.appliquer_bdd_pre2009(
        archives_dir, COUR, COURSES, PAYS, EQ_PAR_AN, EQ_INDEX, EQ_INDEX_BY_ID, EQ_RECH,
        WD, ar, ac, equipes_ecrites=equipes_ecrites, bdd_dir=bdd_pre2009_dir,
        est_nationale_fn=_est_nationale, gt_par_cle=_GT_PAR_CLE,
        editions_dir=editions_pre2009_dir, ecrire_fn=ecrire,
    )
    ed_pre_ecrites = PRE2009.get("editions_ecrites") or {}
    if os.path.isdir(editions_pre2009_dir):
        for an_dir in os.listdir(editions_pre2009_dir):
            p_an = os.path.join(editions_pre2009_dir, an_dir)
            if os.path.isdir(p_an):
                _nettoyer(p_an, set(ed_pre_ecrites.get(an_dir) or ()))
                if not os.listdir(p_an):
                    os.rmdir(p_an)
    editions_total += PRE2009["editions_ajoutees"]
    equipes_total += PRE2009["equipes_ajoutees"]
    nationales += PRE2009["nationales_ajoutees"]
    rapport["bdd_pre2009"] = PRE2009

    # ---- historique (palmarès Wikidata des années absentes de nos éditions UCI) : fusionné avant l'écriture des coureurs et des courses
    H: Dict[str, Any] = historique.appliquer_historique(HIST, COURSES, COUR, ar, WD["coureurs"], now[:10]) if HIST["editions"] else \
        {"par_cle": {}, "attaches": {}, "legers": {}, "recherche": [], "rapport": {}}
    rapport["historique"] = H["rapport"]
    del HIST

    # ---- Phase 1 : finalisation et écriture des équipes (puis libération RAM)
    EQ_INDEX.sort(key=lambda t: (-t["season"], t["name"], t["id"]))
    lignees_out: Dict[str, Any] = {}
    for qid in sorted(LIGNEES_EQ):
        eqs = sorted(LIGNEES_EQ[qid], reverse=True)
        lignees_out[qid] = dict(wikidata.fiche_lignee(WD["lignees"].get(qid), WD["images"]),
                                equipes=[t for _a, t in eqs], saisons=[min(a for a, _ in eqs), max(a for a, _ in eqs)])
    ecrire(os.path.join(sortie, "equipes", "lignees.json"), lignees_out)
    niveaux_l = {q: _niveaux_lignee(lg.get("classes")) for q, lg in lignees_out.items()}
    pays_l = {q: _code_pays_wikidata(lg.get("pays")) for q, lg in lignees_out.items()}
    for t in EQ_INDEX:
        q = t.get("lignee")
        if q and len(niveaux_l.get(q) or ()) == 1:
            t["cat"] = niveaux_l[q][0]
        if not t.get("pays") and q and pays_l.get(q):      # sélection nationale : pays = celui de ses coureurs (déjà posé)
            t["pays"] = pays_l[q]
    ecrire(os.path.join(sortie, "equipes", "index.json"), EQ_INDEX)
    noms_eq = {t["id"]: (t["name"], t["season"]) for t in EQ_INDEX}
    lignees_idx: Dict[str, Any] = {}
    for qid, lg in lignees_out.items():
        ids = lg["equipes"]
        recent = max(ids, key=lambda i: (noms_eq[i][1], i)) if ids else None
        lignees_idx[qid] = _sans_vide({
            "n": lg.get("libelle") or (noms_eq[recent][0] if recent else None), "s": lg["saisons"], "eq": ids,
            "cat": niveaux_l[qid][0] if len(niveaux_l[qid]) == 1 else None,
            "cats": niveaux_l[qid] if len(niveaux_l[qid]) > 1 else None,
            "pays": pays_l[qid], "pays_nom": (lg.get("pays") or {}).get("libelle"),
            "logo": lg.get("logo"), "logo_depuis": _annee_nom_actuel(lg.get("noms")) if lg.get("logo") else None})
    ecrire(os.path.join(sortie, "equipes", "lignees_index.json"), lignees_idx)
    _completer_equipes(EQ_PAR_AN, LIGNEE_DE, soeurs_par_an=SOEURS_PAR_AN)
    for an, equipes in sorted(EQ_PAR_AN.items()):
        ecrire(os.path.join(sortie, "equipes", f"{an}.json"), equipes)
    fichiers_lignees: Set[str] = set()
    for qid, lg in lignees_out.items():
        ecrire(os.path.join(sortie, "equipes", "lignees", f"{qid}.json"),
               _article_lignee(qid, lg, WD["lignees"].get(qid), WD["images"], EQ_PAR_AN, niveaux_l[qid], pays_l[qid], anomalies))
        fichiers_lignees.add(f"{qid}.json")
    _nettoyer(os.path.join(sortie, "equipes", "lignees"), fichiers_lignees)
    _nettoyer(os.path.join(sortie, "equipes"), equipes_ecrites | {"index.json", "lignees.json", "lignees_index.json"})
    _nettoyer(os.path.join(sortie, "saisons"), saisons_ecrites)
    nb_lignees = len(lignees_out)
    recherche_lignees = [{"n": lg["libelle"], "t": "l", "id": qid, "y": lg["saisons"]}
                         for qid, lg in lignees_out.items() if lg.get("libelle")]
    del EQ_PAR_AN, EQ_INDEX, EQ_INDEX_BY_ID, SOEURS_PAR_AN, LIGNEES_EQ, LIGNEE_DE
    del lignees_out, lignees_idx, noms_eq, niveaux_l, pays_l

    # ---- Phase 2 : pays (puis libération RAM)
    pays_out: Dict[str, Any] = {}
    for code in sorted(PAYS):
        P = PAYS[code]
        meilleurs = sorted(P["wins"].items(), key=lambda kv: (-kv[1], (COUR[kv[0]].get("name") or ""), kv[0]))[:TOP_PAYS]
        flag = (sorted(P["flags"].items(), key=lambda kv: (-kv[1], kv[0])) or [(pays.drapeau(code), 0)])[0][0]
        nom = _nom_pays(code)
        pays_out[code] = _sans_vide({
            "nom": nom, "flag": flag,
            "saisons": dict(sorted(P["saisons"].items(), reverse=True)),
            "meilleurs": [_sans_vide({"id": rid, "name": COUR[rid].get("name"), "wins": n}) for rid, n in meilleurs] or None})
        if not nom:
            anomalies["pays_sans_nom"].append(code)
    ecrire(os.path.join(sortie, "pays.json"), pays_out)
    nb_pays = len(pays_out)
    del PAYS, pays_out

    # ---- Phase 3 : recherche (amorce) + finalisation des coureurs (puis libération RAM)
    recherche: Dict[str, List[Dict[str, Any]]] = {}

    def indexer(ent: Dict[str, Any]) -> None:
        mots = netutil.normalize(ent["n"]).split()
        for l in sorted({_lettre(m) for m in mots if len(m) >= 2}):
            recherche.setdefault(l, []).append(ent)

    for ent in EQ_RECH.values():
        indexer(ent)
    del EQ_RECH
    for ent in recherche_lignees:
        indexer(ent)
    del recherche_lignees
    for ent in H["recherche"]:
        indexer(ent)

    ordre_class = {"gc": 0, "stage": 1, "points": 2, "mountain": 3, "youth": 4}
    lettres: Dict[str, Dict[str, Any]] = {}
    nb_coureurs = len(COUR)
    nb_coureurs_wd = 0
    groupes: Dict[Tuple, List[str]] = collections.defaultdict(list)
    for cid in sorted(COUR):
        c = COUR[cid]
        st = c.pop("_stats")
        c["palmares"].sort(key=lambda x: (x["date"], x["race_id"], -ordre_class.get(x["classification"], 9), -x["rank"]), reverse=True)
        c["grands_tours"].sort(key=lambda x: (x["season"], x["course"]), reverse=True)
        c["saisons"] = dict(sorted(c["saisons"].items(), reverse=True))
        c["totaux"] = {"wins": st["wins"], "podiums": st["podiums"], "gc_wins": st["gc_wins"], "seasons": len(c["saisons"])}
        for k in ("palmares", "grands_tours"):
            if not c[k]:
                del c[k]
        hist = HISTORIQUE.get(cid)
        if hist:
            c["historique_uci"] = [[d, hist[d]] for d in sorted(hist)]
        if cid in H["attaches"]:
            c["palmares_historique"] = H["attaches"][cid]            # années absentes de nos données UCI ; source Wikidata (QID de l'édition)
            c["palmares_historique_source"] = "wikidata"
        wd = wikidata.fiche_wikidata(WD["coureurs"].get(cid), WD["images"])
        if wd:
            c["wikidata"] = wd
            nb_coureurs_wd += 1
        out = {k: c[k] for k in ("name", "nationality", "flag", "birth_date") if k in c}
        out.update({k: v for k, v in c.items() if k not in out})
        lettres.setdefault(_lettre(cid), {})[cid] = out
        if c.get("name"):
            groupes[(riders._nom_cle(c["name"]), c.get("nationality"))].append(cid)
            ys_c = sorted(int(y) for y in c["saisons"])
            if ys_c:
                indexer(_sans_vide({"n": c["name"], "t": "c", "id": cid, "f": c.get("flag"), "y": [ys_c[0], ys_c[-1]]}))

    derniere = annees[-1] if annees else None
    idx_coureurs: List[Dict[str, Any]] = []
    for lettre in sorted(lettres):
        contenu = lettres[lettre]
        ecrire(os.path.join(sortie, "coureurs", f"{lettre}.json"), contenu)
        for cid, f in contenu.items():
            if not re.search(r"[^\W_]", f.get("name") or ""):   # nom vide ou fait de ponctuation seule (« - - ») : pas de ligne dans l'annuaire
                continue
            sais = f["saisons"]
            ys = sorted(int(y) for y in sais)
            dern = sais[str(ys[-1])] if ys else {}
            rangs = [x["uci_rank"] for x in sais.values() if x.get("uci_rank") is not None]
            idx_coureurs.append(_sans_vide({
                "id": cid, "n": f["name"], "f": f.get("flag"), "nat": f.get("nationality"),
                "eq": dern.get("team"), "eqid": dern.get("equipe"), "s": [ys[0], ys[-1]] if ys else None,
                "v": f["totaux"]["wins"], "p": f["totaux"]["podiums"], "uci": min(rangs) if rangs else None,
                "fr": True if f.get("nationality") == "FRA" else None,
                "act": True if ys and ys[-1] == derniere else None,
                "photo": True if (f.get("wikidata") or {}).get("image") else None}))
    idx_coureurs.sort(key=lambda x: x["id"])
    ecrire(os.path.join(sortie, "coureurs", "index.json"), idx_coureurs)
    _nettoyer(os.path.join(sortie, "coureurs"), {f"{l}.json" for l in lettres} | {"index.json"})
    del idx_coureurs, lettres

    legers_fichiers: Dict[str, Dict[str, Any]] = {}
    for wid, fiche in H["legers"].items():
        legers_fichiers.setdefault(historique.fichier_leger(wid), {})[wid] = fiche
    for nom, contenu in sorted(legers_fichiers.items()):
        ecrire(os.path.join(sortie, "coureurs_historiques", f"{nom}.json"), contenu)
    _nettoyer(os.path.join(sortie, "coureurs_historiques"), {f"{n}.json" for n in legers_fichiers})
    nb_coureurs_hist = len(H["legers"])
    del legers_fichiers, COUR, HISTORIQUE, WD

    # ---- Phase 4 : finalisation des courses et ce_jour_la.json (puis libération RAM)
    nb_courses = len(COURSES)
    nb_editions_hist = H["rapport"].get("editions_historiques", 0)
    lettres_c: Dict[str, Dict[str, Any]] = {}
    for cle in sorted(COURSES):
        C = COURSES[cle]
        eds = sorted(C["editions"], key=lambda e: (e["season"], e.get("start_date") or "", e.get("race_id") or ""), reverse=True)
        vict_coureur: collections.Counter = collections.Counter()
        noms_coureur: Dict[str, str] = {}
        vict_pays: collections.Counter = collections.Counter()
        for e in eds:
            for p in e.get("podium") or []:
                if p["rank"] == 1:
                    if p.get("id"):         # une équipe (chrono par équipes) n'est pas un coureur
                        vict_coureur[p["id"]] += 1
                        noms_coureur[p["id"]] = p.get("name") or ""
                    if p.get("nat"):
                        vict_pays[p["nat"]] += 1
        fiche = {"noms": {n: sorted(s) for n, s in sorted(C["noms"].items())}, "pays": C["pays"]}
        if C["flag"]:
            fiche["flag"] = C["flag"]
        fiche["classes"] = dict(sorted(C["classes"].items(), reverse=True))
        if C["type"]:
            fiche["type"] = C["type"]
        fiche["editions"] = eds
        fiche["records"] = {
            "victoires_par_coureur": [_sans_vide({"id": rid, "name": noms_coureur[rid] or None, "wins": n})
                                       for rid, n in sorted(vict_coureur.items(), key=lambda kv: (-kv[1], noms_coureur[kv[0]], kv[0])) if n >= 2],
            "victoires_par_pays": dict(sorted(vict_pays.items(), key=lambda kv: (-kv[1], kv[0])))}
        hc = H["par_cle"].get(cle)
        if hc:
            fiche["historique"] = hc["historique"]               # statut : ok | non_attribue | conflit | inconnu (jamais tranché), source_qid = élément Wikidata
            fiche["historique_info"] = hc["info"]
            fiche["records_historique"] = hc["records"]          # UCI + historique, années couvertes mentionnées
        lettres_c.setdefault(_lettre(cle), {})[cle] = fiche
        dernier_nom = max(C["noms"].items(), key=lambda kv: (max(kv[1]), kv[0]))
        ys_r = sorted({y for s in C["noms"].values() for y in s})
        indexer(_sans_vide({"n": dernier_nom[0], "t": "r", "id": cle, "f": C.get("flag"), "y": [ys_r[0], ys_r[-1]]}))

    cat_ordre = {"WT": 0, "Pro": 1, "Champ.": 2, "FDJ": 3, ".1": 4, ".2": 5}
    ce_jour_la: Dict[str, List[Dict[str, Any]]] = collections.defaultdict(list)
    idx_courses: List[Dict[str, Any]] = []
    for lettre in sorted(lettres_c):
        contenu = lettres_c[lettre]
        ecrire(os.path.join(sortie, "courses", f"{lettre}.json"), contenu)
        for cle, f in contenu.items():
            eds = f["editions"]                                   # plus récente d'abord
            nom = max(f["noms"].items(), key=lambda kv: (max(kv[1]), kv[0]))[0]
            saisons_uci = sorted({e["season"] for e in eds})
            cl = f["classes"][max(f["classes"], key=int)] if f.get("classes") else None
            der = eds[0]
            vq = next((p for p in der.get("podium") or [] if p["rank"] == 1), None)
            h = [x["annee"] for x in (f.get("historique") or []) if x.get("annee")]
            idx_courses.append(_sans_vide({
                "k": cle, "n": nom, "pays": f["pays"], "f": f.get("flag"), "cl": cl,
                "cat": selection.categorie_classe(cl) if cl else None, "type": f.get("type"),
                "s": [saisons_uci[0], saisons_uci[-1]], "h": min(h) if h else None, "ed": len(eds),
                "der": _sans_vide({"saison": der["season"], "race_id": der.get("race_id"),
                                   "vainqueur": _sans_vide({"id": vq.get("id"), "nom": vq.get("name"),
                                                            "equipe": vq.get("equipe")}) if vq else None})}))
            cat_def = selection.categorie_classe(cl) if cl else None
            for ed in eds:
                d = ed.get("end_date") or ed.get("start_date") or ""
                w = next((p for p in (ed.get("podium") or ()) if p.get("rank") == 1), None)
                if len(d) >= 10 and d[:4].isdigit() and w:
                    cat = ed.get("category") or (selection.categorie_classe(ed["uci_class"]) if ed.get("uci_class") else cat_def)
                    ce_jour_la[d[5:10]].append(_sans_vide({
                        "an": int(d[:4]), "nom": nom, "k": cle, "pays": f["pays"],
                        "f": f.get("flag"), "cat": cat, "win": w.get("name"), "race_id": ed.get("race_id")}))
            for hh in f.get("historique") or ():
                if hh.get("statut") != "ok" or not hh.get("vainqueur"):
                    continue
                w = next((p for p in (hh.get("podium") or ()) if p.get("rang") == 1), None)
                d = hh.get("date") or ""
                if w and len(d) == 10 and d[:4].isdigit():
                    ce_jour_la[d[5:10]].append(_sans_vide({
                        "an": int(d[:4]), "nom": nom, "k": cle, "pays": f["pays"],
                        "f": f.get("flag"), "cat": cat_def, "win": w.get("name")}))
    idx_courses.sort(key=lambda x: x["k"])
    ecrire(os.path.join(sortie, "courses", "index.json"), idx_courses)
    _nettoyer(os.path.join(sortie, "courses"), {f"{l}.json" for l in lettres_c} | {"index.json"})
    for md in list(ce_jour_la):
        ce_jour_la[md].sort(key=lambda x: (cat_ordre.get(x.get("cat"), 6), -x["an"], x["nom"], x["k"]))
        ce_jour_la[md] = ce_jour_la[md][:6]
    ecrire(os.path.join(sortie, "ce_jour_la.json"), dict(sorted(ce_jour_la.items())))
    del idx_courses, lettres_c, ce_jour_la, COURSES, H

    # ---- Phase 5 : recherche (puis libération RAM) et index.json
    for l, lst in sorted(recherche.items()):
        lst.sort(key=lambda e: (netutil.normalize(e["n"]), e["t"], e["id"]))
        ecrire(os.path.join(sortie, "recherche", f"{l}.json"), lst)
    _nettoyer(os.path.join(sortie, "recherche"), {f"{l}.json" for l in recherche})
    del recherche

    # ---- index.json
    sources_txt = []
    arch = [a for a in annees if sources[a]["archive"]]
    cal = [a for a in annees if not sources[a]["archive"]]
    if arch:
        sources_txt.append(f"archives : saisons {arch[0]}-{arch[-1]} ({len(arch)})")
    if cal:
        sources_txt.append("calendrier : saisons " + ", ".join(str(a) for a in cal))
    if PRE2009["credits"]:
        bornes_h = f" ({PRE2009['annees'][0]}-{PRE2009['annees'][-1]})" if PRE2009["annees"] else ""
        sources_txt.append(f"base historique pré-2009{bornes_h} : {', '.join(PRE2009['credits'])}")
    index = {"generated_at": now,
             "compteurs": {"coureurs": nb_coureurs, "equipes_saisons": equipes_total,
                           "equipes_nationales": nationales, "courses": nb_courses, "editions": editions_total,
                           "saisons": len(annees), "pays": nb_pays,
                           "lignees": nb_lignees, "coureurs_wikidata": nb_coureurs_wd,
                           "coureurs_historiques": nb_coureurs_hist, "editions_historiques": nb_editions_hist},
             "saisons": annees, "saisons_archives": arch, "saisons_calendrier": cal,
             "grands_tours_par_saison": {str(a): gt_par_saison.get(a, []) for a in annees},
             "ce_jour_la": True,
             "sources": sources_txt,
             **({"sources_historiques": PRE2009["credits"]} if PRE2009["credits"] else {}),
             "limites": ["historique des épreuves (avant nos données UCI) : vainqueur et podium depuis Wikidata seul, séries prouvées (series_historiques.json), "
                         "statuts non_attribue / conflit conservés sans être tranchés",
                         "Wikidata : rapprochements stricts seulement (coureur : nom + date de naissance exacte ; équipe : code UCI + période + nom), "
                         "couverture partielle selon le cache entites/wikidata/ ; code_uci seulement si les coureurs classés de la saison portent un code unique"]}
    ecrire(os.path.join(sortie, "index.json"), index, ignore=("generated_at",))

    rapport.update({
        "duree_s": round(time.time() - t0, 1), "compteurs": index["compteurs"], "fichiers_modifies": fichiers_ecrits,
        "coherence": coherence, "grands_tours_par_saison": gt_par_saison, "anomalies": {k: v for k, v in anomalies.items() if v},
        "tailles": taille_entites(sortie), "inconnues": inconnues})
    # doublons possibles : même nom normalisé et même nationalité, identifiants différents (JAMAIS fusionnés)
    dup = sorted(sorted(v) for v in groupes.values() if len(v) > 1)
    if dup:
        rapport["anomalies"]["doublons_possibles"] = dup
    if verbose:
        print(f"[ENCYCLOPEDIE] {index['compteurs']} en {rapport['duree_s']} s ; {fichiers_ecrits} fichier(s) écrit(s)"
              f" ; cohérence riders.json : {coherence['ecarts']} écart(s) sur {coherence['coureurs_compares']}")
    return rapport


def _rids(fiche: Dict[str, Any]) -> Set[str]:
    return {x["rider_id"] for x in fiche.get("effectif") or ()}


def _mouvements(avant: Set[str], apres: Set[str]) -> Dict[str, List[str]]:
    """Différence d'effectif entre deux saisons : arrivées (dans `apres`, pas dans `avant`) et départs. Constaté dans nos données, à la saison
    près : un coureur peut avoir couru peu de jours, ou être absent de nos classements ; ce n'est pas un transfert officiel."""
    return {"arrivees": sorted(apres - avant), "departs": sorted(avant - apres)}


RENOMMEE_MIN_COUREURS = 5    # changement de nom en cours de saison : coureurs communs minimum…
RENOMMEE_PART = 0.6          # … et part minimale de l'effectif de l'équipe-saison sans code


def _soeurs_renommees_saison(equipes: Dict[str, Dict[str, Any]]) -> Dict[str, str]:
    """Calcule en O(E·R) la sœur renommée de chaque équipe-saison éligible d'une même saison
    (index inversé `rider_id -> [tids]` pour éviter le produit cartésien)."""
    rids_par_eq: Dict[str, Set[str]] = {
        tid: _rids(f) for tid, f in equipes.items() if not f.get("nationale")
    }
    par_coureur: Dict[str, List[str]] = collections.defaultdict(list)
    for tid, rids in rids_par_eq.items():
        for rid in rids:
            par_coureur[rid].append(tid)
    soeurs: Dict[str, str] = {}
    for tid, f in equipes.items():
        if f.get("nationale") or f.get("code_uci") or f.get("codes_uci"):
            continue
        a = rids_par_eq.get(tid)
        if not a or len(a) < RENOMMEE_MIN_COUREURS:
            continue
        communs: collections.Counter = collections.Counter()
        for rid in a:
            for t2 in par_coureur[rid]:
                if t2 != tid:
                    communs[t2] += 1
        cands = [(-c / len(a), t2) for t2, c in communs.items()
                 if c >= RENOMMEE_MIN_COUREURS and c / len(a) >= RENOMMEE_PART]
        if cands:
            soeurs[tid] = min(cands)[1]
    return soeurs


def _soeur_renommee(tid: str, equipes: Dict[str, Dict[str, Any]]) -> Optional[str]:
    """Équipe-saison de la MÊME saison qui porte le même effectif que `tid` (changement de nom en cours de saison), pour une équipe-saison
    sans code UCI ni sélection nationale : au moins RENOMMEE_MIN_COUREURS coureurs communs ET au moins RENOMMEE_PART de l'effectif de `tid` ;
    la sœur au plus fort recouvrement (égalité : id le plus petit) ; sinon None."""
    return _soeurs_renommees_saison(equipes).get(tid)


def _heriter_lignees_renommees(an: int, equipes: Dict[str, Dict[str, Any]], lignee_de: Dict[str, str],
                               lignees_eq: Dict[str, List[Tuple[int, str]]], eq_index: List[Dict[str, Any]],
                               soeurs: Optional[Dict[str, str]] = None,
                               eq_index_by_id: Optional[Dict[str, Dict[str, Any]]] = None) -> List[str]:
    """Changement de nom en cours de saison : une équipe-saison SANS lignée dont la sœur `_soeur_renommee` (même saison, même effectif) en a
    une la reprend (`lignee`, `lignee_par: "renommee"`, tables de construction et entrée d'index mises à jour). Renvoie les ids complétés."""
    if soeurs is None:
        soeurs = _soeurs_renommees_saison(equipes)
    if eq_index_by_id is None:
        eq_index_by_id = {t["id"]: t for t in eq_index}
    faits = []
    for tid, f in equipes.items():
        sr = None if f.get("lignee") else soeurs.get(tid)
        lig = sr and equipes[sr].get("lignee")
        if lig:
            f["lignee"] = lig
            f["lignee_par"] = "renommee"
            lignee_de[tid] = lig
            lignees_eq.setdefault(lig, []).append((an, tid))
            t = eq_index_by_id.get(tid)
            if t is not None:
                t["lignee"] = lig
            faits.append(tid)
    return faits


def _completer_equipes(eq_par_an: Dict[int, Dict[str, Dict[str, Any]]], lignee_de: Dict[str, str],
                       soeurs_par_an: Optional[Dict[int, Dict[str, str]]] = None) -> None:
    """Ajoute à chaque équipe-saison (en place) :
    - `meme_nom` : ids des AUTRES saisons portant exactement le même slug de libellé (id = `<slug>-<année>`), années croissantes. Aucune preuve de
      continuité (deux équipes homonymes peuvent n'avoir rien de commun) : l'interface l'affiche « même nom en … » ;
    - `mouvements` {arrivees, departs} (rider_id) seulement si l'équipe-saison de l'année précédente au même slug existe ET que les deux portent
      la même lignée Wikidata ; sinon absent (les lignées ont leurs propres mouvements, d'une saison présente à la suivante) ;
    - `renommee` : id de l'équipe-saison de la MÊME saison qui porte le même effectif (changement de nom en cours de saison : Trek - Segafredo
      -> Lidl-Trek 2023), seulement pour une équipe-saison sans code UCI : au moins RENOMMEE_MIN_COUREURS coureurs communs ET au moins
      RENOMMEE_PART de son effectif ; la sœur au plus fort recouvrement (égalité : id le plus petit). Sert au maillot de la saison."""
    par_slug: Dict[str, List[Tuple[int, str]]] = collections.defaultdict(list)
    for an, equipes in eq_par_an.items():
        for tid in equipes:
            par_slug[tid[:-(len(str(an)) + 1)]].append((an, tid))
    for an, equipes in eq_par_an.items():
        for tid, f in equipes.items():
            slug = tid[:-(len(str(an)) + 1)]
            autres = [t for a, t in sorted(par_slug[slug]) if a != an]
            if autres:
                f["meme_nom"] = autres
            q = lignee_de.get(tid)
            prec = f"{slug}-{an - 1}"
            if q and lignee_de.get(prec) == q and prec in eq_par_an.get(an - 1, {}):
                f["mouvements"] = _mouvements(_rids(eq_par_an[an - 1][prec]), _rids(f))
        soeurs = soeurs_par_an[an] if (soeurs_par_an and an in soeurs_par_an) else _soeurs_renommees_saison(equipes)
        for tid, sr in soeurs.items():
            equipes[tid]["renommee"] = sr


def _article_lignee(qid: str, lg: Dict[str, Any], brut: Optional[Dict[str, Any]], images: Dict[str, Any],
                    eq_par_an: Dict[int, Dict[str, Dict[str, Any]]], niveaux: List[str], pays: Optional[str],
                    anomalies: Dict[str, Any]) -> Dict[str, Any]:
    """`equipes/lignees/<QID>.json` : cache Wikidata de la lignée + ses équipes-saisons rattachées (contenu des fichiers `equipes/<année>.json`,
    sans recalcul) + mouvements d'effectif d'une saison présente à la suivante présente + totaux. Voir docs/SPEC.md §4.5."""
    wd = wikidata.fiche_lignee(brut, images)
    par_an: Dict[int, List[Tuple[str, Dict[str, Any]]]] = collections.defaultdict(list)
    for tid in lg["equipes"]:
        an = int(tid.rsplit("-", 1)[1])
        par_an[an].append((tid, eq_par_an[an][tid]))
    saisons: Dict[str, Any] = {}
    effectifs: Dict[int, Set[str]] = {}
    coureurs: Set[str] = set()
    victoires = 0
    gt_gagnes = 0
    for an in sorted(par_an, reverse=True):
        # plusieurs équipes-saisons de la même saison dans une lignée (variantes de libellé de slugs différents) : la plus active est
        # retenue, les autres sont listées dans `autres` ; l'effectif servant aux mouvements est l'union
        lst = sorted(par_an[an], key=lambda t: (-t[1]["totaux"]["jours"], t[0]))
        tid, f = lst[0]
        if len(lst) > 1:
            anomalies["lignee_plusieurs_equipes_meme_saison"].append(f"{qid} {an} {[t for t, _ in lst]}")
        eff = [_sans_vide({"rider_id": x["rider_id"], "n": x.get("name"), "f": x.get("flag"), "jours": x["jours"], "v": x["wins"]})
               for x in f["effectif"]]
        saisons[str(an)] = _sans_vide({
            "id": tid, "libelle": f["name"], "code_uci": f.get("code_uci"), "codes_uci": f.get("codes_uci"), "effectif": eff,
            "victoires": [{k: v[k] for k in ("date", "race_id", "course", "label", "classification", "rider_id") if k in v} for v in f["victoires"]],
            "grands_tours": f.get("grands_tours"), "totaux": f["totaux"],
            "autres": [t for t, _ in lst[1:]] or None})
        effectifs[an] = set().union(*(_rids(g) for _, g in lst))
        coureurs |= effectifs[an]
        victoires += sum(g["totaux"]["wins"] for _, g in lst)
        gt_gagnes += sum(1 for _, g in lst for v in (g.get("grands_tours") or {}).values() if v.get("rank") == 1)
    mouvements: Dict[str, Any] = {}
    annees = sorted(effectifs)
    for prec, an in zip(annees, annees[1:]):
        mouvements[str(an)] = dict(_mouvements(effectifs[prec], effectifs[an]), depuis=prec)
    nom = wd.get("libelle") or next(iter(saisons.values()))["libelle"]
    return _sans_vide({
        "qid": qid, "nom": nom, "noms": wd.get("noms"), "codes": wd.get("codes"), "pays": pays,
        "pays_nom": (wd.get("pays") or {}).get("libelle"), "cats": niveaux or None, "sitelinks": wd.get("sitelinks"), "logo": wd.get("logo"),
        "saisons": dict(sorted(saisons.items(), reverse=True)),
        "mouvements": dict(sorted(mouvements.items(), reverse=True)),
        "totaux_lignee": {"saisons": [annees[0], annees[-1]], "victoires": victoires, "coureurs": len(coureurs), "grands_tours_gagnes": gt_gagnes}})


def _annee_nom_actuel(noms: Any) -> Optional[int]:
    """Année de début du nom actuel d'une lignée (entrée P1448 sans fin, la plus récente) : le logo Wikidata (P154, non daté) n'est affiché
    dans la liste des participants que pour les saisons à partir de cette année. Aucun nom actuel daté : None (logo jamais affiché hors article)."""
    annees = [int(n["debut"][:4]) for n in (noms or []) if isinstance(n, dict) and not n.get("fin")
              and isinstance(n.get("debut"), str) and re.match(r"\d{4}", n["debut"])]
    return max(annees) if annees else None


def _nom_pays(code: str) -> Optional[str]:
    nom = PAYS_NOMS.get(code)
    if nom:
        return nom[0]
    h = pays.nom_historique(code)
    if h:
        return h
    sup = pays.table()["codes_actuels_supplementaires"].get(code)
    return sup.get("nom") if sup else None


def _drapeau_pays(S: _Saison, code: str) -> Optional[str]:
    c = collections.Counter(a.get("flag") for a in S.coureurs.values() if a.get("nationality") == code and a.get("flag"))
    return sorted(c.items(), key=lambda kv: (-kv[1], kv[0]))[0][0] if c else pays.drapeau(code)


def _lire_instantanes(archives_dir: str, annee: int, ajouter: Any) -> List[Dict[str, Any]]:
    """Instantanés du classement UCI d'une saison (`<archives_dir>/entites/classements/<année>/`, écrits par
    `collector.collecter_classements`, jamais par `construire`). Appelle `ajouter(rider_id brut, date, rang)` pour chaque ligne portant
    un rider_id et renvoie la liste [{date, raisons}] des instantanés lus (celle de index.json, restreinte aux fichiers lisibles)."""
    dossier = os.path.join(archives_dir, "entites", "classements", str(annee))
    index = collector._load(os.path.join(dossier, "index.json"), None)
    if not isinstance(index, list):
        return []
    lus = []
    for e in index:
        fiche = collector._load(os.path.join(dossier, str(e.get("fichier") or "")), None) if isinstance(e, dict) else None
        if not isinstance(fiche, dict) or not fiche.get("date"):
            continue
        for lg in fiche.get("lignes") or []:
            if isinstance(lg, list) and len(lg) >= 2 and lg[1] and isinstance(lg[0], int):
                ajouter(lg[1], fiche["date"], lg[0])
        lus.append({"date": fiche["date"], "raisons": e.get("raisons") or fiche.get("raisons") or []})
    return sorted(lus, key=lambda x: x["date"])


def _ecrire_si_change(chemin: str, data: Any, ignore: Tuple[str, ...] = ()) -> bool:
    """Écrit `data` seulement si son contenu diffère du fichier existant.

    Lorsque `ignore=()`, compare directement les octets JSON sérialisés avec le fichier
    sur disque (évite le double `json.load`).
    """
    if ignore:
        if isinstance(data, dict):
            return collector._dump_if_changed(chemin, data, ignore=ignore)
        if collector._load(chemin, None) == data:
            return False
        collector._dump(chemin, data)
        return True
    octets = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    try:
        with open(chemin, "rb") as f:
            if f.read() == octets:
                return False
    except OSError:
        pass
    os.makedirs(os.path.dirname(chemin), exist_ok=True)
    tmp = chemin + ".tmp"
    with open(tmp, "wb") as f:
        f.write(octets)
    os.replace(tmp, chemin)
    return True


def _nettoyer(dossier: str, garder: Set[str]) -> None:
    """Supprime les fichiers .json devenus inutiles (données dérivées)."""
    if os.path.isdir(dossier):
        for f in os.listdir(dossier):
            if f.endswith(".json") and f not in garder:
                os.remove(os.path.join(dossier, f))


def taille_entites(sortie: str) -> Dict[str, int]:
    """Octets par sous-dossier de `sortie` (+ « total » et « fichiers »)."""
    tailles: Dict[str, int] = {}
    total = n = 0
    for racine, _, fichiers in os.walk(sortie):
        for f in fichiers:
            t = os.path.getsize(os.path.join(racine, f))
            sous = os.path.relpath(racine, sortie)
            tailles[sous if sous != "." else "(racine)"] = tailles.get(sous if sous != "." else "(racine)", 0) + t
            total += t
            n += 1
    tailles["total"] = total
    tailles["fichiers"] = n
    return dict(sorted(tailles.items()))


# --------------------------------------------------------------------------- tests

# Couples (libellé brut d'équipe réellement présent dans les données -> slug `netutil.slugify`) : référence pour le miroir JS de index.html
# (docs/SPEC.md §4.5, « Id d'équipe-saison »). Piège : les lettres sans décomposition Unicode (ł, ß, ø, æ…) sont SUPPRIMÉES, pas translittérées.
COUPLES_SLUG = [
    ("Groupama - FDJ", "groupama-fdj"),
    ("Arkea-B&B Hotels", "arkea-b-b-hotels"),
    ("Team Dauner D&DQ | Akkon", "team-dauner-d-dq-akkon"),
    ("Amore E Vita | P:", "amore-e-vita-p"),
    ("Canel's - Java", "canel-s-java"),
    ("Akros - Excelsior - Thömus", "akros-excelsior-thomus"),
    ("Aviludo - Louletano - Loulé", "aviludo-louletano-loule"),
    ("7ELEVEN Cliqq - AIR21 by Roadbike Philippines", "7eleven-cliqq-air21-by-roadbike-philippines"),
    ("AP Hotels & Resorts /tavira/ SC Farense", "ap-hotels-resorts-tavira-sc-farense"),
    ("Pauwels Sauzen \u2013 Bingoal", "pauwels-sauzen-bingoal"),
    ("Lubelskie Perła Polski", "lubelskie-pera-polski"),
    ("RAD-NET OßWALD", "rad-net-owald"),
    ("Heizomat RAD-Net.de", "heizomat-rad-net-de"),
]


def _ligne(rid: str, rank: Optional[int], status: Optional[str] = None) -> Dict[str, Any]:
    return {"rank": rank, "status": status, "bib": None, "rider_id": rid, "time_s": None, "gap_s": None,
            "points": None, "bonus_s": None, "penalty_s": None, "uci_points": None}


def _course_test(cid: str, nom: str, pays: str, classe: str, cat: str, typ: str, debut: str, coureurs: Dict[str, Tuple],
                 stages: List[Tuple[Optional[int], str, List[Dict[str, Any]]]], final: Optional[Dict[str, Any]] = None,
                 statut: str = "finished", fin: Optional[str] = None) -> Dict[str, Any]:
    """Fiche de course minimale. coureurs : {rider_id: (nom, nationalité, flag, équipe, naissance)}."""
    return {"id": cid, "name": nom, "country": pays, "flag": pays[:2].lower(), "uci_class": classe, "category": cat,
            "race_type": typ, "start_date": debut, "end_date": fin or debut, "status": statut,
            "season": int(debut[:4]),
            "riders": {r: _sans_vide({"id": r, "name": v[0], "nationality": v[1], "flag": v[2], "is_french": v[1] == "FRA",
                                       "team": v[3], "birth_date": v[4]}) for r, v in coureurs.items()},
            "stages": [{"number": n, "date": d, "name": "Course" if n is None else f"Étape {n}", "results": {"stage": rows}}
                       for n, d, rows in stages],
            "final": final}


def _tests() -> None:
    import shutil

    # --- sélections nationales : règle documentée
    assert _est_nationale("France", ["FRA", "FRA"]) == "FRA"
    assert _est_nationale("France", ["FRA", "BEL"]) is None            # nom de pays mais coureurs d'autres nationalités
    assert _est_nationale("Great Britain", ["GBR"]) == "GBR" and _est_nationale("Hong Kong, China", ["HKG"]) == "HKG"
    assert _est_nationale("Cote D'ivoire", ["CIV"]) == "CIV" and _est_nationale("Türkiye", ["TUR"]) == "TUR"
    assert _est_nationale("Luxembourg Cycling Club", ["LUX"]) is None  # club : pas un nom de pays
    assert _est_nationale("Groupama - FDJ", ["FRA"]) is None and _est_nationale("Mula", ["INA"]) is None
    assert _est_nationale("Georgia", ["USA"]) is None                  # nom de pays, mauvaise nationalité
    assert _est_nationale("France", []) is None
    # --- grands tours : clés exactes, jamais de motif flou
    for nom, pays, gt in (("Tour de France", "FRA", "tour"), ("Giro d'Italia", "ITA", "giro"),
                          ("La Vuelta Ciclista a España", "ESP", "vuelta"), ("La Vuelta ciclista a España", "ESP", "vuelta")):
        cle = collector.cle_edition(nom, pays)
        assert _grand_tour(cle, {"race_type": "stage_race", "uci_class": "2.UWT", "status": "finished"}) == gt, nom
    fiche_gt = {"race_type": "stage_race", "uci_class": "2.UWT", "status": "finished"}
    saitama = collector.cle_edition("Tour de France Saitama Criterium", "JPN")
    assert _grand_tour(saitama, dict(fiche_gt, race_type="one_day", uci_class="1.1")) is None
    assert _grand_tour(saitama, fiche_gt) is None                      # même avec la classe : la clé n'est pas exacte
    assert _grand_tour("tour de france|FRA", dict(fiche_gt, uci_class="2.2")) is None
    assert _grand_tour("tour de france|FRA", dict(fiche_gt, status="in_progress")) is None
    assert _grand_tour(collector.cle_edition("Tour de France Femmes", "FRA"), fiche_gt) is None
    assert _grand_tour(collector.cle_edition("Giro Ciclistico d'Italia", "ITA"), fiche_gt) is None
    assert _lettre("abc") == "a" and _lettre("1x") == "_" and _lettre(None) == "_"

    P = lambda n, nat, eq, naiss: (n, nat, nat[:2].lower(), eq, naiss)   # noqa: E731
    dup, durand, lopez, martin, mart2 = ("dupont-jean-20000101", "durand-luc-19950505", "lopez-ana-19990909",
                                         "martin-paul-19990505", "gilet-nom-19900101")
    brut = "dupont-jean-2000"                       # même personne, orthographe sans jour : alias manuel
    alias_cr = {brut: dup}
    c_dup = P("Jean Dupont", "FRA", "Équipe A", "2000-01-01")
    c_dur = P("Luc Durand", "BEL", "Equipe A", "1995-05-05")           # même équipe, sans accent : même slug
    c_lop = P("Ana Lopez", "ESP", "Belgium", "1999-09-09")             # libellé « pays » mais coureurs ESP + BEL
    c_mar = P("Paul Martin", "FRA", "France", "1999-05-05")            # sélection nationale (tous FRA)
    c_gil = P("Nom Gilet", "FRA", "France", "1990-01-01")
    c_bel = P("Luc Durand", "BEL", "Belgium", "1995-05-05")

    def gc(*ids):
        return {"gc": [_ligne(r, i + 1) for i, r in enumerate(ids)]}
    tmp = tempfile.mkdtemp(prefix="encyclo_")
    try:
        A, D, OUT = (os.path.join(tmp, x) for x in ("archives", "data", "sortie"))
        os.makedirs(os.path.join(D, "races"))
        # 2023 : Tour de France (dup sous son identifiant BRUT), Saitama, faux Giro (2.1), championnat avec la sélection
        r1 = _course_test("uci-1", "Tour de France", "FRA", "2.UWT", "WT", "stage_race", "2023-07-01",
                          {brut: P("Jean Dupont", "FRA", "Équipe A", "2000-01-01"), durand: c_dur, lopez: c_lop, martin: c_mar},
                          [(1, "2023-07-01", [_ligne(durand, 1), _ligne(brut, 2), _ligne(martin, None, "DNF")]),
                           (2, "2023-07-02", [_ligne(brut, 1), _ligne(durand, 2), _ligne(lopez, 3)])],
                          gc(brut, durand, lopez), fin="2023-07-02")
        r2 = _course_test("uci-2", "Tour de France Saitama Criterium", "JPN", "1.1", ".1", "one_day", "2023-11-05",
                          {durand: c_dur}, [(None, "2023-11-05", [_ligne(durand, 1)])])
        r3 = _course_test("uci-3", "Giro d'Italia", "ITA", "2.1", ".1", "stage_race", "2023-05-01",
                          {durand: c_dur}, [(1, "2023-05-01", [_ligne(durand, 1)])], gc(durand))
        r4 = _course_test("uci-4", "Championnats nationaux", "FRA", "CN", "Champ.", "one_day", "2023-06-25",
                          {martin: c_mar, mart2: c_gil}, [(None, "2023-06-25", [_ligne(martin, 1), _ligne(mart2, 2)])])
        # 2024 : l'alias est CONTRADICTOIRE (les deux identifiants figurent) ; Tour de France gagné par dup (canonique)
        r5 = _course_test("uci-5", "Tour de France", "FRA", "2.UWT", "WT", "stage_race", "2024-07-01",
                          {dup: c_dup, durand: c_bel, brut: P("Jean Dupont", "FRA", "Équipe A", "2000-01-01")},
                          [(1, "2024-07-01", [_ligne(dup, 1), _ligne(durand, 2), _ligne(brut, 3)])], gc(dup, durand, brut))
        r6 = _course_test("uci-6", "Grand Prix Test", "BEL", "1.1", ".1", "one_day", "2024-03-01",
                          {durand: c_bel}, [(None, "2024-03-01", [_ligne(durand, 1)])])
        for an, courses, complet in ((2023, [r1, r2, r3, r4], True), (2024, [r5, r6], True)):
            for c in courses:
                collector._dump(os.path.join(A, str(an), "races", c["id"] + ".json"), c)
            collector._dump(os.path.join(A, str(an), "state.json"), {"complete": complet})
        ranking24 = {"name": "UCI World Ranking", "date": "2024-10-14", "source": "x", "rows": [
            {"rank": 3, "rider": "DUPONT Jean", "birth_date": "2000-01-01", "nationality": "FRA", "team": "Équipe A", "points": 321.5,
             "team_code": "EQA"},
            {"rank": 90, "rider": "INCONNU Zed", "birth_date": "1980-01-01", "nationality": "FRA", "team": "Equipe A", "points": 1, "team_code": "EQA"},
            {"rank": 91, "rider": "INCONNU Yan", "birth_date": "1981-01-01", "nationality": "FRA", "team": "Autre", "points": 1, "team_code": None}]}
        collector._dump(os.path.join(A, "2024", "ranking.json"), ranking24)
        collector._dump(os.path.join(A, "2024", "riders.json"), riders.build_riders([r5, r6], ranking24, season=2024))
        collector._dump(os.path.join(A, "2023", "riders.json"), riders.build_riders([r1, r2, r3, r4], None, season=2023))
        # Calendrier : saison 2025, course en cours (pas une édition), course finie ; classement du jour (sans riders-2025.json)
        r7 = _course_test("uci-7", "Tour de France", "FRA", "2.UWT", "WT", "stage_race", "2025-07-05",
                          {dup: c_dup, durand: c_bel}, [(1, "2025-07-05", [_ligne(dup, 1), _ligne(durand, 2)])],
                          None, statut="in_progress")
        r8 = _course_test("uci-8", "Grand Prix Test", "BEL", "1.1", ".1", "one_day", "2025-03-01",
                          {dup: c_dup, durand: c_bel}, [(None, "2025-03-01", [_ligne(durand, 1), _ligne(dup, 2)])])
        for c in (r7, r8):
            collector._dump(os.path.join(D, "races", c["id"] + ".json"), c)
        collector._dump(os.path.join(D, "index-2025.json"), {"races": [{"id": "uci-7"}, {"id": "uci-8"}]})
        collector._dump(os.path.join(D, "ranking.json"), {"name": "UCI World Ranking", "date": "2025-11-10", "source": "x",
                                                          "season": 2025, "rows": [{"rank": 7, "rider": "DURAND Luc", "birth_date": "1995-05-05",
                                                                                    "nationality": "BEL", "points": 99},
                                                                                   {"rank": 80, "rider": "ZED Un", "birth_date": "1980-01-01", "team": "Équipe A", "team_code": "A1"},
                                                                                   {"rank": 81, "rider": "ZED Deux", "birth_date": "1981-01-01", "team": "EQUIPE A", "team_code": "A2"}]})
        # cache Wikidata simulé (écrit par wikidata.run_wikidata en production)
        wdc = os.path.join(OUT, "wikidata")
        collector._dump(os.path.join(wdc, "coureurs.json"), {
            dup: {"qid": "Q9001", "verifie": "2026-11-01", "lieu": {"qid": "Q9100", "libelle": "Test-sur-Mer"}, "taille": 1.8, "image": "A.jpg",
                  "sitelinks": {"fr": "Jean Dupont"}, "equipes": [{"qid": "Q8001", "debut": "2019", "precision_debut": "annee"}]},
            durand: {"qid": None, "verifie": "2026-11-01", "raison": "aucune"}})
        collector._dump(os.path.join(wdc, "images.json"), {
            "A.jpg": {"url": "https://x.example/a.jpg", "page": "https://x.example/p", "auteur": "Auteur", "licence": "CC0", "verifie": "2026-11-01"},
            "L.svg": {"url": "https://x.example/l.svg", "page": "https://x.example/lp", "licence": "Public domain", "verifie": "2026-11-01"}})   # licence sans lien
        collector._dump(os.path.join(wdc, "equipes.json"), {
            "equipe-a-2024": {"qid": "Q8001", "preuve": "p", "verifie": "2026-11-01"}, "equipe-a-2025": {"qid": "Q8001", "preuve": "p", "verifie": "2026-11-01"},
            "belgium-2025": {"qid": None, "raison": "aucune", "verifie": "2026-11-01"}})
        collector._dump(os.path.join(wdc, "lignees.json"), {"Q8001": {"libelle": "Équipe Alpha (lignée)", "noms": [{"nom": "Equipe A", "debut": "2019"}],
                                                                   "logo": "L.svg", "verifie": "2026-11-01",
                                                                   "pays": {"qid": "Q142", "libelle": "France"}, "classes": ["UCI ProTeam", "UCI ProTeam"]}})
        # historique du classement UCI (E1c) : instantanés écrits par collector.collecter_classements ; alias appliqués saison par saison
        cl = os.path.join(A, "entites", "classements")
        collector._dump(os.path.join(cl, "2023", "2023-06-06.json"), {"date": "2023-06-06", "nom": "UCI World Ranking", "moment_id": 1, "raisons": ["après Tour"],
                                                                      "lignes": [[3, brut, 120.5, "EQA"], [8, durand, 80, None], [9, None, 70, None]]})
        collector._dump(os.path.join(cl, "2023", "index.json"), [{"date": "2023-06-06", "raisons": ["fin de mois", "après Tour"], "fichier": "2023-06-06.json"},
                                                                 {"date": "2023-07-04", "raisons": ["fin de mois"], "fichier": "2023-07-04.json"}])   # fichier absent : ignoré
        collector._dump(os.path.join(cl, "2024", "2024-03-05.json"), {"date": "2024-03-05", "nom": "UCI World Ranking", "moment_id": 2, "raisons": ["fin de mois"],
                                                                      "lignes": [[5, dup, 100, "EQA"], [9, durand, 60, None], [12, "inconnu-zz-19900101", 50, None]]})
        collector._dump(os.path.join(cl, "2024", "2024-02-06.json"), {"date": "2024-02-06", "nom": "UCI World Ranking", "moment_id": 3, "raisons": ["fin de mois"],
                                                                      "lignes": [[7, dup, 90, "EQA"], [4, brut, 95, None]]})
        collector._dump(os.path.join(cl, "2024", "index.json"), [{"date": "2024-02-06", "raisons": ["fin de mois"], "fichier": "2024-02-06.json"},
                                                                 {"date": "2024-03-05", "raisons": ["fin de mois"], "fichier": "2024-03-05.json"}])
        rap = construire(A, D, OUT, now="2026-01-01T00:00:00Z", alias_coureurs=alias_cr, alias_courses={}, verbose=False)
        L = lambda p: collector._load(os.path.join(OUT, p), None)   # noqa: E731
        assert rap["saisons"] == [2023, 2024, 2025] and rap["inconnues"] == 0
        assert rap["coherence"]["ecarts"] == 0 and rap["coherence"]["coureurs_compares"] >= 6, rap["coherence"]
        # grands tours : 1 par saison finie, ni Saitama ni faux Giro, pas la course en cours
        assert rap["grands_tours_par_saison"] == {2023: ["tour:uci-1"], 2024: ["tour:uci-5"], 2025: []}, rap["grands_tours_par_saison"]
        # alias : en 2023 l'identifiant brut devient canonique ; en 2024 contradiction -> brut conservé à part (rien fusionné)
        cd = L("coureurs/d.json")
        assert dup in cd
        d = cd[dup]
        assert d["historique_uci"] == [["2023-06-06", 3], ["2024-02-06", 7], ["2024-03-05", 5]], d["historique_uci"]   # trié ; 2023 : brut -> canonique
        assert cd[brut]["historique_uci"] == [["2024-02-06", 4]]                                                         # 2024 : contradiction, rien fusionné
        assert L("coureurs/d.json")[durand]["historique_uci"] == [["2023-06-06", 8], ["2024-03-05", 9]]
        assert "historique_uci" not in L("coureurs/m.json")[next(iter(L("coureurs/m.json")))]       # coureur sans instantané : champ absent
        assert L("saisons/2023.json")["instantanes_uci"] == [{"date": "2023-06-06", "raisons": ["fin de mois", "après Tour"]}]
        assert [e["date"] for e in L("saisons/2024.json")["instantanes_uci"]] == ["2024-02-06", "2024-03-05"] and "instantanes_uci" not in L("saisons/2025.json")
        assert set(d["saisons"]) == {"2025", "2024", "2023"} and list(d["saisons"]) == ["2025", "2024", "2023"]
        assert brut in cd and list(cd[brut]["saisons"]) == ["2024"]       # contradiction 2024 : identifiant brut non fusionné
        assert any("ignoré en 2024" in w for w in rap["anomalies"]["alias_ignores"])
        # palmarès (victoires + podiums) et grands tours du coureur canonique
        gt = {(x["season"], x["course"]): x for x in d["grands_tours"]}
        assert gt[(2023, "tour")]["rank"] == 1 and gt[(2024, "tour")]["rank"] == 1 and len(d["grands_tours"]) == 2
        p0 = d["palmares"][0]
        assert p0["season"] == 2025 and p0["rank"] == 1 and p0["race_id"] == "uci-7" and p0["label"] == "Étape 1"   # étape d'une course en cours
        p1 = d["palmares"][1]
        assert p1["race_id"] == "uci-8" and p1["rank"] == 2 and p1["course"] == "grand prix test|BEL" and p1["category"] == ".1"
        assert [x["date"] for x in d["palmares"]] == sorted((x["date"] for x in d["palmares"]), reverse=True)
        assert d["totaux"] == {"wins": 3, "podiums": 5, "gc_wins": 2, "seasons": 3}, d["totaux"]
        # classement UCI : riders.json (2024), ranking.json du jour (2025, rapprochement par nom/date)
        assert d["saisons"]["2024"]["uci_rank"] == 3 and d["saisons"]["2024"]["uci_points"] == 321.5
        assert "uci_rank" not in d["saisons"]["2025"]
        du = cd[durand]
        assert du["saisons"]["2025"]["uci_rank"] == 7 and "uci_rank" not in du["saisons"]["2024"]
        # équipes : slug sans accent -> « Équipe A » et « Equipe A » fusionnées ; sélection nationale marquée, « Belgium » non
        e23 = L("equipes/2023.json")
        assert set(e23) == {"equipe-a-2023", "belgium-2023", "france-2023"}, set(e23)
        assert e23["france-2023"]["nationale"] is True and e23["france-2023"]["pays"] == "FRA"
        assert "nationale" not in e23["belgium-2023"] and "nationale" not in e23["equipe-a-2023"]
        assert e23["equipe-a-2023"]["libelles"] == ["Equipe A", "Équipe A"]
        eff = {x["rider_id"]: x for x in e23["equipe-a-2023"]["effectif"]}
        assert eff[dup]["jours"] == 2 and eff[durand]["wins"] == 3 and eff[durand]["jours"] == 4, eff   # étape 1 + Saitama + faux Giro
        assert e23["equipe-a-2023"]["totaux"]["gc_wins"] == 2 and e23["equipe-a-2023"]["grands_tours"]["tour"]["rank"] == 1
        assert "code_uci" not in e23["equipe-a-2023"] and "lignee" not in e23["equipe-a-2023"]      # 2023 : pas de classement, pas de cache
        # code UCI : slug identique (« Équipe A » / « Equipe A »), code unique ; plusieurs codes (Équipe A 2025) : absent + anomalie
        e24, e25 = L("equipes/2024.json"), L("equipes/2025.json")
        assert e24["equipe-a-2024"]["code_uci"] == "EQA" and "code_uci" not in e24["belgium-2024"], e24
        assert "code_uci" not in e25["equipe-a-2025"] and any("A1" in x and "A2" in x for x in rap["anomalies"]["code_uci_multiple"])
        assert e25["equipe-a-2025"]["codes_uci"] == ["A1", "A2"] and "codes_uci" not in e24["equipe-a-2024"]           # liste seulement si plusieurs
        # changement de nom en cours de saison : même effectif (>= 5 coureurs communs et >= 60 % de l'effectif), seulement sans code UCI
        eff = lambda ids: [{"rider_id": r} for r in ids]
        ep = {2023: {"trek-segafredo-2023": {"effectif": eff("abcdefg")}, "lidl-trek-2023": {"code_uci": "LTK", "effectif": eff("abcdefgh")},
                     "autre-2023": {"effectif": eff("abcdxyz")}, "codee-2023": {"code_uci": "XX", "effectif": eff("abcdefg")},
                     "peu-2023": {"effectif": eff("abcd")}}}
        _completer_equipes(ep, {})
        # héritage de la lignée par l'équipe-saison renommée en cours de saison (même effectif), jamais par une équipe qui a un code
        eq_h = {"ancien-nom-2023": {"effectif": [{"rider_id": f"r{i}"} for i in range(6)]},
                "nouveau-nom-2023": {"code_uci": "NNM", "lignee": "Q77", "effectif": [{"rider_id": f"r{i}"} for i in range(8)]},
                "autre-2023": {"code_uci": "AUT", "effectif": [{"rider_id": f"r{i}"} for i in range(3)]},
                "sans-soeur-2023": {"effectif": [{"rider_id": f"z{i}"} for i in range(6)]}}
        ld, le, ix = {"nouveau-nom-2023": "Q77"}, {"Q77": [(2023, "nouveau-nom-2023")]}, [{"id": "ancien-nom-2023"}, {"id": "sans-soeur-2023"}]
        assert _heriter_lignees_renommees(2023, eq_h, ld, le, ix) == ["ancien-nom-2023"]
        assert eq_h["ancien-nom-2023"]["lignee"] == "Q77" and eq_h["ancien-nom-2023"]["lignee_par"] == "renommee"
        assert ld["ancien-nom-2023"] == "Q77" and (2023, "ancien-nom-2023") in le["Q77"] and ix[0]["lignee"] == "Q77"
        assert "lignee" not in eq_h["sans-soeur-2023"] and "lignee" not in eq_h["autre-2023"] and "lignee" not in ix[1]
        assert ep[2023]["trek-segafredo-2023"]["renommee"] == "codee-2023"      # 100 % avec codee (7/7) > 100 %… égalité -> id le plus petit
        assert "renommee" not in ep[2023]["lidl-trek-2023"] and "renommee" not in ep[2023]["codee-2023"]   # a un code : rien
        assert "renommee" not in ep[2023]["autre-2023"] and "renommee" not in ep[2023]["peu-2023"]         # 4 communs / moins de 5 coureurs
        assert "code_uci" not in e24.get("autre-2024", {})                                              # TeamCode vide : absent
        # Wikidata : lignée et fiche coureur lues dans le cache (null : rien) ; logo sans licence lisible : absent
        assert e24["equipe-a-2024"]["lignee"] == "Q8001" and e25["equipe-a-2025"]["lignee"] == "Q8001" and "lignee" not in e25["belgium-2025"]
        lg = L("equipes/lignees.json")
        assert lg == {"Q8001": {"libelle": "Équipe Alpha (lignée)", "noms": [{"nom": "Equipe A", "debut": "2019"}],
                                "equipes": ["equipe-a-2025", "equipe-a-2024"], "saisons": [2024, 2025],
                                "pays": {"qid": "Q142", "libelle": "France"}, "classes": ["UCI ProTeam", "UCI ProTeam"],
                                "logo": {"url": "https://x.example/l.svg", "page": "https://x.example/lp", "licence": "Public domain"}}}, lg   # sans licence_url
        wd = cd[dup]["wikidata"]
        assert wd["qid"] == "Q9001" and wd["lieu"]["libelle"] == "Test-sur-Mer" and wd["taille"] == 1.8 and wd["wikipedia"] == {"fr": "Jean Dupont"}
        assert wd["image"] == {"url": "https://x.example/a.jpg", "page": "https://x.example/p", "auteur": "Auteur", "licence": "CC0"}
        assert "wikidata" not in cd[durand] and rap["compteurs"]["lignees"] == 1 and rap["compteurs"]["coureurs_wikidata"] == 1
        assert any(e["t"] == "l" and e["id"] == "Q8001" and e["y"] == [2024, 2025] for e in L("recherche/l.json"))
        assert d["saisons"]["2023"]["equipe"] == "equipe-a-2023" and d["saisons"]["2023"]["team"] in ("Equipe A", "Équipe A")
        # un coureur dans la sélection nationale ET dans un club : équipe principale = le club (pas la sélection)
        assert L("coureurs/m.json")[martin]["saisons"]["2023"]["equipe"] == "france-2023"   # seule équipe connue
        idx = L("equipes/index.json")
        assert idx == sorted(idx, key=lambda t: (-t["season"], t["name"], t["id"])) and any(t.get("nationale") for t in idx)
        # index compacts (pages de liste) : équipes (cat / pays de Wikidata), lignées, coureurs, courses
        assert next(t for t in idx if t["id"] == "equipe-a-2025")["cat"] == "Pro" and next(t for t in idx if t["id"] == "equipe-a-2025")["pays"] == "FRA"
        assert next(t for t in idx if t["id"] == "equipe-a-2024")["lignee"] == "Q8001" and "cat" not in next(t for t in idx if t["id"] == "equipe-a-2023")
        assert all("cat" not in t and "pays" not in t for t in idx if not t.get("lignee") and not t.get("nationale"))
        assert next(t for t in idx if t.get("nationale"))["pays"] in PAYS_NOMS
        assert L("equipes/lignees_index.json") == {"Q8001": {"n": "Équipe Alpha (lignée)", "s": [2024, 2025], "eq": ["equipe-a-2025", "equipe-a-2024"],
                                                             "cat": "Pro", "pays": "FRA", "pays_nom": "France", "logo_depuis": 2019,
                                                             "logo": {"url": "https://x.example/l.svg", "page": "https://x.example/lp", "licence": "Public domain"}}}
        assert _annee_nom_actuel([{"nom": "A", "debut": "2005", "fin": "2010"}, {"nom": "B", "debut": "2011-03-01"}]) == 2011
        assert _annee_nom_actuel([{"nom": "A", "debut": "2005", "fin": "2010"}]) is None and _annee_nom_actuel(None) is None
        for _lib, _slug in COUPLES_SLUG:
            assert netutil.slugify(_lib) == _slug, (_lib, netutil.slugify(_lib), _slug)
        assert netutil.slugify("") == "" and netutil.slugify(None) == "" and netutil.slugify("  --  ") == ""
        # R2a : article de lignée (`equipes/lignees/<QID>.json`), `meme_nom`, `mouvements`, `lignee` dans la saison du coureur
        al = L("equipes/lignees/Q8001.json")
        assert al["nom"] == "Équipe Alpha (lignée)" and al["pays"] == "FRA" and al["pays_nom"] == "France" and al["cats"] == ["Pro"] and "sitelinks" not in al
        assert al["logo"]["licence"] == "Public domain" and list(al["saisons"]) == ["2025", "2024"] and al["saisons"]["2024"]["code_uci"] == "EQA"
        assert al["saisons"]["2024"]["effectif"][0] == {"rider_id": dup, "n": "Jean Dupont", "f": "fr", "jours": 1, "v": 1}
        assert al["saisons"]["2024"]["victoires"] == e24["equipe-a-2024"]["victoires"] and al["saisons"]["2024"]["grands_tours"] == e24["equipe-a-2024"]["grands_tours"]
        assert al["mouvements"] == {"2025": {"arrivees": [], "departs": [brut], "depuis": 2024}}, al["mouvements"]   # 2024 = première saison de la lignée : pas de mouvements
        assert al["totaux_lignee"] == {"saisons": [2024, 2025], "victoires": 2, "coureurs": 2, "grands_tours_gagnes": 1}, al["totaux_lignee"]
        assert e25["equipe-a-2025"]["mouvements"] == {"arrivees": [], "departs": [brut]} and "mouvements" not in e24["equipe-a-2024"]   # 2023 sans lignée
        assert e25["equipe-a-2025"]["meme_nom"] == ["equipe-a-2023", "equipe-a-2024"] and e25["belgium-2025"]["meme_nom"] == ["belgium-2023", "belgium-2024"]
        assert L("coureurs/d.json")[dup]["saisons"]["2025"]["lignee"] == "Q8001" and "lignee" not in L("coureurs/d.json")[dup]["saisons"]["2023"]
        assert os.listdir(os.path.join(OUT, "equipes", "lignees")) == ["Q8001.json"]
        # toute référence d'équipe d'une saison de coureur existe dans le fichier d'équipes de la même saison (sélections nationales comprises)
        for lettre in os.listdir(os.path.join(OUT, "coureurs")):
            if len(lettre) == 6 and lettre != "index.json":
                for _cid, _c in L(f"coureurs/{lettre}").items():
                    for _an, _s in _c["saisons"].items():
                        for _t in ([_s["equipe"]] if "equipe" in _s else []) + _s.get("equipes", []):
                            assert _t in L(f"equipes/{_an}.json"), (_cid, _an, _t)
        assert [_niveau_equipe(x) for x in ("UCI WorldTeam", "UCI ProTeam", "UCI Professional Continental Team", "équipe continentale",
                                            "UCI Women's ProTeam", "équipe de club", "Groupe Sportif II")] == ["WT", "Pro", "Pro", "Cont", None, None, None]
        assert _niveaux_lignee(["équipe continentale", "UCI ProTeam", "UCI ProTeam"]) == ["Pro", "Cont"] and _niveaux_lignee([]) == []
        assert _code_pays_wikidata({"libelle": "France"}) == "FRA" and _code_pays_wikidata({"libelle": "Atlantide"}) is None and _code_pays_wikidata(None) is None
        ic = L("coureurs/index.json")
        assert ic == sorted(ic, key=lambda x: x["id"]) and len({x["id"] for x in ic}) == len(ic) and "index" not in {x["id"] for x in ic}
        i_dup = next(x for x in ic if x["id"] == dup)
        assert i_dup["n"] == "Jean Dupont" and i_dup["s"][0] <= i_dup["s"][1] and i_dup["v"] == cd[dup]["totaux"]["wins"] and i_dup["photo"] is True
        assert i_dup["eqid"] == cd[dup]["saisons"][str(i_dup["s"][1])]["equipe"] and (i_dup.get("fr") is True) == (cd[dup].get("nationality") == "FRA")
        assert all(("act" in x) == (x["s"][1] == max(rap["saisons"])) and (x["id"] == dup) == ("photo" in x) for x in ic)
        icc = L("courses/index.json")
        assert icc == sorted(icc, key=lambda x: x["k"]) and "index" not in {x["k"] for x in icc}
        i_tdf = next(x for x in icc if x["k"] == "tour de france|FRA")
        assert i_tdf["n"] == "Tour de France" and i_tdf["pays"] == "FRA" and i_tdf["cl"] == "2.UWT" and i_tdf["cat"] == "WT" and i_tdf["ed"] == 2 and i_tdf["s"] == [2023, 2024]
        assert i_tdf["der"] == {"saison": 2024, "race_id": L("courses/t.json")["tour de france|FRA"]["editions"][0]["race_id"], "vainqueur": {"id": dup, "nom": "Jean Dupont"}} and "h" not in i_tdf, i_tdf
        # courses : Tour de France 2023-2025 (la course en cours 2025 n'est pas une édition), records
        cc = L("courses/t.json")["tour de france|FRA"]
        assert [e["season"] for e in cc["editions"]] == [2024, 2023] and cc["noms"] == {"Tour de France": [2023, 2024]}
        assert [p["id"] for p in cc["editions"][0]["podium"]] == [dup, durand, brut]
        assert cc["records"]["victoires_par_coureur"] == [{"id": dup, "name": "Jean Dupont", "wins": 2}]   # alias 2023 + canonique 2024
        assert cc["records"]["victoires_par_pays"] == {"FRA": 2} and cc["classes"] == {"2024": "2.UWT", "2023": "2.UWT"}
        gp = L("courses/g.json")["grand prix test|BEL"]
        assert [e["season"] for e in gp["editions"]] == [2025, 2024]
        assert gp["records"]["victoires_par_coureur"] == [{"id": durand, "name": "Luc Durand", "wins": 2}]
        assert "tour de france saitama criterium|JPN" in L("courses/t.json")
        # saisons, pays
        s23 = L("saisons/2023.json")
        assert s23["courses"] == {"total": 4, "par_categorie": {".1": 2, "Champ.": 1, "WT": 1}} and s23["victoires_francaises"] == 2
        assert s23["source"] == "archives" and L("saisons/2025.json")["source"] == "calendrier"
        assert L("saisons/2025.json")["courses"]["en_cours"] == 1 and L("saisons/2025.json")["classement_uci"]["present"] is True
        assert L("saisons/2024.json")["classement_uci"]["final"] is True
        py = L("pays.json")
        assert py["FRA"]["nom"] == "France" and py["FRA"]["saisons"]["2023"]["coureurs"] == 3 and py["BEL"]["meilleurs"][0]["id"] == durand
        # recherche : 1re lettre de CHAQUE mot (≥ 2 lettres)
        rj = [e["n"] for e in L("recherche/j.json")], [e["n"] for e in L("recherche/d.json")]
        assert "Jean Dupont" in rj[0] and "Jean Dupont" in rj[1] and "Tour de France" in rj[1]   # « de » -> d
        assert {e["t"] for e in L("recherche/t.json")} >= {"r"} and any(e["t"] == "e" for e in L("recherche/e.json"))
        assert all(set(e) <= {"n", "t", "id", "f", "y", "nat"} for lst in (L("recherche/d.json"),) for e in lst)
        ix = L("index.json")
        assert ix["compteurs"]["editions"] == rap["compteurs"]["editions"] == 8 - 1 and ix["saisons_calendrier"] == [2025]
        assert ix.get("ce_jour_la") is True and not any("E1c" in x for x in ix["limites"]), ix["limites"]
        cjl = L("ce_jour_la.json")
        assert isinstance(cjl, dict) and all(len(v) <= 6 for v in cjl.values())
        assert any(x["k"] == "tour de france|FRA" and x["an"] == 2024 for x in cjl.get("07-01", [])), cjl
        # déterminisme et écriture seulement si changement
        avant = {}
        for racine, _, fs in os.walk(OUT):
            for f in fs:
                avant[os.path.join(racine, f)] = open(os.path.join(racine, f), "rb").read()
        rap2 = construire(A, D, OUT, now="2027-01-01T00:00:00Z", alias_coureurs=alias_cr, alias_courses={}, verbose=False)
        apres = {}
        for racine, _, fs in os.walk(OUT):
            for f in fs:
                apres[os.path.join(racine, f)] = open(os.path.join(racine, f), "rb").read()
        assert rap2["fichiers_modifies"] == 0 and avant == apres, "la deuxième génération doit être identique (aucune réécriture)"
        # historique (cache Wikidata de palmarès) : années absentes de nos éditions UCI seulement, coureurs légers, palmarès rattaché, records séparés
        collector._dump(os.path.join(OUT, "historique", "editions", "t.json"), {"tour de france|FRA": [
            {"annee": 1903, "qid": "Q101", "vainqueur": "Q1", "podium": [{"rang": 1, "qid": "Q1"}, {"rang": 2, "qid": "Q2"}], "statut": "ok",
             "wikipedia": {"fr": "Tour de France 1903"}, "verifie": "2026-11-16"},
            {"annee": 1999, "qid": "Q102", "podium": [{"rang": 2, "qid": "Q2"}], "statut": "non_attribue", "detail": {"p2321": ["Q1"]}, "verifie": "2026-11-16"},
            {"annee": 2023, "qid": "Q103", "vainqueur": "Q1", "podium": [{"rang": 1, "qid": "Q1"}], "statut": "ok", "verifie": "2026-11-16"}]})
        collector._dump(os.path.join(OUT, "historique", "coureurs.json"), {
            "Q1": {"nom": "Eddy Test", "nationalite": "BEL", "naissance": "1945-06-17", "naissance_precision": "jour", "verifie": "2026-11-16"},
            "Q2": {"nom": "Jean Dupont", "rider_id": brut, "verifie": "2026-11-16"}})
        rap_h = construire(A, D, OUT, now="2026-01-01T00:00:00Z", alias_coureurs=alias_cr, alias_courses={}, verbose=False)
        cc = L("courses/t.json")["tour de france|FRA"]
        assert [h["annee"] for h in cc["historique"]] == [1999, 1903], cc["historique"]            # 2023 : déjà dans nos éditions UCI
        h1903 = cc["historique"][1]
        assert h1903["vainqueur"] == "wd-Q1" and h1903["source_qid"] == "Q101" and h1903["podium"][1]["id"] == dup, h1903        # Q2 rattaché à dup (alias)
        assert cc["historique"][0]["statut"] == "non_attribue" and cc["historique"][0]["detail"]["p2321"] == [{"id": "wd-Q1", "name": "Eddy Test", "nat": "BEL", "flag": "be"}]
        assert cc["historique_info"] == {"source": "wikidata", "annees": [1903, 1999], "editions": 2}
        assert cc["records"]["victoires_par_coureur"] == [{"id": dup, "name": "Jean Dupont", "wins": 2}]                # records UCI inchangés
        assert cc["records_historique"]["annees_couvertes"] == [1903, 2024] and cc["records_historique"]["non_attribuees"] == 1
        assert {"id": "wd-Q1", "name": "Eddy Test", "wins": 1} not in cc["records_historique"]["victoires_par_coureur"]       # 1 victoire : sous le seuil
        lg = L("coureurs_historiques/01.json")["wd-Q1"]
        assert lg["name"] == "Eddy Test" and lg["birth_date"] == "1945-06-17" and lg["totaux"] == {"wins": 1, "podiums": 1} and lg["source"] == "wikidata", lg
        assert L("coureurs/d.json")[dup]["palmares_historique"] == [{"annee": 1999, "course": "tour de france|FRA", "rang": 2, "source_qid": "Q102"},
                                                                   {"annee": 1903, "course": "tour de france|FRA", "rang": 2, "source_qid": "Q101"}]
        assert L("coureurs/d.json")[dup]["palmares_historique_source"] == "wikidata" and "palmares_historique" not in L("coureurs/m.json")[martin]
        assert {"n": "Eddy Test", "t": "c", "id": "wd-Q1", "f": "be", "y": [1903, 1903]} in L("recherche/e.json")
        assert L("index.json")["compteurs"]["coureurs_historiques"] == 1 and rap_h["historique"]["editions_historiques"] == 2
        shutil.rmtree(os.path.join(OUT, "historique"))
        construire(A, D, OUT, now="2026-01-01T00:00:00Z", alias_coureurs=alias_cr, alias_courses={}, verbose=False)
        assert not os.path.exists(os.path.join(OUT, "coureurs_historiques", "01.json")) and "historique" not in L("courses/t.json")["tour de france|FRA"]
        # fichier devenu inutile : supprimé
        collector._dump(os.path.join(OUT, "coureurs", "zz.json"), {"x": 1})
        os.remove(os.path.join(A, "2023", "races", "uci-4.json"))
        construire(A, D, OUT, now="2026-01-01T00:00:00Z", alias_coureurs=alias_cr, alias_courses={}, verbose=False)
        assert not os.path.exists(os.path.join(OUT, "coureurs", "zz.json"))
        # sommes par course = agrégation de la saison entière (même définitions que riders.json)
        tout = riders._agreger([r1, r2, r3, r4])
        assert {k: v for k, v in tout[durand]["stats"].items() if v} == L("coureurs/d.json")[durand]["saisons"]["2023"]["stats"]
        # alias de courses : une clé source rejoint la clé canonique
        construire(A, D, OUT, now="2026-01-01T00:00:00Z", alias_coureurs=alias_cr,
                   alias_courses={"grand prix test|BEL": "gp test|BEL"}, verbose=False)
        assert "gp test|BEL" in L("courses/g.json") and "grand prix test|BEL" not in L("courses/g.json")
        # jeu d'essai du dépôt (tools/fixtures) : génération complète sans erreur
        fx = os.path.join(collector.RACINE, "tools", "fixtures", "data")
        if os.path.isdir(os.path.join(fx, "archives")):
            sortie_fx = os.path.join(tmp, "fx")
            rf = construire(os.path.join(fx, "archives"), fx, sortie_fx, verbose=False, alias_coureurs={}, alias_courses={},
                            wikidata_dir=os.path.join(fx, "archives", "entites", "wikidata"))
            assert rf["compteurs"]["coureurs"] > 0 and rf["compteurs"]["editions"] > 0, rf
            assert rf["compteurs"]["lignees"] == 2 and rf["compteurs"]["coureurs_wikidata"] == 1, rf["compteurs"]   # cache fictif de tools/fixtures   # (riders-2027.json du jeu d'essai est fictif : pas de contrôle de cohérence)
            # lignée fictive sur 4 saisons (2022, 2023, 2024 consécutives, puis 2026 : `depuis` = 2024) avec mouvements non vides
            bl = collector._load(os.path.join(sortie_fx, "equipes", "lignees", "Q99900110.json"), None)
            assert list(bl["saisons"]) == ["2026", "2024", "2023", "2022"] and list(bl["mouvements"]) == ["2026", "2024", "2023"], bl["mouvements"].keys()
            assert [bl["mouvements"][k]["depuis"] for k in ("2026", "2024", "2023")] == [2024, 2023, 2022]
            assert all(bl["mouvements"][k]["arrivees"] and bl["mouvements"][k]["departs"] for k in ("2024", "2023")) and bl["totaux_lignee"]["saisons"] == [2022, 2026]
            assert set(bl["saisons"]["2024"]) >= {"id", "libelle", "effectif", "victoires", "totaux"} and bl["cats"] == ["WT"] and "pays" not in bl   # « France (fictif) » : pas de code ISO3
            eq24 = collector._load(os.path.join(sortie_fx, "equipes", "2024.json"), None)["bravo-cycling-2024"]
            # (la seule course de data/index-2027.json, datée du 28/10/2026, compte pour 2026 : plus d'équipe-saison 2027)
            assert eq24["meme_nom"] == ["bravo-cycling-2022", "bravo-cycling-2023", "bravo-cycling-2026"] and "mouvements" in eq24
            assert 2027 not in rf["saisons"] and rf["courses_reportees"] == 1, rf["saisons"]
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    # --- corrections de source documentées (corrections_coureurs.json) : valeur corrigée dans l'entité, rider_id inchangé
    tmp2 = tempfile.mkdtemp(prefix="encyclo_corr_")
    avant = uci._CORRECTIONS
    try:
        A2, D2, O2 = (os.path.join(tmp2, x) for x in ("archives", "data", "sortie"))
        os.makedirs(os.path.join(D2, "races"))
        dec, ok = "decale-ana-20000105", "ok-bob-19990101"
        src = {"valeur": "2000-06-01", "uci": "2000-01-05", "source": "Wikidata Q1 (P569)", "date": "2026-11-16"}
        nat = {"valeur": "RSA", "uci": "CHN", "source": "Wikidata Q2 (P27)", "date": "2026-11-16"}
        uci._CORRECTIONS = {dec: {"birth_date": src, "nationality": nat}}
        rc = _course_test("uci-c1", "Course Test", "BEL", "1.1", ".1", "one_day", "2024-03-01",
                          {dec: ("Ana Decale", "CHN", "cn", "Équipe C", "2000-01-05"), ok: ("Bob Ok", "FRA", "fr", "Équipe C", "1999-01-01")},
                          [(None, "2024-03-01", [_ligne(dec, 1), _ligne(ok, 2)])])
        collector._dump(os.path.join(A2, "2024", "races", "uci-c1.json"), rc)
        collector._dump(os.path.join(A2, "2024", "state.json"), {"complete": True})
        construire(A2, D2, O2, now="2026-01-01T00:00:00Z", alias_coureurs={}, alias_courses={}, verbose=False)
        ent = collector._load(os.path.join(O2, "coureurs", "d.json"), {})[dec]        # même clé d'entité : le rider_id n'a pas changé
        assert ent["birth_date"] == "2000-06-01" and ent["nationality"] == "RSA" and ent["flag"] == "za", ent
        assert ent["corrections"] == [{"champ": "birth_date", "uci": "2000-01-05", "source": "Wikidata Q1 (P569)"},
                                      {"champ": "nationality", "uci": "CHN", "source": "Wikidata Q2 (P27)"}], ent
        assert "corrections" not in collector._load(os.path.join(O2, "coureurs", "o.json"), {})[ok]
        assert collector._load(os.path.join(O2, "saisons", "2024.json"), {})["victoires_par_pays"] == {"RSA": 1}
        assert "RSA" in collector._load(os.path.join(O2, "pays.json"), {}) and "CHN" not in collector._load(os.path.join(O2, "pays.json"), {})
        assert collector._load(os.path.join(A2, "2024", "races", "uci-c1.json"), {})["riders"][dec]["nationality"] == "CHN"   # fiche d'archive intacte
    finally:
        uci._CORRECTIONS = avant
        shutil.rmtree(tmp2, ignore_errors=True)
    # --- fusion « même saison » explicite (_fusion_meme_saison) : réunion sans double comptage, refus par défaut
    tmp3 = tempfile.mkdtemp(prefix="encyclo_fus_")
    try:
        A3, D3, O3 = (os.path.join(tmp3, x) for x in ("archives", "data", "sortie"))
        os.makedirs(os.path.join(D3, "races"))
        can, src = "fusion-ana-marie-20000101", "fusion-ana-20000101"
        pc, ps = ("Ana Marie Fusion", "FRA", "fr", "Équipe C", "2000-01-01"), ("Ana Fusion", "FRA", "fr", "Équipe S", "2000-01-01")
        rs = [_course_test("uci-f1", "Course F1", "BEL", "1.1", ".1", "one_day", "2024-03-01", {src: ps}, [(None, "2024-03-01", [_ligne(src, 1)])]),
              _course_test("uci-f2", "Course F2", "BEL", "1.1", ".1", "one_day", "2024-03-08", {src: ps}, [(None, "2024-03-08", [_ligne(src, 1)])]),
              _course_test("uci-f3", "Course F3", "BEL", "1.1", ".1", "one_day", "2024-03-15", {can: pc}, [(None, "2024-03-15", [_ligne(can, 1)])]),
              # course où les DEUX identifiants figurent : jamais fusionnés (double comptage possible)
              _course_test("uci-f4", "Course F4", "BEL", "1.1", ".1", "one_day", "2024-03-22", {can: pc, src: ps},
                           [(None, "2024-03-22", [_ligne(can, 2), _ligne(src, 3)])])]
        for c in rs[:3]:
            collector._dump(os.path.join(A3, "2024", "races", c["id"] + ".json"), c)
        collector._dump(os.path.join(A3, "2024", "state.json"), {"complete": True})
        L3 = lambda o: collector._load(os.path.join(o, "coureurs", "f.json"), {})      # noqa: E731
        construire(A3, D3, O3, now="2026-01-01T00:00:00Z", alias_coureurs={src: can}, alias_courses={}, verbose=False)      # par défaut : refus
        assert set(L3(O3)) == {can, src} and L3(O3)[can]["totaux"]["wins"] == 1, set(L3(O3))
        construire(A3, D3, O3, now="2026-01-01T00:00:00Z", alias_coureurs={src: can}, alias_courses={}, verbose=False, fusions=[src])
        e = L3(O3)
        assert set(e) == {can}, set(e)
        s24 = e[can]["saisons"]["2024"]
        assert s24["stats"]["wins"] == 3 and s24["stats"]["race_days"] == 3 and s24["equipe"] == "equipe-s-2024", s24     # équipe principale = plus de jours
        assert s24["equipes"] == ["equipe-s-2024", "equipe-c-2024"] and e[can]["totaux"]["wins"] == 3
        assert len(e[can]["palmares"]) == 3 and {p["race_id"] for p in e[can]["palmares"]} == {"uci-f1", "uci-f2", "uci-f3"}
        # une course avec les deux identifiants : fusion ignorée dans cette course, aucun double comptage, rien d'écrasé
        collector._dump(os.path.join(A3, "2024", "races", "uci-f4.json"), rs[3])
        construire(A3, D3, O3, now="2026-01-01T00:00:00Z", alias_coureurs={src: can}, alias_courses={}, verbose=False, fusions=[src])
        e = L3(O3)
        assert set(e) == {can, src} and e[can]["saisons"]["2024"]["stats"]["wins"] == 3 and e[can]["saisons"]["2024"]["stats"]["race_days"] == 4 \
            and e[src]["saisons"]["2024"]["stats"]["race_days"] == 1 and e[src]["totaux"]["wins"] == 0      # f4 : chaque identifiant compte une fois
        r, _ = _fusionner_ids(rs[3], {src: can})
        assert r is rs[3]
        r, ap = _fusionner_ids(rs[0], {src: can})
        assert ap == {src: can} and list(r["riders"]) == [can] and r["riders"][can]["id"] == can \
            and r["stages"][0]["results"]["stage"][0]["rider_id"] == can and rs[0]["riders"][src]["id"] == src
    finally:
        shutil.rmtree(tmp3, ignore_errors=True)
    # --- saison sportive = année civile de la date : course d'octobre 2010 rangée dans l'archive 2011 (saison UCI), comptée en 2010
    with tempfile.TemporaryDirectory() as t5:
        A5, D5, O5 = (os.path.join(t5, x) for x in ("archives", "data", "sortie"))
        os.makedirs(D5)
        gil, yan = "gilbert-phil-19820405", "yann-yann-19900101"
        pg = lambda eq: ("Phil Gilbert", "BEL", "be", eq, "1982-04-05")   # noqa: E731

        def fiche(cid, nom, debut, saison, coureurs, rows):
            r = _course_test(cid, nom, "ITA", "1.UWT", "WT", "one_day", debut or "2000-01-01", coureurs, [(None, debut or "2000-01-01", rows)])
            r["season"] = saison                       # saison UCI du dossier
            if not debut:
                r["start_date"] = r["end_date"] = None   # course sans date : saison du dossier
            return r
        fa = fiche("uci-a", "Course A", "2010-05-01", 2010, {gil: pg("Equipe Old")}, [_ligne(gil, 2)])
        fz = fiche("uci-z", "Course Z", "2009-12-01", 2010, {gil: pg("Equipe Old")}, [_ligne(gil, 4)])      # saison 2009 par report seulement
        fl = fiche("uci-l", "Giro di Test", "2010-10-16", 2011, {gil: pg("Omega Test"), yan: ("Yann Yann", "FRA", "fr", "Omega Test", "1990-01-01")},
                   [_ligne(gil, 1), _ligne(yan, 2)])
        fb = fiche("uci-b", "Course B", "2011-03-05", 2011, {gil: pg("Equipe Nouvelle")}, [_ligne(gil, 3)])
        fc = fiche("uci-c", "Course C sans date", None, 2011, {gil: pg("Equipe Nouvelle")}, [_ligne(gil, 5)])
        for an, cs in ((2010, [fa, fz]), (2011, [fl, fb, fc])):
            for c in cs:
                collector._dump(os.path.join(A5, str(an), "races", c["id"] + ".json"), c)
            collector._dump(os.path.join(A5, str(an), "index.json"), {"season": an, "races": [
                {k: c.get(k) for k in ("id", "name", "country", "uci_class", "category", "race_type", "start_date", "end_date", "status")} for c in cs]})
            rj = riders.build_riders(cs, None, season=an)
            rj["riders"][gil]["uci_rank"] = {2010: 5, 2011: 7}[an]       # rang UCI de fin de saison UCI, propre au dossier
            collector._dump(os.path.join(A5, str(an), "riders.json"), rj)
            collector._dump(os.path.join(A5, str(an), "state.json"), {"complete": True})
        src, _ = lister_sources(A5, D5)
        noms = lambda an: sorted(os.path.basename(p)[:-5] for p in src[an]["races"])   # noqa: E731
        assert sorted(src) == [2009, 2010, 2011] and noms(2009) == ["uci-z"] and noms(2010) == ["uci-a", "uci-l"] and noms(2011) == ["uci-b", "uci-c"]
        assert (src[2010]["entrantes"], src[2010]["sortantes"], src[2011]["sortantes"], src[2009]["entrantes"]) == (1, 1, 1, 1)
        assert src[2011]["riders"] == os.path.join(A5, "2011", "riders.json") and src[2009]["riders"] is None    # riders.json : saison UCI du dossier
        rp = construire(A5, D5, O5, now="2026-01-01T00:00:00Z", alias_coureurs={}, alias_courses={}, verbose=False)
        assert rp["saisons"] == [2009, 2010, 2011] and rp["courses_reportees"] == 2 and rp["inconnues"] == 0
        g = collector._load(os.path.join(O5, "coureurs", "g.json"), {})[gil]
        assert g["saisons"]["2010"]["stats"] == {"wins": 1, "podiums": 2, "top10": 2, "race_days": 2, "races": 2}, g["saisons"]["2010"]
        assert g["saisons"]["2010"]["equipes"] == ["equipe-old-2010", "omega-test-2010"] and g["saisons"]["2010"]["equipe"] == "omega-test-2010"
        assert g["saisons"]["2011"]["stats"] == {"podiums": 1, "top10": 2, "race_days": 2, "races": 2} and g["saisons"]["2011"]["equipe"] == "equipe-nouvelle-2011"
        assert (g["saisons"]["2010"]["uci_rank"], g["saisons"]["2011"]["uci_rank"]) == (5, 7) and "uci_rank" not in g["saisons"]["2009"]    # rang UCI inchangé
        assert {p["race_id"]: p["season"] for p in g["palmares"]} == {"uci-b": 2011, "uci-l": 2010, "uci-a": 2010}
        assert "omega-test-2010" in collector._load(os.path.join(O5, "equipes", "2010.json"), {}) \
            and "omega-test-2011" not in collector._load(os.path.join(O5, "equipes", "2011.json"), {})
        assert [e["season"] for e in collector._load(os.path.join(O5, "courses", "g.json"), {})["giro di test|ITA"]["editions"]] == [2010]
        assert collector._load(os.path.join(O5, "saisons", "2010.json"), {})["courses"]["total"] == 2
        assert collector._load(os.path.join(O5, "saisons", "2011.json"), {})["courses"]["total"] == 2          # B et C (sans date) ; plus Giro di Test
        assert [e["season"] for e in collector.construire_editions(A5, {})["courses"]["giro di test|ITA"]] == [2010]
        car = collector.construire_carrieres(A5, {})
        cg, cy = car["g"][gil]["seasons"], car["y"][yan]["seasons"]
        assert sorted(cg) == ["2009", "2010", "2011"] and sorted(cy) == ["2010"], (sorted(cg), sorted(cy))
        assert cg["2010"]["stats"]["race_days"] == 2 and cg["2011"]["stats"]["race_days"] == 2 and cg["2010"]["uci_rank"] == 5 and cg["2011"]["uci_rank"] == 7
        assert [x["race_id"] for x in cg["2010"]["results"]] == ["uci-l", "uci-a"] and [x["race_id"] for x in cg["2011"]["results"]] == ["uci-b"]
        assert cg["2010"]["results"][0]["race"] == "Giro di Test"
    # classement de fin de saison du Calendrier : data/ranking-<an>.json prioritaire (si sa saison == an), sinon ranking.json du jour
    with tempfile.TemporaryDirectory() as t4:
        d4 = os.path.join(t4, "data")
        for an in (2026, 2027):
            collector._dump(os.path.join(d4, "races", f"uci-{an}.json"), {"id": f"uci-{an}", "season": an})
        collector._dump(os.path.join(d4, "ranking.json"), {"season": 2027, "rows": []})
        src, _ = lister_sources(os.path.join(t4, "absent"), d4)
        assert src[2027]["ranking"] == os.path.join(d4, "ranking.json") and src[2026]["ranking"] is None
        collector._dump(os.path.join(d4, "ranking-2026.json"), {"season": 2025, "rows": []})      # saison incohérente : ignoré
        assert lister_sources(os.path.join(t4, "absent"), d4)[0][2026]["ranking"] is None
        collector._dump(os.path.join(d4, "ranking-2026.json"), {"season": 2026, "rows": []})
        src, _ = lister_sources(os.path.join(t4, "absent"), d4)
        assert src[2026]["ranking"] == os.path.join(d4, "ranking-2026.json")
        assert src[2027]["ranking"] == os.path.join(d4, "ranking.json")
    # pays historiques (URS) et codes actuels supplémentaires (LAT) : nom + drapeau résolus, pas dans pays_sans_nom
    with tempfile.TemporaryDirectory() as t6:
        A6, D6, O6 = (os.path.join(t6, x) for x in ("archives", "data", "sortie"))
        os.makedirs(os.path.join(D6, "races"))
        urs, lat = "sov-ivan-19600101", "lat-janis-19800101"
        r6 = _course_test("uci-p6", "Course Pays", "BEL", "1.1", ".1", "one_day", "1985-05-01",
                          {urs: ("Ivan Sov", "URS", None, "Équipe A", "1960-01-01"),
                           lat: ("Janis Lat", "LAT", None, "Équipe A", "1980-01-01")},
                          [(None, "1985-05-01", [_ligne(urs, 1), _ligne(lat, 2)])])
        collector._dump(os.path.join(A6, "1985", "races", "uci-p6.json"), r6)
        collector._dump(os.path.join(A6, "1985", "state.json"), {"complete": True})
        rp6 = construire(A6, D6, O6, now="2026-01-01T00:00:00Z", alias_coureurs={}, alias_courses={}, verbose=False)
        py6 = collector._load(os.path.join(O6, "pays.json"), {})
        assert py6["URS"]["nom"] == "Union soviétique" and py6["URS"]["flag"] == "h-urs", py6["URS"]
        assert py6["LAT"]["nom"] == "Lettonie" and py6["LAT"]["flag"] == "lv", py6["LAT"]
        assert "pays_sans_nom" not in rp6["anomalies"], rp6["anomalies"]
    print("[OK] encyclopedie.py : tests locaux réussis")


def _memoire_mo() -> float:
    try:
        import resource
        return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024
    except ImportError:      # pragma: no cover (Windows)
        return 0.0


def main() -> None:
    ap = argparse.ArgumentParser(description="Génère les fichiers d'entités de l'encyclopédie (entites/)")
    ap.add_argument("archives_dir", nargs="?", help="dossier des archives (<année>/races/…)")
    ap.add_argument("data_dir", nargs="?", help="dossier data/ du dépôt principal (Calendrier)")
    ap.add_argument("--sortie", default=None, help="défaut : <archives_dir>/entites")
    ap.add_argument("--test", action="store_true", help="tests locaux uniquement")
    args = ap.parse_args()
    if args.test or not (args.archives_dir and args.data_dir):
        _tests()
        if args.test:
            return
        ap.error("archives_dir et data_dir sont obligatoires")
    rap = construire(args.archives_dir, args.data_dir, args.sortie)
    coh = rap["coherence"]
    print(json.dumps({"duree_s": rap["duree_s"], "compteurs": rap["compteurs"], "tailles": rap["tailles"],
                      "fichiers_modifies": rap["fichiers_modifies"],
                      "coherence_riders_json": {"compares": coh["coureurs_compares"], "ecarts": coh["ecarts"]}},
                     ensure_ascii=False, indent=1))
    print(f"mémoire max : {_memoire_mo():.0f} Mo")
    for k, v in rap["anomalies"].items():
        print(f"anomalie {k} : {len(v)} (ex. {v[:3]})")


if __name__ == "__main__":
    main()
