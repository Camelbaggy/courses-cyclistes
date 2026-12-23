#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""UCI DataRide : colonne vertébrale du dashboard (liste des courses, étapes, classements, abandons).

Endpoints « iframe » publics (voir docs/recherche/sonde_uci.md) : saisons, Competitions, Races, Events, Results.
Toutes les valeurs viennent de l'UCI ; les seules valeurs calculées sont les temps / écarts recalculés
(temps du premier + écart, ou temps - temps du premier), toujours en secondes entières (tronquées).
Aucune fonction ne lève d'exception vers l'appelant : en cas d'échec, `[WARN]` + `None` / `[]`.

Contrat : docs/SPEC.md §4 et §5. `python uci.py` exécute les tests locaux de parsing (sans réseau).
"""

import datetime
import json
import os
import re
from collections import Counter
from typing import Any, Dict, List, Optional, Tuple

import netutil
import selection

BASE = "https://dataride.uci.org"
DISCIPLINE_ROUTE = 10
CATEGORY_MEN_ELITE = 22
PAGE_SIZE = 200  # le serveur plafonne peut-être : la pagination suit len(data), pas la taille demandée
_HEADERS = {"X-Requested-With": "XMLHttpRequest", "Referer": BASE + "/iframe/Results/10/"}

# Journal des libellés d'events rencontrés : (EventName, portée, clé) -> nombre (lu par l'essai et le rapport)
EVENTS_VUS: Counter = Counter()
IRM_VUS: Counter = Counter()
ILLISIBLES: List[str] = []   # ResultValue de temps non reconnus, vidée au début de chaque course (get_race)
GARDER_BRUT = False  # diagnostic (essais) : ajoute `_rv` (ResultValue brut) à chaque Row ; jamais activé en production

# Code Irm UCI -> statut du schéma (SPEC §4.2). None = pas de statut (le coureur garde son rang).
IRM_STATUTS = {"DNF": "DNF", "ABD": "DNF", "DNS": "DNS", "OTL": "OTL", "OVL": "OTL", "LAP": "OTL",
               "DSQ": "DSQ", "DOP": "DSQ", "DNQ": "DNQ"}
IRM_SANS_STATUT = {"REC", "REL"}  # déclassements / relégations : le rang est conservé

CLES_TEMPS = ("stage", "gc", "youth", "teams")
CLES_POINTS = ("points", "mountain", "combativity")
TOUTES_CLES = ("stage", "gc", "points", "mountain", "youth", "teams", "combativity")


# --------------------------------------------------------------------------------------------------
# Utilitaires de format
# --------------------------------------------------------------------------------------------------

def _date_iso(valeur: Any) -> Optional[str]:
    """`/Date(1775944800000)/` (ms UTC, minuit heure de Paris) -> '2026-04-12'. +3 h : couvre l'heure d'été et d'hiver."""
    m = re.search(r"-?\d+", str(valeur or ""))
    if not m:
        return None
    try:
        dt = datetime.datetime.fromtimestamp(int(m.group()) / 1000 + 3 * 3600, datetime.timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None
    return dt.date().isoformat()


PARTICULES = {"van", "von", "der", "den", "de", "del", "della", "di", "da", "dos", "du", "la", "le", "ten", "ter"}
_MOTS_COURTS = {"pro", "new", "one", "top", "bike", "cup"}  # mots ordinaires de <= 3 lettres (pas des sigles)
_SIGLES_MINUSCULES = {"a", "de", "du", "des", "la", "le", "et", "of", "the", "and", "van", "der", "den", "di", "da", "del", "by"}


def _est_majuscule(mot: str) -> bool:
    return any(c.isalpha() for c in mot) and mot == mot.upper()


def _titre_mot(mot: str) -> str:
    morceaux = re.split(r"([-'’])", mot)
    sortie = []
    for p in morceaux:
        if len(p) > 3 and p.upper().startswith("MC") and p == p.upper():
            sortie.append("Mc" + p[2:].capitalize())
        else:
            sortie.append(p.capitalize() if p not in ("-", "'", "’") else p)
    return "".join(sortie)


def split_name(display: str) -> Tuple[str, str]:
    """« VAN DER POEL Mathieu » -> ('Mathieu', 'Van der Poel'). Le nom de famille est la partie en majuscules.
    Sans partie en majuscules (ou tout en majuscules), le nom est rendu tel quel avec prénom vide."""
    mots = (display or "").split()
    i = 0
    while i < len(mots) and _est_majuscule(mots[i]):
        i += 1
    famille, prenom = mots[:i], mots[i:]
    if not famille:
        return "", " ".join(mots)
    fam = []
    for k, m in enumerate(famille):
        fam.append(m.lower() if k > 0 and m.lower() in PARTICULES else _titre_mot(m))
    return " ".join(prenom), " ".join(fam)


def display_name(display: str) -> str:
    prenom, nom = split_name(display)
    return f"{prenom} {nom}".strip()


def team_name(raw: Optional[str]) -> Optional[str]:
    """Casse lisible : « UAE TEAM EMIRATES XRG » -> « UAE Team Emirates XRG » (sigles <= 3 lettres et mots avec
    chiffre conservés ; un nom déjà en casse mixte n'est pas touché)."""
    txt = " ".join((raw or "").split())
    if not txt:
        return None
    if txt != txt.upper():
        return txt
    sortie = []
    for k, mot in enumerate(txt.split(" ")):
        def un(m: str) -> str:
            lettres = re.sub(r"[^A-Za-zÀ-ÿ]", "", m)
            if any(ch.isdigit() for ch in m):
                return m
            if m.lower() in _SIGLES_MINUSCULES and k > 0:
                return m.lower()
            if len(lettres) <= 3 and lettres and m.lower() not in _MOTS_COURTS:
                return m
            return "-".join(p.capitalize() if len(re.sub(r"[^A-Za-zÀ-ÿ]", "", p)) > 3 or p.lower() in _MOTS_COURTS else p
                            for p in m.split("-"))
        sortie.append(un(mot))
    return " ".join(sortie)


def _nation(brut: Any) -> Optional[str]:
    m = re.search(r"[A-Za-z]{3}", str(brut or ""))
    return m.group().upper() if m else None


def _entier(valeur: Any) -> Optional[int]:
    m = re.search(r"\d+", str(valeur if valeur is not None else ""))
    return int(m.group()) if m else None


def _nombre(valeur: Any) -> Optional[float]:
    if valeur is None:
        return None
    if isinstance(valeur, (int, float)):
        return float(valeur)
    m = re.match(r"^\s*([-+]?\d+(?:[.,]\d+)?)", str(valeur))
    return float(m.group(1).replace(",", ".")) if m else None


def _nombre_propre(x: Optional[float]) -> Optional[Any]:
    if x is None:
        return None
    return int(x) if float(x).is_integer() else round(x, 2)


_RE_DUREE = re.compile(r"^(\d+(?::\d{1,2}){0,2})(?:[.,](\d+))?$")


# Formats DataRide vus en 2025 (grands tours, temps cumulés) : « 04h54'18'' », « 54'18'' », « 18'' » et « 3 15  6 » (H M S).
_MIN = r"['’′]"                      # apostrophe droite ou typographique : minutes
_SEC = r"(?:''|’’|′′|[\"″”])"         # deux apostrophes ou guillemet double : secondes
_RE_HMS_H = re.compile(rf"^(\d+)\s*[hH]\s*(\d{{1,2}})\s*{_MIN}\s*(\d{{1,2}})\s*{_SEC}$")
_RE_MS = re.compile(rf"^(\d+)\s*{_MIN}\s*(\d{{1,2}})\s*{_SEC}$")
_RE_S = re.compile(rf"^(\d+)\s*{_SEC}$")
_RE_HMS_ESPACES = re.compile(r"^(\d+)\s+(\d{1,2})\s+(\d{1,2})$")
_RE_HMS_SEP = re.compile(r"^(\d+)([.,;])(\d{2})\2(\d{2})$")                      # « 1.14.08 », « 29,23,52 », « 26;31;34 »
_RE_HMS_H_SANS_FIN = re.compile(rf"^(\d+)\s*[hH]\s*(\d{{1,2}})\s*{_MIN}\s*(\d{{1,2}})$")   # « 4h35'42 » (pas de marque finale)
_RE_MS_MILLIEMES = re.compile(rf"^(\d+)\s*{_MIN}\s*(\d{{1,2}})\s*{_SEC}\s*(\d{{3}})$")   # « 6'01''620 »
_PARASITES = "'\"’′″”‘“"                                                           # guillemets / apostrophes en trop


def parse_duree(texte: str) -> Optional[float]:
    """« 73:56:26 » -> 266186 ; « 28:16.61 » -> 1696.61 ; « 13 » -> 13 ; « 6:26 » -> 386 (secondes, sans signe).
    Reconnaît aussi « 04h54'18'' », « 54'18'' », « 18'' » (apostrophes droites ou typographiques, " pour les secondes),
    « 4h35'42 » (sans marque finale), « 6'01''620 » (millièmes), « 3 15  6 » (H M S séparés par des espaces) et
    « 1.14.08 » / « 29,23,52 » / « 26;31;34 » (séparateur unique homogène, MM et SS sur 2 chiffres) ; minutes et
    secondes < 60. Guillemets / apostrophes parasites en tête ou en fin d'une valeur « H:MM:SS » (`16:46:00"`) ignorés.
    Autre format (ambigu) : None."""
    txt = (texte or "").strip()
    r = _parse_duree_stricte(txt)
    if r is None:
        net = txt.strip(_PARASITES)
        if net != txt and ":" in net and _RE_DUREE.match(net):
            r = _parse_duree_stricte(net)
    return r


def _parse_duree_stricte(txt: str) -> Optional[float]:
    m = _RE_DUREE.match(txt)
    if m:
        total = 0
        for p in m.group(1).split(":"):
            total = total * 60 + int(p)
        if m.group(2):
            total += float("0." + m.group(2))
        return float(total)
    m = _RE_MS_MILLIEMES.match(txt)
    if m:
        mn, sec = int(m.group(1)), int(m.group(2))
        return None if sec >= 60 else float(mn * 60 + sec) + float("0." + m.group(3))
    m = _RE_HMS_SEP.match(txt)
    if m:
        vals = [int(m.group(1)), int(m.group(3)), int(m.group(4))]
        return None if vals[1] >= 60 or vals[2] >= 60 else float(vals[0] * 3600 + vals[1] * 60 + vals[2])
    for motif, poids in ((_RE_HMS_H, (3600, 60, 1)), (_RE_HMS_H_SANS_FIN, (3600, 60, 1)),
                         (_RE_HMS_ESPACES, (3600, 60, 1)), (_RE_MS, (60, 1)), (_RE_S, (1,))):
        m = motif.match(txt)
        if m:
            vals = [int(g) for g in m.groups()]
            if any(v >= 60 for v in vals[1:]):
                return None   # minutes ou secondes hors plage : on ne devine pas
            return float(sum(v * p for v, p in zip(vals, poids)))
    return None


_MEME_TEMPS = {"s.t.", "st", "s.t", "m.t.", "mt", "m.t", "same time", "id", "id."}


# --------------------------------------------------------------------------------------------------
# Normalisation des lignes
# --------------------------------------------------------------------------------------------------

# --------------------------------------------------------------------------------------------------
# Corrections de source documentées (corrections_coureurs.json)
# --------------------------------------------------------------------------------------------------

CORRECTIONS_COUREURS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "corrections_coureurs.json")
_CHAMPS_CORRIGES = ("birth_date", "nationality")
_CORRECTIONS: Optional[Dict[str, Dict[str, Dict[str, Any]]]] = None     # cache (chargé au premier usage)
_CORR_AVERTIES: set = set()


def charger_corrections(chemin: str) -> Dict[str, Dict[str, Dict[str, Any]]]:
    """Fichier manuel {rider_id: {"birth_date"|"nationality": {valeur, uci, source, date, note}}}. Une entrée invalide
    (champ inconnu, valeur mal formée, source ou valeur UCI d'origine absente, `uci` incohérent avec le rider_id,
    valeur identique à l'UCI) est ignorée avec [WARN] : une correction ne se devine jamais."""
    try:
        with open(chemin, encoding="utf-8") as fh:
            brut = json.load(fh)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as e:
        print(f"[WARN] corrections_coureurs : fichier illisible ({e})")
        return {}
    out: Dict[str, Dict[str, Dict[str, Any]]] = {}
    for rid, champs in (brut.items() if isinstance(brut, dict) else []):
        if not isinstance(rid, str) or not isinstance(champs, dict):
            print(f"[WARN] corrections_coureurs : entrée {rid!r} ignorée (forme invalide)")
            continue
        for champ, c in champs.items():
            val, uci_v, src = (c.get("valeur"), c.get("uci"), c.get("source")) if isinstance(c, dict) else (None, None, None)
            if champ not in _CHAMPS_CORRIGES:
                raison = "champ inconnu"
            elif not (isinstance(src, str) and src.strip()):
                raison = "source absente"
            elif not (isinstance(val, str) and isinstance(uci_v, str)) or val == uci_v:
                raison = "valeur ou valeur UCI d'origine invalide"
            elif champ == "birth_date" and not (_date_valide(val) and _date_valide(uci_v)):
                raison = "date invalide (AAAA-MM-JJ attendu)"
            elif champ == "birth_date" and not rid.endswith("-" + uci_v.replace("-", "")):
                raison = "date UCI incohérente avec le rider_id"
            elif champ == "nationality" and not (re.fullmatch(r"[A-Z]{3}", val) and re.fullmatch(r"[A-Z]{3}", uci_v)):
                raison = "code pays invalide (3 lettres majuscules attendues)"
            else:
                out.setdefault(rid, {})[champ] = {k: c[k] for k in ("valeur", "uci", "source", "date", "note") if c.get(k) is not None}
                continue
            print(f"[WARN] corrections_coureurs : {rid} / {champ} ignorée ({raison})")
    return out


def _date_valide(txt: str) -> bool:
    try:
        return bool(re.fullmatch(r"\d{4}-\d{2}-\d{2}", txt)) and bool(datetime.date.fromisoformat(txt))
    except ValueError:
        return False


def corrections_coureurs() -> Dict[str, Dict[str, Dict[str, Any]]]:
    global _CORRECTIONS
    if _CORRECTIONS is None:
        _CORRECTIONS = charger_corrections(CORRECTIONS_COUREURS)
    return _CORRECTIONS


def corriger_ref(rid: Optional[str], ref: Dict[str, Any]) -> List[Dict[str, str]]:
    """Applique à `ref` (birth_date, nationality, flag, is_french) les corrections documentées du coureur `rid`, sur place.
    Le rider_id ne change jamais. Une correction ne s'applique que si la valeur courante est celle de l'UCI d'origine
    (ou déjà corrigée : idempotent) ; si l'UCI a changé depuis, elle est laissée de côté avec [WARN] (une fois).
    Retourne les corrections appliquées [{champ, uci, source}]."""
    appliquees: List[Dict[str, str]] = []
    for champ, c in (corrections_coureurs().get(rid or "") or {}).items():
        actuel = ref.get(champ)
        if actuel == c["valeur"]:
            pass
        elif actuel == c["uci"]:
            ref[champ] = c["valeur"]
            if champ == "nationality":
                ref["flag"] = netutil.flag_code(c["valeur"])      # le drapeau d'origine était celui de la mauvaise nationalité
                ref["is_french"] = c["valeur"] == "FRA"
        else:
            if (rid, champ) not in _CORR_AVERTIES:
                _CORR_AVERTIES.add((rid, champ))
                print(f"[WARN] corrections_coureurs : {rid} / {champ} non appliquée (valeur courante {actuel!r}, "
                      f"attendue {c['uci']!r} : l'UCI a peut-être changé)")
            continue
        appliquees.append({"champ": champ, "uci": c["uci"], "source": c["source"]})
    return appliquees



def rider_ref(ligne: Dict[str, Any]) -> Tuple[Optional[str], Dict[str, Any]]:
    """Ligne de Results -> (rider_id, RiderRef + birth_date). (None, {}) si le coureur n'a pas de nom."""
    brut = " ".join(str(ligne.get("DisplayName") or "").split())
    if not brut:
        return None, {}
    naissance = _date_iso(ligne.get("BirthDate"))
    rid = netutil.slugify(brut) + (("-" + naissance.replace("-", "")) if naissance else "")
    nation = _nation(ligne.get("NationName"))
    flag = (str(ligne.get("FlagCode") or "").strip().lower() or None) or netutil.flag_code(nation)
    ref = {"id": rid, "name": display_name(brut), "nationality": nation, "flag": flag,
           "is_french": nation == "FRA", "team": team_name(ligne.get("TeamName")), "birth_date": naissance}
    corriger_ref(rid, ref)      # erreurs de source documentées : le rider_id (calculé sur les valeurs UCI) ne change pas
    return rid, ref


def _code_dans_valeur(ligne: Dict[str, Any]) -> str:
    """Code de statut écrit dans ResultValue (« DNF », « dns », « O T L »…) quand Irm est vide, sinon « »."""
    if str(ligne.get("Irm") or "").strip():
        return ""
    code = "".join(str(ligne.get("ResultValue") or "").split()).upper()
    return code if code in IRM_STATUTS or code in IRM_SANS_STATUT else ""


def _statut(ligne: Dict[str, Any]) -> Optional[str]:
    irm = str(ligne.get("Irm") or "").strip().upper() or _code_dans_valeur(ligne)
    if not irm:
        return None
    IRM_VUS[irm] += 1
    if irm in IRM_STATUTS:
        return IRM_STATUTS[irm]
    if irm not in IRM_SANS_STATUT:
        print(f"[INFO] UCI : code Irm inconnu {irm!r} (ligne conservée sans statut)")
    return None


def _rang(ligne: Dict[str, Any]) -> Optional[int]:
    r = ligne.get("RankNumber")
    if isinstance(r, int) and not isinstance(r, bool):
        return r
    txt = str(ligne.get("Rank") or "").strip()
    return int(txt) if txt.isdigit() else None


def _ordre(ligne: Dict[str, Any]) -> Tuple[int, int]:
    so = ligne.get("SortOrder")
    rang = _rang(ligne)
    return (0, so) if isinstance(so, int) else (1, rang if rang is not None else 10 ** 9)


class _Temps:
    """Convertit les ResultValue d'un classement au temps : temps absolu du premier, écarts « +0:12 », « s.t. »."""

    def __init__(self) -> None:
        self.premier: Optional[int] = None  # temps du premier en secondes entières
        self.prec_temps: Optional[int] = None
        self.prec_ecart: Optional[int] = None

    def convertir(self, valeur: Any) -> Tuple[Optional[int], Optional[int]]:
        txt = str(valeur).strip() if valeur is not None else ""
        if not txt:
            return None, None
        bas = txt.lower()
        if bas in _MEME_TEMPS:
            if self.prec_temps is None and self.prec_ecart is None:
                return None, None
            return self.prec_temps, self.prec_ecart
        if txt.startswith("+") or txt.startswith("-"):
            d = parse_duree(txt[1:].strip())
            if d is None:
                ILLISIBLES.append(txt)
                return None, None
            ecart = int(d)
            if ecart == 0 and self.prec_ecart is not None:
                return self.prec_temps, self.prec_ecart  # « +0 » / « +00 » = même temps que la ligne précédente
            temps = self.premier + ecart if self.premier is not None else None
        else:
            d = parse_duree(txt)
            if d is None:
                ILLISIBLES.append(txt)
                return None, None
            t = int(d)
            if self.premier is None:
                self.premier = t
                temps, ecart = t, 0
            elif t < self.premier:  # inférieur au temps du premier : c'est un écart sans signe
                temps, ecart = self.premier + t, t
            else:
                temps, ecart = t, t - self.premier
            self.prec_temps, self.prec_ecart = temps, ecart
            return temps, ecart
        self.prec_temps, self.prec_ecart = temps, ecart
        return temps, ecart


# Lignes de service écrites par l'UCI à la place d'un coureur (étape ou course non disputée)
_RE_FICTIF = re.compile(r"^(?:race|stage|event)-(?:cancell?ed|neutrali[sz]ed)$")
CORRECTIONS_ETAPES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "corrections_etapes.json")
_CORR_ETAPES: Optional[Dict[str, Dict[str, Any]]] = None


def corrections_etapes() -> Dict[str, Dict[str, Any]]:
    """{race_id: {date d'étape: {"prologue"?: true, "type"?: "itt"|"ttt"|"road", "equipes"?: {rang: équipe}, "source", "verifie_le"}}} : table manuelle
    pour ce que DataRide ne dit pas (prologue numéroté « Stage 1 », contre-la-montre typé « IRR »). Sans source : ignorée."""
    global _CORR_ETAPES
    if _CORR_ETAPES is None:
        try:
            with open(CORRECTIONS_ETAPES, encoding="utf-8") as fh:
                brut = json.load(fh)
        except FileNotFoundError:
            brut = {}
        except (OSError, ValueError) as e:
            print(f"[WARN] corrections_etapes : fichier illisible ({e})")
            brut = {}
        _CORR_ETAPES = {k: {d: c for d, c in v.items() if isinstance(c, dict) and c.get("source")}
                        for k, v in brut.items() if not k.startswith("_") and isinstance(v, dict)}
    return _CORR_ETAPES


def _sans_fictifs(res: Dict[str, Any]) -> bool:
    modif = False
    for cle, lignes in (res or {}).items():
        if not isinstance(lignes, list):
            continue
        gardees = [r for r in lignes if not (isinstance(r, dict) and _RE_FICTIF.match(str(r.get("rider_id") or "")))]
        if len(gardees) != len(lignes):
            res[cle] = gardees
            modif = True
    return modif


def corriger_fiche(race: Dict[str, Any]) -> bool:
    """Retire les faux coureurs « Race Cancelled » (étape marquée `cancelled`) et applique corrections_etapes.json, sur
    place. Idempotent, sans réseau : vaut pour une collecte comme pour une fiche déjà écrite. True si la fiche change."""
    modif = False
    for st in race.get("stages") or []:
        res = st.get("results") or {}
        if _sans_fictifs(res):
            modif = True
            if not res.get("stage"):
                st["cancelled"] = True
    if _sans_fictifs(race.get("final") or {}):
        modif = True
    riders = race.get("riders") or {}
    for rid in [r for r in riders if _RE_FICTIF.match(str(r))]:
        del riders[rid]
        modif = True
    table = corrections_etapes().get(str(race.get("id") or "")) or {}
    for st in race.get("stages") or []:
        c = table.get(st.get("date") or "")
        if not c:
            continue
        if c.get("type") and st.get("type") != c["type"]:
            st["type"] = c["type"]
            modif = True
        # équipes que la source ne nomme pas (chrono par équipes) : libellé posé sur le seul coureur classé, s'il n'en a pas
        for rang, nom in (c.get("equipes") or {}).items():
            for r in (st.get("results") or {}).get("stage") or []:
                ref = riders.get(r.get("rider_id")) if str(r.get("rank")) == rang else None
                if ref is not None and not ref.get("team"):
                    ref["team"] = nom
                    modif = True
        # prologue que la source numérote « Stage 1 » : il devient le prologue et les étapes suivantes reculent d'un rang
        if c.get("prologue") and st.get("number") == 1:
            st["number"], st["name"] = 0, "Prologue"
            for suivante in race["stages"]:
                if suivante is not st and isinstance(suivante.get("number"), int) and suivante["number"] > 1:
                    suffixe = suffixe_etape(suivante)
                    suivante["number"] -= 1
                    suivante["name"] = f"Étape {suivante['number']}{suffixe}"
            modif = True
    return modif


# --------------------------------------------------------------------------------------------------
# Contre-la-montre par équipes : le résultat appartient à l'ÉQUIPE
# --------------------------------------------------------------------------------------------------

def est_ttt(etape: Optional[Dict[str, Any]]) -> bool:
    return (etape or {}).get("type") == "ttt"


def podium_ttt(lignes: Optional[List[Dict[str, Any]]], riders: Dict[str, Dict[str, Any]], n: int = 3) -> List[Dict[str, Any]]:
    """[{"rank", "equipe": {name, equipe: True, …} ou None}] des `n` premières équipes. DataRide ne classe qu'une ligne par
    équipe. Les lignes de l'équipe sont la ligne classée et celles, sans rang, qui la suivent avec LE MÊME temps (souvent sans
    libellé). Sans temps (anciennes saisons), les lignes sans rang mêlent toutes les équipes : seule la ligne classée compte.
    Aucun libellé, ou deux libellés différents : équipe indéterminable (None), jamais devinée. Nationalité
    seulement pour la sélection dont le libellé est « France » (aucune autre donnée ne la porte)."""
    groupes: Dict[int, List[str]] = {}
    rang, temps = None, None
    for r in lignes or []:
        if r.get("status"):
            rang = None
            continue
        if r.get("rank"):
            rang, temps = r["rank"], r.get("time_s")
        elif temps is None or r.get("time_s") != temps:
            rang = None
        if rang and rang <= n:
            label = (riders.get(r.get("rider_id")) or {}).get("team")
            groupes.setdefault(rang, []).append(" ".join(str(label or "").split()))
    sortie = []
    for rang in sorted(groupes):
        noms: Dict[str, str] = {}
        for label in groupes[rang]:
            if label:
                noms.setdefault(netutil.normalize(label), label)
        equipe = None
        if len(noms) == 1:
            cle, nom = next(iter(noms.items()))
            equipe = {"name": nom, "equipe": True}
            if cle == "france":
                equipe.update(nationality="FRA", flag="fr", is_french=True)
        sortie.append({"rank": rang, "equipe": equipe})
    return sortie


def vainqueur_ttt(lignes: Optional[List[Dict[str, Any]]], riders: Dict[str, Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Équipe de rang 1 (objet `winner` sans identifiant de coureur), None si indéterminable."""
    p = podium_ttt(lignes, riders, 1)
    return p[0]["equipe"] if p else None


def meilleure_equipe_fr_ttt(lignes: Optional[List[Dict[str, Any]]], riders: Dict[str, Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    for p in podium_ttt(lignes, riders, 10 ** 6):
        if (p["equipe"] or {}).get("is_french"):
            return p
    return None


def normalize_rows(lignes: List[Dict[str, Any]], cle: str, riders: Dict[str, Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Lignes brutes `Results` -> liste de `Row` (SPEC §4.2) ; alimente `riders`. Ordre UCI (SortOrder)."""
    temps = _Temps()
    sortie: List[Dict[str, Any]] = []
    for lg in sorted(lignes, key=_ordre):
        rid, ref = rider_ref(lg)
        if rid is None:
            continue
        riders.setdefault(rid, ref)
        statut = _statut(lg)
        row = {"rank": None if statut else _rang(lg), "status": statut, "bib": _entier(lg.get("Bib")),
               "rider_id": rid, "time_s": None, "gap_s": None, "points": None, "bonus_s": None,
               "penalty_s": None, "uci_points": None}
        pcr = lg.get("PointPcR")
        if isinstance(pcr, (int, float)) and pcr:
            row["uci_points"] = _nombre_propre(float(pcr))
        valeur = lg.get("ResultValue")
        if statut is None and not _code_dans_valeur(lg):   # « REC » / « REL » dans ResultValue : pas un temps
            if cle in CLES_POINTS:
                row["points"] = _nombre_propre(_nombre(valeur))
            else:
                row["time_s"], row["gap_s"] = temps.convertir(valeur)
        if GARDER_BRUT:
            row["_rv"] = valeur
        sortie.append(row)
    return sortie


def normalize_team_rows(lignes: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Lignes brutes d'un classement par équipes -> `TeamRow`."""
    temps = _Temps()
    sortie = []
    for lg in sorted(lignes, key=_ordre):
        nom = team_name(lg.get("TeamName")) or team_name(lg.get("DisplayName"))
        if not nom:
            continue
        statut = _statut(lg)
        t, g = (None, None) if statut or _code_dans_valeur(lg) else temps.convertir(lg.get("ResultValue"))
        sortie.append({"rank": None if statut else _rang(lg), "team": nom, "nationality": _nation(lg.get("NationName")),
                       "time_s": t, "gap_s": g})
    return sortie


# --------------------------------------------------------------------------------------------------
# Appels réseau
# --------------------------------------------------------------------------------------------------

def _kendo(page_taille: int, skip: int, filtres: Optional[List[Tuple[str, Any]]] = None,
           tri: Optional[Tuple[str, str]] = None, **extra: Any) -> List[Tuple[str, Any]]:
    champs: List[Tuple[str, Any]] = [("take", page_taille), ("skip", skip), ("page", skip // page_taille + 1),
                                     ("pageSize", page_taille)]
    if tri:
        champs += [("sort[0][field]", tri[0]), ("sort[0][dir]", tri[1])]
    if filtres:
        champs.append(("filter[logic]", "and"))
        for n, (champ, val) in enumerate(filtres):
            champs += [(f"filter[filters][{n}][field]", champ), (f"filter[filters][{n}][operator]", "eq"),
                       (f"filter[filters][{n}][value]", val)]
    champs += list(extra.items())
    return champs


def _post(chemin: str, champs: Any, nom: str = "") -> Optional[Any]:
    """POST poli ; une page HTML d'erreur (HTTP 200) est détectée par netutil (réponse non JSON) -> nouvel essai."""
    for essai in (1, 2):
        rep = netutil.post_form_json(BASE + chemin, champs, headers=_HEADERS, retries=2, raw_name=nom)
        if rep is not None:
            return rep
        if essai == 1:
            print(f"[WARN] UCI : {chemin} sans réponse JSON exploitable, nouvel essai")
    return None


def _liste_paginee(chemin: str, filtres: Optional[List[Tuple[str, Any]]] = None, tri: Optional[Tuple[str, str]] = None,
                   taille: int = PAGE_SIZE, nom: str = "", **extra: Any) -> Optional[List[Dict[str, Any]]]:
    """Parcourt une grille Kendo (`{"data": [...], "total": N}`) ; None si la première page échoue."""
    sortie: List[Dict[str, Any]] = []
    total = None
    for _ in range(100):
        rep = _post(chemin, _kendo(taille, len(sortie), filtres, tri, **extra), f"{nom}_{len(sortie)}")
        if not isinstance(rep, dict) or not isinstance(rep.get("data"), list):
            if not sortie:
                return None
            print(f"[WARN] UCI : {chemin} interrompu après {len(sortie)} lignes")
            return sortie
        data = rep["data"]
        total = rep.get("total", total)
        sortie += [d for d in data if isinstance(d, dict)]
        if not data or (isinstance(total, int) and len(sortie) >= total):
            break
    return sortie


_BORNES: Optional[Dict[int, Tuple[str, str]]] = None


def season_bounds() -> Dict[int, Tuple[str, str]]:
    """{année: (début ISO, fin ISO)} des saisons UCI route (la saison N court de mi-octobre N-1 à mi-octobre N)."""
    global _BORNES
    if _BORNES is None:
        saisons = netutil.fetch_json(f"{BASE}/iframe/GetRestrictedResultsDisciplineSeasons/?disciplineId={DISCIPLINE_ROUTE}",
                                     raw_name="uci_saisons")
        _BORNES = {}
        for s in saisons if isinstance(saisons, list) else []:
            debut, fin = _date_iso((s or {}).get("StartDate")), _date_iso((s or {}).get("EndDate"))
            if isinstance(s, dict) and s.get("Year") and debut and fin:
                _BORNES[s["Year"]] = (debut, fin)
    return _BORNES


def season_for(day: Any) -> Optional[int]:
    """Année de la saison UCI route contenant la date `day` (objet date ou chaîne ISO)."""
    iso = day if isinstance(day, str) else day.isoformat()
    for annee, (debut, fin) in season_bounds().items():
        if debut <= iso <= fin:
            return annee
    return None


def get_season_id(year: int) -> Optional[int]:
    saisons = netutil.fetch_json(f"{BASE}/iframe/GetRestrictedResultsDisciplineSeasons/?disciplineId={DISCIPLINE_ROUTE}",
                                 raw_name="uci_saisons")
    if not isinstance(saisons, list):
        print("[WARN] UCI : liste des saisons indisponible")
        return None
    for s in saisons:
        if isinstance(s, dict) and s.get("Year") == year:
            return s.get("Id")
    print(f"[WARN] UCI : saison {year} introuvable")
    return None


def list_competitions(season_id: int) -> List[Dict[str, Any]]:
    """Courses hommes élite courues ou en cours (la liste DataRide ne contient pas les courses à venir)."""
    # Les trois filtres sont obligatoires, sinon l'UCI répond une page HTML d'erreur avec HTTP 200.
    filtres = [("RaceTypeId", 0), ("CategoryId", CATEGORY_MEN_ELITE), ("SeasonId", season_id)]
    brutes = _liste_paginee("/iframe/Competitions/", filtres, ("StartDate", "asc"), taille=100,
                            nom=f"uci_competitions_{season_id}", disciplineId=DISCIPLINE_ROUTE)
    if brutes is None:
        print(f"[WARN] UCI : liste des compétitions de la saison {season_id} indisponible")
        return []
    sortie, vus = [], set()
    for c in brutes:
        cid = c.get("CompetitionId")
        if cid is None or cid in vus:
            continue
        vus.add(cid)
        pays = str(c.get("CountryIsoCode3") or "").strip().upper() or None
        debut = _date_iso(c.get("StartDate"))
        sortie.append({"competition_id": cid, "name": " ".join(str(c.get("CompetitionName") or "").split()),
                       "country": pays, "flag": (str(c.get("FlagCode") or "").strip().lower() or netutil.flag_code(pays)),
                       "uci_class": str(c.get("ClassCode") or "").strip(), "start_date": debut,
                       "end_date": _date_iso(c.get("EndDate")) or debut})
    return sortie


def list_upcoming(year: int) -> List[Dict[str, Any]]:
    """Calendrier prévisionnel des courses à venir. Renvoie toujours [] : la liste du calendrier uci.org est chargée par
    le navigateur avec un jeton Bearer embarqué dans la page (non utilisé : ce ne serait pas un accès public documenté),
    DataRide n'expose que les courses déjà courues, et les conditions d'utilisation d'uci.org interdisent toute
    reproduction ou utilisation du site sans autorisation. Voir docs/recherche/calendrier_uci.md."""
    return []


# --------------------------------------------------------------------------------------------------
# Course complète
# --------------------------------------------------------------------------------------------------

def event_key(nom: str) -> Tuple[Optional[str], str]:
    """Libellé d'event UCI -> (clé de classement, portée). Portée « overall » (cumulé, ou résultat de la course) ou
    « stage » (variante calculée sur la seule étape : points / montagne / jeunes / équipes de l'étape)."""
    n = " ".join((nom or "").lower().split())
    portee_etape = n.startswith("stage ")
    if "youth" in n or "young" in n:
        base = "youth"
    elif "mountain" in n or "climb" in n:
        base = "mountain"
    elif "point" in n or "sprint" in n:
        base = "points"
    elif "team" in n:
        base = "teams"
    elif "combativ" in n or "aggress" in n:
        base = "combativity"
    elif "general" in n:
        return "gc", "overall"
    elif n in ("stage classification", "stage", "classification", "result", "results", "final classification"):
        return "stage", "overall"
    else:
        return None, "overall"
    return base, ("stage" if portee_etape else "overall")


def _numero_etape(nom: str) -> Tuple[Optional[int], str]:
    n = (nom or "").strip()
    if re.match(r"^prologue\b", n, re.I):
        return 0, "Prologue"
    m = re.match(r"^stage\s+(\d+)\s*([a-z])?\b", n, re.I)
    if m:
        suffixe = (m.group(2) or "").lower()
        return int(m.group(1)), f"Étape {m.group(1)}{suffixe}"
    return None, n


def suffixe_etape(s: Dict[str, Any]) -> str:
    """Suffixe de demi-étape lu dans le libellé (« Étape 3b » -> « b ») ; « » sans suffixe (« Étape 3 », prologue, course d'un jour)."""
    m = re.match(r"^Étape\s+\d+([a-z])$", str(s.get("name") or ""))
    return m.group(1) if m else ""


def ref_etape(s: Dict[str, Any]) -> str:
    """Identifiant d'étape « <n><suffixe> » (« 3a », « 3b » ; « 3 » sans suffixe ; « F » pour la course / le final sans numéro).
    Une étape sans suffixe garde exactement l'ancien identifiant (son numéro) : clés de notification et liens existants inchangés."""
    n = s.get("number")
    return "F" if n is None else f"{n}{suffixe_etape(s)}"


def cle_tri_etape(s: Dict[str, Any]) -> Tuple:
    """Clé de tri des étapes : numéro (sans numéro en dernier), date, puis suffixe de demi-étape lu dans le libellé
    (« Étape 3a » : sans suffixe < a < b < c). Sans le suffixe, 3a / 3b de même date restaient dans l'ordre de la source."""
    return (s.get("number") is None, s.get("number") if s.get("number") is not None else 0, s.get("date") or "", suffixe_etape(s))


_TYPES_ETAPE = {"IRR": "road", "ITT": "itt", "TTT": "ttt"}


def _classements_event(ev: Dict[str, Any], cle: str, riders: Dict[str, Dict[str, Any]]) -> Optional[List[Dict[str, Any]]]:
    eid = ev.get("EventId")
    lignes = _liste_paginee("/iframe/Results/", taille=PAGE_SIZE, nom=f"uci_results_{eid}",
                            disciplineId=DISCIPLINE_ROUTE, eventId=eid)
    if lignes is None:
        return None
    # Un event « par équipes » (contre-la-montre par équipes) liste quand même des coureurs : on regarde les lignes.
    if cle == "teams" or not any(str(l.get("DisplayName") or "").strip() for l in lignes):
        return normalize_team_rows(lignes)
    return normalize_rows(lignes, cle, riders)


def _event_vers_classements(race_label: str, events: Any, one_day_final: bool, riders: Dict[str, Dict[str, Any]],
                            complet: List[bool]) -> Dict[str, List[Dict[str, Any]]]:
    """Récupère les classements d'un Race (étape ou Final Classification) en associant chaque Event à une clé."""
    res: Dict[str, List[Dict[str, Any]]] = {}
    if not isinstance(events, list):
        return res
    for ev in events:
        nom = ev.get("EventName")
        cle, portee = event_key(nom)
        if cle == "gc" and one_day_final:
            cle = "stage"
        EVENTS_VUS[(nom, portee, cle)] += 1
        if cle is None:
            print(f"[INFO] UCI : EventName non reconnu {nom!r} ({race_label}), ignoré")
            continue
        if portee == "stage":
            continue  # variante de la seule étape : pas de clé dans le schéma (jamais substituée au cumulé)
        if cle in res:
            print(f"[INFO] UCI : deuxième event pour la clé {cle!r} ({nom!r}, {race_label}), ignoré")
            continue
        rows = _classements_event(ev, cle, riders)
        if rows is None:
            complet[0] = False
            print(f"[WARN] UCI : classement {nom!r} indisponible ({race_label})")
            continue
        res[cle] = rows
    return res


def _vide(res: Dict[str, List[Any]]) -> bool:
    return not any(res.get(k) for k in res)


# --------------------------------------------------------------------------------------------------
# Catégorie (hommes élite seulement) et championnats / Jeux olympiques : une course par épreuve
# --------------------------------------------------------------------------------------------------

CATEGORIE_ELITE = "men elite"
SUFFIXES_EPREUVE = ("", "-clm")     # identifiants possibles d'une compétition de championnat : uci-<cid>, uci-<cid>-clm
EPREUVES_FR = {"route": "course en ligne", "clm": "contre-la-montre", "ttt": "contre-la-montre par équipes"}
_EPREUVE_TYPE = {"IRR": "route", "ITT": "clm", "TTT": "ttt"}
_NOM_AUTRE = re.compile(r"women|female|femme|f[ée]minin|\bdames\b|mixed|mixte|junior|under.?\d\d|\bu\d\d\b|espoir|relay|relais", re.I)
_NOM_ELITE = re.compile(r"\bmen elite\b|\belite men\b|\bhommes [ée]lite\b", re.I)
_NOM_HOMMES = re.compile(r"(?<![a-z])men\s*$|\bmen'?s\b", re.I)
_COMP_TTT = re.compile(r"\bttt\b|\bteam tt\b|par [ée]quipe", re.I)
_COMP_CLM = re.compile(r"\bitt\b|\btt\b|c\.l\.m|\bclm\b|individual time trial", re.I)
_CONTINENTS = ((r"europ", "Championnats d'Europe"), (r"afri", "Championnats d'Afrique"), (r"\basia|\basie", "Championnats d'Asie"),
               (r"oc[ée]ania|oc[ée]anie", "Championnats d'Océanie"), (r"pan.?am", "Championnats panaméricains"))


def est_championnat(competition: Dict[str, Any]) -> bool:
    """Championnat (monde, continent, national) ou Jeux olympiques : DataRide y réunit plusieurs épreuves."""
    classe = str(competition.get("uci_class") or "").strip()
    return classe in selection.CHAMPIONNATS_LIBRES or classe == selection.CHAMPIONNAT_NATIONAL


def _homme_elite(race: Dict[str, Any]) -> Optional[bool]:
    """True / False d'après CategoryCode ; sans CategoryCode, d'après un RaceName explicite ; None si on ne sait pas."""
    categorie = " ".join(str(race.get("CategoryCode") or "").split()).lower()
    nom = str(race.get("RaceName") or "")
    if str(race.get("RaceTypeCode") or "").upper() == "TTM":
        return False                        # relais mixte, quelle que soit la catégorie annoncée
    if categorie:
        return categorie == CATEGORIE_ELITE
    if _NOM_AUTRE.search(nom):
        return False
    return True if _NOM_ELITE.search(nom) or _NOM_HOMMES.search(nom) else None


def filtrer_categorie(races: List[Dict[str, Any]], nom: str = "") -> List[Dict[str, Any]]:
    """Course ordinaire : jamais une épreuve féminine ou mixte ; si des étapes « Men Elite » existent, les étapes d'une
    autre catégorie sont écartées (une course .2U entièrement d'une autre catégorie masculine est gardée)."""
    def cat(r: Dict[str, Any]) -> str:
        return " ".join(str(r.get("CategoryCode") or "").split()).lower()
    gardees = [r for r in races if not (cat(r).startswith("women") or cat(r).startswith("mixed"))]
    if any(cat(r) == CATEGORIE_ELITE for r in gardees):
        gardees = [r for r in gardees if cat(r) in ("", CATEGORIE_ELITE)]
    if len(gardees) != len(races):
        print(f"[INFO] UCI : {nom} : {len(races) - len(gardees)} épreuve(s) d'une autre catégorie écartée(s)")
    return gardees


def epreuves_championnat(competition: Dict[str, Any], races: List[Dict[str, Any]]) -> List[Tuple[str, str, Dict[str, Any]]]:
    """[(suffixe, épreuve, Race)] des épreuves hommes élite d'un championnat : course en ligne (identifiant sans suffixe),
    contre-la-montre individuel (« -clm », sauf compétition consacrée au seul contre-la-montre d'après son nom) ; le
    contre-la-montre par équipes seulement pour une compétition qui lui est consacrée. Déterminé par la compétition et la
    ligne seules (jamais par les autres lignes déjà publiées) : les identifiants sont stables en cours de championnat."""
    nom_comp = str(competition.get("name") or "")
    comp_ttt = bool(_COMP_TTT.search(nom_comp))
    comp_clm = not comp_ttt and bool(_COMP_CLM.search(nom_comp))
    retenues: Dict[str, List[Tuple[str, Dict[str, Any]]]] = {}
    for r in races:
        elite = _homme_elite(r)
        type_code = str(r.get("RaceTypeCode") or "").upper()
        if elite is None:
            if len(races) != 1:
                print(f"[WARN] UCI : {nom_comp} : épreuve sans catégorie ignorée ({r.get('RaceName')!r})")
                continue
            elite = True                                   # une seule épreuve dans une compétition hommes élite
        if not elite:
            continue
        epreuve = _EPREUVE_TYPE.get(type_code)
        if epreuve is None:
            print(f"[WARN] UCI : {nom_comp} : type d'épreuve {type_code!r} inconnu, ignorée ({r.get('RaceName')!r})")
            continue
        if epreuve == "ttt" and not (comp_ttt or len(races) == 1):
            continue
        suffixe = "-clm" if epreuve == "clm" and not comp_clm else ""
        retenues.setdefault(suffixe, []).append((epreuve, r))
    sortie = []
    for suffixe in SUFFIXES_EPREUVE:
        liste = sorted(retenues.get(suffixe) or [], key=lambda x: _date_iso(x[1].get("StartDate")) or "")
        if not liste:
            continue
        if len(liste) > 1:
            print(f"[WARN] UCI : {nom_comp} : {len(liste)} épreuves hommes élite de même type, la plus récente est gardée")
        sortie.append((suffixe, liste[-1][0], liste[-1][1]))
    return sortie


def nom_championnat(competition: Dict[str, Any], epreuve: str) -> str:
    """Nom français et stable d'une épreuve : « Championnats du monde · contre-la-montre ». Famille non reconnue : nom de
    la source conservé, suivi de l'épreuve."""
    source = str(competition.get("name") or "")
    classe = str(competition.get("uci_class") or "").strip()
    famille = None
    if classe in ("CM", "WC"):
        famille = "Championnats du monde"
    elif classe in ("OG", "JO"):
        famille = "Jeux olympiques"
    elif classe == "CN" and competition.get("country") == "FRA":
        famille = "Championnats de France"
    elif classe == "CC":
        famille = next((libelle for motif, libelle in _CONTINENTS if re.search(motif, source, re.I)), None)
    return f"{famille or source} · {EPREUVES_FR[epreuve]}"


def _lire_races(competition: Dict[str, Any]) -> Optional[List[Dict[str, Any]]]:
    cid = competition.get("competition_id")
    races = _liste_paginee("/iframe/Races/", taille=100, nom=f"uci_races_{cid}", competitionId=cid,
                           disciplineId=DISCIPLINE_ROUTE)
    if races is None:
        print(f"[WARN] UCI : étapes de {competition.get('name') or cid} indisponibles")
    return races


def get_courses(competition: Dict[str, Any]) -> Optional[List[Dict[str, Any]]]:
    """Championnat / Jeux olympiques : une entrée par épreuve hommes élite, au format de `get_race`, avec en plus
    `suffixe`, `epreuve`, `nom` et `date`. None : liste indisponible ou vide (rien à conclure). Liste vide : la
    compétition n'a explicitement aucune épreuve hommes élite."""
    races = _lire_races(competition)
    if not races:
        return None
    sortie = []
    for suffixe, epreuve, race in epreuves_championnat(competition, races):
        data = _construire(competition, [race], un_jour_force=True)
        data.update(suffixe=suffixe, epreuve=epreuve, nom=nom_championnat(competition, epreuve),
                    date=_date_iso(race.get("StartDate")))
        sortie.append(data)
    return sortie


def get_race(competition: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Races -> Events -> Results d'une compétition. Renvoie
    {"stages", "final", "riders", "race_type", "stages_total": None, "complete"} ou None si Races est indisponible.
    Course d'un jour : une seule étape (number None) dont `results.stage` est le résultat ; `final` désigne alors le
    même dictionnaire de classements. `complete` est False si un classement n'a pas pu être lu (ne pas figer en cache)."""
    if est_championnat(competition):               # jamais un championnat « par étapes » : la course en ligne d'abord
        courses = get_courses(competition)
        return courses[0] if courses else None
    races = _lire_races(competition)
    if races is None:
        return None
    return _construire(competition, filtrer_categorie(races, competition.get("name") or ""))


def _construire(competition: Dict[str, Any], races: List[Dict[str, Any]], un_jour_force: bool = False) -> Dict[str, Any]:
    cid = competition.get("competition_id")
    nom_course = competition.get("name") or str(cid)
    final_rec = [r for r in races if str(r.get("RaceCode") or "").upper() == "F" or
                 str(r.get("RaceName") or "").strip().lower() == "final classification"]
    autres = [r for r in races if r not in final_rec]
    un_jour = un_jour_force or not autres or (len(autres) == 1 and not final_rec and _numero_etape(autres[0].get("RaceName"))[0] is None)
    riders: Dict[str, Dict[str, Any]] = {}
    complet = [True]
    ILLISIBLES.clear()

    stages: List[Dict[str, Any]] = []
    candidats = autres if autres else final_rec[:1]
    for r in candidats:
        numero, libelle = _numero_etape(r.get("RaceName"))
        if un_jour:
            numero, libelle = None, "Course"
        elif numero is None:
            print(f"[INFO] UCI : nom d'étape non reconnu {r.get('RaceName')!r} ({nom_course})")
        type_code = str(r.get("RaceTypeCode") or "").upper()
        if type_code not in _TYPES_ETAPE:
            print(f"[INFO] UCI : RaceTypeCode inconnu {type_code!r} ({nom_course}, {libelle}), traité comme route")
        events = _post("/iframe/Events/", {"disciplineId": DISCIPLINE_ROUTE, "raceId": r.get("Id")}, f"uci_events_{r.get('Id')}")
        if not isinstance(events, list):
            complet[0] = False
            print(f"[WARN] UCI : events de {nom_course} / {libelle} indisponibles")
            continue
        res = _event_vers_classements(f"{nom_course} / {libelle}", events, un_jour, riders, complet)
        if _vide(res):
            print(f"[INFO] UCI : {nom_course} / {libelle} sans résultat publié, ignorée")
            continue
        stages.append({"number": numero, "date": _date_iso(r.get("StartDate")), "name": libelle,
                       "start": (r.get("StartLocation") or "").strip() or None,
                       "finish": (r.get("EndLocation") or "").strip() or None,
                       "type": _TYPES_ETAPE.get(type_code, "road"), "results": res})

    # Numéros manquants (nom non reconnu) : ordre chronologique, sans inventer de libellé
    stages.sort(key=cle_tri_etape)

    final = None
    if un_jour:
        final = stages[0]["results"] if stages else None
    elif final_rec:
        events = _post("/iframe/Events/", {"disciplineId": DISCIPLINE_ROUTE, "raceId": final_rec[0].get("Id")},
                       f"uci_events_{final_rec[0].get('Id')}")
        if isinstance(events, list):
            fin = _event_vers_classements(f"{nom_course} / classement final", events, False, riders, complet)
            final = fin if not _vide(fin) else None
        else:
            complet[0] = False
            print(f"[WARN] UCI : events du classement final de {nom_course} indisponibles")

    # Dernière étape : l'UCI ne publie souvent que « Stage Classification » ; les classements cumulés de cette étape
    # sont par définition le classement final -> copiés depuis `final` uniquement pour les clés absentes.
    if final and not un_jour and stages:
        derniere = stages[-1]["results"]
        manquantes = [k for k in ("gc", "points", "mountain", "youth", "teams") if final.get(k) and not derniere.get(k)]
        for k in manquantes:
            derniere[k] = final[k]
        if manquantes:
            print(f"[INFO] UCI : {nom_course} / dernière étape : {manquantes} repris du classement final")

    if ILLISIBLES:
        print(f"[INFO] UCI : {nom_course} : {len(ILLISIBLES)} temps illisibles (ex. {ILLISIBLES[0]!r})")
    return {"stages": stages, "final": final, "riders": riders, "race_type": "one_day" if un_jour else "stage_race",
            "stages_total": None, "complete": complet[0]}


# --------------------------------------------------------------------------------------------------
# Tests locaux (sans réseau) : python uci.py
# --------------------------------------------------------------------------------------------------

def _tests() -> None:
    # Tri des étapes : demi-étapes de même numéro et de même date (a < b < c), sans suffixe avant a, sans numéro en dernier
    et = [{"number": 4, "date": "2016-04-01", "name": "Étape 4"}, {"number": 3, "date": "2016-03-31", "name": "Étape 3b"},
          {"number": None, "date": None, "name": "x"}, {"number": 3, "date": "2016-03-31", "name": "Étape 3c"},
          {"number": 3, "date": "2016-03-31", "name": "Étape 3a"}, {"number": 3, "date": "2016-03-31", "name": "Étape 3"}]
    assert [ref_etape(e) for e in [{"number": 3, "name": "Étape 3a"}, {"number": 3, "name": "Étape 3b"}, {"number": 3, "name": "Étape 3"}, {"number": 0, "name": "Prologue"}, {"number": None, "name": "Course"}]] == ["3a", "3b", "3", "0", "F"]
    assert [e["name"] for e in sorted(et, key=cle_tri_etape)] == ["Étape 3", "Étape 3a", "Étape 3b", "Étape 3c", "Étape 4", "x"]
    # Durées
    assert parse_duree("5:16:52") == 5 * 3600 + 16 * 60 + 52
    assert parse_duree("73:56:26") == 73 * 3600 + 56 * 60 + 26
    assert abs(parse_duree("28:16.61") - 1696.61) < 1e-6
    assert parse_duree("13") == 13 and parse_duree("6:26") == 386 and parse_duree("00") == 0
    assert parse_duree("abc") is None and parse_duree("") is None
    # Formats « h ' '' » et « H M S » (grands tours 2025)
    assert parse_duree("04h54'18''") == 4 * 3600 + 54 * 60 + 18 and parse_duree("19h56'53''") == 19 * 3600 + 56 * 60 + 53
    assert parse_duree("4H05\u203219\u2032\u2032") == 4 * 3600 + 5 * 60 + 19   # H majuscule, apostrophes ′ ′′
    assert parse_duree("4h05\u201919\u2019\u2019") == 4 * 3600 + 5 * 60 + 19   # apostrophes ’
    assert parse_duree('4h05\'19"') == 4 * 3600 + 5 * 60 + 19 and parse_duree("4h05'19\u2033") == 4 * 3600 + 5 * 60 + 19
    assert parse_duree("54'18''") == 54 * 60 + 18 and parse_duree("18''") == 18
    assert parse_duree("3 15  6") == 3 * 3600 + 15 * 60 + 6 and parse_duree("27 57 10") == 27 * 3600 + 57 * 60 + 10
    assert parse_duree("27  57   10") == 27 * 3600 + 57 * 60 + 10
    assert parse_duree("3 15") is None and parse_duree("3 75 10") is None and parse_duree("3 15 61") is None
    assert parse_duree("1.14.08") == 4448 and parse_duree("6.33.24") == 6 * 3600 + 33 * 60 + 24
    assert parse_duree("29,23,52") == 29 * 3600 + 23 * 60 + 52 and parse_duree("26;31;34") == 26 * 3600 + 31 * 60 + 34
    assert parse_duree("1.75.08") is None and parse_duree("1.14,08") is None and parse_duree("1.4.08") is None
    assert parse_duree('16:46:00"') == 16 * 3600 + 46 * 60 and parse_duree('9:53:00"') == 9 * 3600 + 53 * 60
    assert parse_duree("'03:55:33") == 3 * 3600 + 55 * 60 + 33
    assert parse_duree("4h35'42") == 4 * 3600 + 35 * 60 + 42 and parse_duree("3h19'01") == 3 * 3600 + 19 * 60 + 1
    assert parse_duree("3h61'01") is None
    assert abs(parse_duree("6'01''620") - 361.62) < 1e-9 and abs(parse_duree("5'14''886") - 314.886) < 1e-9
    assert parse_duree("6'61''620") is None and parse_duree("3'") is None and parse_duree("3'\"") is None
    for ambigu in ("4::37:02", "4:16:56::", "28:26..18", "+3::15", "3 13 19  0", 'a 6"', "+", "+-09", "0:44:53:984",
                   "03:05:12:00", "00:10:02:66", "4:57:265", "03:43:344"):
        assert parse_duree(ambigu) is None and parse_duree(ambigu.lstrip("+")) is None, ambigu
    assert parse_duree("04h54'") is None and parse_duree("04h61'18''") is None and parse_duree("1 2 3 4") is None
    # Dates
    assert _date_iso("/Date(1775944800000)/") == "2026-04-12"
    assert _date_iso("/Date(906328800000)/") == "1998-09-21"
    assert _date_iso(None) is None
    # Noms
    assert display_name("POGAČAR Tadej") == "Tadej Pogačar"
    assert display_name("VAN DER POEL Mathieu") == "Mathieu Van der Poel"
    assert display_name("DE LIE Arnaud") == "Arnaud De Lie"
    assert display_name("O'CONNOR Ben") == "Ben O'Connor"
    assert display_name("LAPORTE Christophe") == "Christophe Laporte"
    assert display_name("DUMOULIN Samuel") == "Samuel Dumoulin"
    assert display_name("GAUDU David") == "David Gaudu"
    assert display_name("MARTIN Guillaume") == "Guillaume Martin"
    assert display_name("Rider Only") == "Rider Only"
    assert split_name("SOLO") == ("", "Solo")
    assert team_name("UAE TEAM EMIRATES XRG") == "UAE Team Emirates XRG"
    assert team_name("GROUPAMA-FDJ UNITED") == "Groupama-FDJ United"
    assert team_name("TEAM VISMA | LEASE A BIKE") == "Team Visma | Lease a Bike"
    assert team_name("DECATHLON CMA CGM TEAM") == "Decathlon CMA CGM Team"
    assert team_name("COFIDIS") == "Cofidis"
    assert team_name("Q36.5 PRO CYCLING TEAM") == "Q36.5 Pro Cycling Team"
    assert team_name("") is None and team_name(None) is None
    assert _nation("FRA       ") == "FRA" and _nation(None) is None
    # Libellés d'events
    assert event_key("Stage Classification") == ("stage", "overall")
    assert event_key("Stage General Classification") == ("gc", "overall")
    assert event_key("General Classification") == ("gc", "overall")
    assert event_key("Points Classification") == ("points", "overall")
    assert event_key("Overall Points Classification") == ("points", "overall")
    assert event_key("Stage Points Classification") == ("points", "stage")
    assert event_key("Mountain Classification") == ("mountain", "overall")
    assert event_key("Stage Youth Classification") == ("youth", "stage")
    assert event_key("Overall Youth Classification") == ("youth", "overall")
    assert event_key("Team Classification") == ("teams", "overall")
    assert event_key("Bidule") == (None, "overall")
    assert _numero_etape("Stage 21") == (21, "Étape 21") and _numero_etape("Prologue") == (0, "Prologue")
    assert _numero_etape("Stage 3b") == (3, "Étape 3b") and _numero_etape("Final Classification")[0] is None

    def L(rang, nom, valeur, irm=None, nation="FRA       ", bib="1", pcr=None, so=None):
        return {"Rank": str(rang) if rang else "", "RankNumber": rang, "SortOrder": so or rang or 999, "Bib": bib,
                "DisplayName": nom, "BirthDate": "/Date(906328800000)/", "NationName": nation, "FlagCode": "fr",
                "TeamName": "COFIDIS", "ResultValue": valeur, "PointPcR": pcr, "Irm": irm}

    # Temps absolu du premier + écarts + même temps
    riders: Dict[str, Any] = {}
    rows = normalize_rows([L(1, "AAA Bob", "5:16:52", pcr=500.0), L(2, "BBB Cy", "+00"), L(3, "CCC Di", "+13"),
                           L(4, "DDD Ed", "s.t."), L(5, "EEE Fy", "+1:02:03"), L(6, "FFF Gi", "m.t."),
                           L(None, "GGG Hu", None, irm="DNF", so=7), L(None, "HHH Iv", None, irm="DNS", so=8)], "stage", riders)
    assert [r["time_s"] for r in rows[:6]] == [19012, 19012, 19025, 19025, 19012 + 3723, 19012 + 3723]
    assert [r["gap_s"] for r in rows[:6]] == [0, 0, 13, 13, 3723, 3723]
    assert rows[0]["uci_points"] == 500 and rows[1]["uci_points"] is None
    assert rows[6]["status"] == "DNF" and rows[6]["rank"] is None and rows[6]["time_s"] is None
    assert rows[7]["status"] == "DNS" and rows[0]["bib"] == 1 and rows[0]["rider_id"] == "aaa-bob-19980921"
    assert riders["aaa-bob-19980921"]["name"] == "Bob Aaa" and riders["aaa-bob-19980921"]["is_french"]
    rows = normalize_rows([L(1, "AAA Bob", "4:00:00"), L(2, "BBB Cy", "+0"), L(3, "CCC Di", "+1:32"), L(4, "DDD Ed", "+0"),
                           L(5, "EEE Fy", "+00")], "stage", {})
    assert [r["gap_s"] for r in rows] == [0, 0, 92, 92, 92] and rows[4]["time_s"] == 14492
    # Tous temps absolus (contre-la-montre, fractions)
    rows = normalize_rows([L(1, "AAA Bob", "28:16.61"), L(2, "BBB Cy", "28:30.10"), L(3, "CCC Di", "29:00.99")], "stage", {})
    assert [r["time_s"] for r in rows] == [1696, 1710, 1740] and [r["gap_s"] for r in rows] == [0, 14, 44]
    # Écarts avec fraction, premier écart sans premier temps
    rows = normalize_rows([L(1, "AAA Bob", "+0:12.5"), L(2, "BBB Cy", "+1:00")], "gc", {})
    assert rows[0]["gap_s"] == 12 and rows[0]["time_s"] is None and rows[1]["gap_s"] == 60
    # Formats h ' '' et H M S, avec écarts signés ; illisibles comptés sans ligne par valeur
    ILLISIBLES.clear()
    rows = normalize_rows([L(1, "AAA Bob", "04h54'18''"), L(2, "BBB Cy", "+0 0 12"), L(3, "CCC Di", "+ 1 2"),
                           L(4, "DDD Ed", "3 15"), L(5, "EEE Fy", "04h54'30''")], "gc", {})
    assert [r["time_s"] for r in rows] == [17658, 17670, None, None, 17670] and rows[1]["gap_s"] == 12
    assert ILLISIBLES == ["+ 1 2", "3 15"], ILLISIBLES
    ILLISIBLES.clear()
    rows = normalize_rows([L(1, "AAA Bob", "3 15  6"), L(2, "BBB Cy", "3 16  6")], "gc", {})
    assert [r["time_s"] for r in rows] == [11706, 11766] and rows[1]["gap_s"] == 60 and not ILLISIBLES
    # Statuts écrits dans ResultValue (Irm vide) : même traitement que le code Irm, pas comptés illisibles
    ILLISIBLES.clear()
    rows = normalize_rows([L(1, "AAA Bob", "4:00:00", so=1), L(None, "BBB Cy", "DNF", so=2), L(None, "CCC Di", " dns ", so=3),
                           L(None, "DDD Ed", "OTL", so=4), L(None, "EEE Fy", "dsq", so=5), L(None, "FFF Gi", "LAP", so=6),
                           L(7, "GGG Hu", "REL", so=7), L(2, "HHH Iv", "+12", so=8)], "stage", {})
    assert [r["status"] for r in rows] == [None, "DNF", "DNS", "OTL", "DSQ", "OTL", None, None]
    assert rows[1]["rank"] is None and rows[6]["rank"] == 7 and rows[6]["time_s"] is None and rows[7]["gap_s"] == 12
    assert not ILLISIBLES, ILLISIBLES
    rows = normalize_rows([L(None, "AAA Bob", "DNF", irm="DNS")], "stage", {})   # Irm prioritaire
    assert rows[0]["status"] == "DNS"
    rows = normalize_rows([L(1, "AAA Bob", "12"), L(None, "BBB Cy", "DNF", so=5)], "points", {})
    assert rows[1]["status"] == "DNF" and rows[1]["points"] is None
    eq = normalize_team_rows([{"Rank": "1", "RankNumber": 1, "SortOrder": 1, "TeamName": "A", "ResultValue": "3:00:00"},
                              {"Rank": "", "SortOrder": 2, "TeamName": "B", "ResultValue": "DNF"}])
    assert eq[1]["rank"] is None and eq[1]["time_s"] is None and not ILLISIBLES
    # Points / montagne
    rows = normalize_rows([L(1, "AAA Bob", "559"), L(2, "BBB Cy", "12.5"), L(3, "CCC Di", None)], "points", {})
    assert [r["points"] for r in rows] == [559, 12.5, None] and rows[0]["time_s"] is None
    # Statuts Irm
    rows = normalize_rows([L(None, "A B", None, irm="OTL", so=1), L(None, "C D", None, irm="ABD", so=2),
                           L(5, "E F", "+3", irm="REL", so=3)], "stage", {})
    assert [r["status"] for r in rows] == ["OTL", "DNF", None] and rows[2]["rank"] == 5
    # Lignes sans nom ignorées, tri par SortOrder
    rows = normalize_rows([L(2, "BBB Cy", "+5", so=2), L(1, "AAA Bob", "1:00:00", so=1), {"DisplayName": ""}], "stage", {})
    assert [r["rank"] for r in rows] == [1, 2]
    # Équipes
    eq = normalize_team_rows([{"Rank": "1", "RankNumber": 1, "SortOrder": 1, "TeamName": "UAE TEAM EMIRATES XRG",
                               "NationName": "UAE", "ResultValue": "3:00:00"},
                              {"Rank": "2", "RankNumber": 2, "SortOrder": 2, "TeamName": "COFIDIS", "ResultValue": "+0:12"}])
    assert eq[0]["time_s"] == 10800 and eq[1]["gap_s"] == 12 and eq[1]["time_s"] == 10812 and eq[0]["nationality"] == "UAE"
    # Paramètres Kendo : trois filtres + pagination
    ch = dict(_kendo(100, 200, [("RaceTypeId", 0), ("CategoryId", 22), ("SeasonId", 464)], ("StartDate", "asc"), disciplineId=10))
    assert ch["page"] == 3 and ch["skip"] == 200 and ch["filter[filters][2][field]"] == "SeasonId"
    # Corrections de source documentées
    import tempfile
    global _CORRECTIONS
    def _ms(j):
        return "/Date(%d)/" % (datetime.datetime.fromisoformat(j + "T00:00:00+00:00").timestamp() * 1000)
    def _src(corr):
        return {"valeur": corr[0], "uci": corr[1], "source": "Wikidata Q1 (P569)", "date": "2026-11-16"}
    avant = _CORRECTIONS
    try:
        _CORRECTIONS = {"test-jean-20000105": {"birth_date": _src(("2000-06-01", "2000-01-05"))},
                        "test-luc-20010417": {"nationality": _src(("RSA", "CHN"))},
                        "test-fra-20010101": {"nationality": _src(("FRA", "BEL"))}}
        rid, ref = rider_ref({"DisplayName": "TEST Jean", "BirthDate": _ms("2000-01-05"), "NationName": "FRA", "FlagCode": "fr"})
        assert rid == "test-jean-20000105" and ref["id"] == rid and ref["birth_date"] == "2000-06-01" and ref["is_french"]   # rider_id inchangé
        rid, ref = rider_ref({"DisplayName": "TEST Luc", "BirthDate": _ms("2001-04-17"), "NationName": "CHN", "FlagCode": "cn"})
        assert rid == "test-luc-20010417" and ref["nationality"] == "RSA" and ref["flag"] == "za" and not ref["is_french"]
        assert ref["birth_date"] == "2001-04-17"
        rid, ref = rider_ref({"DisplayName": "TEST Fra", "BirthDate": _ms("2001-01-01"), "NationName": "BEL", "FlagCode": "be"})
        assert ref["nationality"] == "FRA" and ref["flag"] == "fr" and ref["is_french"]
        # idempotent, et sans effet si l'UCI a changé depuis (valeur courante inattendue)
        assert [c["champ"] for c in corriger_ref("test-luc-20010417", dict(ref, nationality="RSA"))] == ["nationality"]
        assert corriger_ref("test-luc-20010417", {"nationality": "ITA", "flag": "it"}) == []
        # fichier : entrées invalides ignorées avec [WARN]
        with tempfile.TemporaryDirectory() as tmp:
            ch = os.path.join(tmp, "c.json")
            ok = {"valeur": "1997-06-14", "uci": "1997-06-15", "source": "Wikidata Q2 (P569)"}
            with open(ch, "w", encoding="utf-8") as fh:
                json.dump({"a-b-19970615": {"birth_date": ok, "nationality": {"valeur": "XX", "uci": "FRA", "source": "s"}},
                           "c-d-19970615": {"birth_date": dict(ok, source="")},
                           "e-f-19970615": {"birth_date": dict(ok, valeur="1997-13-40")},
                           "g-h-19990101": {"birth_date": ok}, "i-j-1": {"taille": ok}, "k-l-1": 3}, fh)
            res = charger_corrections(ch)
            assert list(res) == ["a-b-19970615"] and list(res["a-b-19970615"]) == ["birth_date"]
            assert charger_corrections(os.path.join(tmp, "absent.json")) == {}
    finally:
        _CORRECTIONS = avant
    # le fichier réel est valide : aucune entrée écartée
    reel = charger_corrections(CORRECTIONS_COUREURS)
    assert reel and all(c["source"].startswith("Wikidata Q") for v in reel.values() for c in v.values())
    _tests_epreuves()
    print("[OK] uci.py : tests locaux réussis")


def _tests_epreuves() -> None:
    def R(cat, typ, i=0, nom="", date="/Date(1700000000000)/"):
        return {"Id": i, "CategoryCode": cat, "RaceTypeCode": typ, "RaceName": nom, "StartDate": date, "RaceCode": "F"}
    monde = {"competition_id": 1, "name": "2026 UCI Road World Championships", "uci_class": "CM", "country": "CAN"}
    races = [R("Women Elite", "IRR", 1), R("Men Elite", "IRR", 2), R("Men Under 23", "ITT", 3), R("Men Elite", "ITT", 4),
             R("Men Elite", "TTM", 5), R("Mixed Elite", "TTM", 6), R("Women Elite", "ITT", 7), R("Men Elite", "TTT", 8)]
    assert [(x, e, r["Id"]) for x, e, r in epreuves_championnat(monde, races)] == [("", "route", 2), ("-clm", "clm", 4)]
    # chrono publié avant la course en ligne : même identifiant
    assert [(x, e) for x, e, _ in epreuves_championnat(monde, [R("Men Elite", "ITT", 4), R("Women Elite", "ITT", 7)])] == [("-clm", "clm")]
    # anciennes compétitions consacrées à une épreuve : identifiant sans suffixe
    for nom, typ, att in [("Championnats du Monde Route UCI / UCI Road World Championships - ME - ITT", "ITT", "clm"),
                          ("Champ. Continentaux Afrique CLM/African Continental Champ.TT", "ITT", "clm"),
                          ("Champ. Continentaux d'Afrique CLM par équipe/African Continental Cham. Team TT", "TTT", "ttt"),
                          ("Jeux Olympiques / Olympic Games ITT", "ITT", "clm")]:
        got = epreuves_championnat(dict(monde, name=nom), [R("Men Elite", typ)])
        assert [(x, e) for x, e, _ in got] == [("", att)], (nom, got)
    # épreuve féminine seule : rien, même unique
    assert epreuves_championnat(monde, [R("Women Elite", "IRR")]) == []
    # sans CategoryCode : RaceName explicite, sinon seulement s'il n'y a qu'une épreuve
    assert [r["Id"] for _, _, r in epreuves_championnat(monde, [R(None, "IRR", 1, "Individual Road Race - Women"),
                                                              R(None, "IRR", 2, "Individual Road Race - Men")])] == [2]
    assert epreuves_championnat(monde, [R(None, "IRR", 1, "Road Race"), R(None, "IRR", 2, "Course")]) == []
    assert len(epreuves_championnat(monde, [R(None, "IRR", 1, "Road Race")])) == 1
    assert nom_championnat(monde, "clm") == "Championnats du monde · contre-la-montre"
    assert nom_championnat({"uci_class": "CC", "name": "UEC Road European Championships 2026"}, "route") == "Championnats d'Europe · course en ligne"
    assert nom_championnat({"uci_class": "CC", "name": "Road Continental Pan-Am Championships"}, "route") == "Championnats panaméricains · course en ligne"
    assert nom_championnat({"uci_class": "CC", "name": "Jeux inconnus"}, "route") == "Jeux inconnus · course en ligne"
    # course ordinaire : jamais une étape d'une autre catégorie
    ord_ = [R("Men Elite", "IRR", 1), R("Women Elite", "IRR", 2), R("Men Under 23", "IRR", 3)]
    assert [r["Id"] for r in filtrer_categorie(ord_)] == [1]
    assert [r["Id"] for r in filtrer_categorie([R("Men Under 23", "IRR", 3), R("Women Elite", "IRR", 2)])] == [3]
    # chrono par équipes : libellé des seules lignes prouvées de l'équipe
    ref = {"a": {"team": "Une"}, "b": {"team": "Deux"}, "c": {"team": None}, "d": {"team": "France"}}
    L = lambda rid, rang, t=None: {"rider_id": rid, "rank": rang, "time_s": t}
    assert vainqueur_ttt([L("a", 1), L("b", None)], ref)["name"] == "Une"             # sans temps : la ligne classée seule
    assert vainqueur_ttt([L("a", 1, 60), L("c", None, 60), L("b", None, 75)], ref)["name"] == "Une"
    assert vainqueur_ttt([L("a", 1, 60), L("b", None, 60)], ref) is None              # contradiction
    assert vainqueur_ttt([L("c", 1, 60), L("c", None, 60)], ref) is None              # aucun libellé
    assert vainqueur_ttt([L("c", 1, 60), L("b", None, 60)], ref)["name"] == "Deux"
    assert meilleure_equipe_fr_ttt([L("b", 2), L("d", 3)], ref)["rank"] == 3

    # annulation et corrections d'étapes
    global _CORR_ETAPES
    avant, _CORR_ETAPES = _CORR_ETAPES, {"uci-9": {"2026-01-01": {"prologue": True, "type": "itt", "source": "s"}}}
    try:
        fiche = {"id": "uci-9", "riders": {"race-cancelled": {"is_french": True}, "a": {}}, "stages": [
            {"number": 1, "name": "Étape 1", "date": "2026-01-01", "type": "road", "results": {"stage": [{"rider_id": "a", "rank": 1}]}},
            {"number": 2, "name": "Étape 2", "date": "2026-01-02", "type": "road", "results": {"stage": [{"rider_id": "race-cancelled"}], "gc": [{"rider_id": "a", "rank": 1}]}},
            {"number": 3, "name": "Étape 3b", "date": "2026-01-03", "type": "road", "results": {"stage": [{"rider_id": "a", "rank": 1}]}}]}
        assert corriger_fiche(fiche) and not corriger_fiche(fiche)
        assert [(s["number"], s["name"], s["type"], s.get("cancelled", False)) for s in fiche["stages"]] == [
            (0, "Prologue", "itt", False), (1, "Étape 1", "road", True), (2, "Étape 2b", "road", False)]
        assert list(fiche["riders"]) == ["a"] and fiche["stages"][1]["results"]["stage"] == []
    finally:
        _CORR_ETAPES = avant


if __name__ == "__main__":
    _tests()
