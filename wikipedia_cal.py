#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Calendrier prévisionnel (courses À VENIR) hommes élite, lu sur Wikipédia (API MediaWiki).

Contenu de Wikipédia sous licence CC BY-SA 4.0 : l'interface doit créditer « Wikipédia » (lien vers la licence).
Étiquette de l'API (mediawiki.org/wiki/API:Etiquette) : User-Agent honnête de `netutil`, requêtes séquentielles
(une seule requête par année : toutes les pages demandées d'un coup via `titles=A|B|C`), `maxlag=5`, reprise
après une pause si le serveur est chargé.

Pages anglaises lues pour l'année Y : « Y UCI World Tour », « Y UCI ProSeries », « Y UCI Europe Tour » (calendriers),
« Y UCI Road World Championships », « Y European Road Championships », « Y French National Road Race Championships »
(championnats : dates seulement). Une page absente est ignorée sans erreur.

Seconde source : Wikipédia FRANÇAISE (fr.wikipedia.org), pages « UCI World Tour Y », « UCI ProSeries Y », « UCI Europe Tour Y »,
souvent créées bien avant les pages anglaises (en novembre, la ProSeries et l'Europe Tour de l'année suivante n'existent
qu'en français). Même étiquette d'API, une requête groupée par année et par langue. Pour une année, `list_calendar`
prend l'union EN + FR dédoublonnée (début à ± 1 jour + nom proche, ou même dates / pays / classe sans ambiguïté) ; les
lignes issues de la page française portent `source` = « wikipedia-fr ».

Hommes élite uniquement : on ne garde que les classes 1/2.UWT, 1/2.Pro, 1/2.1 et 1/2.2 ; sont exclues les classes
U23 (2.2U, 1.2U), les Coupes des nations U23 (1.Ncup, 2.Ncup), les juniors (MJ) et tout ce qui évoque les femmes.
Le parseur est heuristique (les tableaux Wikipédia n'ont pas de format imposé) : une ligne dont un champ manque
reste dans la liste avec ce champ à None, jamais complété par une valeur inventée.
"""

import datetime
import os
import html
import re
import time
import unicodedata
from typing import Any, Dict, List, Optional, Tuple

import netutil
import selection

API = "https://en.wikipedia.org/w/api.php"
API_FR = "https://fr.wikipedia.org/w/api.php"
MAXLAG = 5
PANNES: set = set()                             # (api, titres) dont une lecture a échoué pendant ce passage
REQUESTS = 0                                   # nombre de requêtes API émises (essai de conformité)

CALENDAR_PAGES = ["{y} UCI World Tour", "{y} UCI ProSeries", "{y} UCI Europe Tour"]
CALENDAR_PAGES_FR = ["UCI World Tour {y}", "UCI ProSeries {y}", "UCI Europe Tour {y}"]
CHAMP_PAGES = {
    "{y} UCI Road World Championships": ("CM", "Championnats du monde sur route", None),
    "{y} European Road Championships": ("CC", "Championnats d'Europe sur route", None),
    "{y} UEC European Road Championships": ("CC", "Championnats d'Europe sur route", None),
    "{y} French National Road Race Championships": ("CN", "Championnats de France sur route", "FRA"),
    "{y} French National Road Championships": ("CN", "Championnats de France sur route", "FRA"),
}
PAGE_DEFAULT_CLASS = {"UCI World Tour": "UWT", "UCI ProSeries": "Pro"}

_cache: Dict[int, Dict[str, str]] = {}
_cache_fr: Dict[int, Dict[str, str]] = {}

MONTHS = {"jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6, "jul": 7, "aug": 8, "sep": 9, "oct": 10,
          "nov": 11, "dec": 12}
_MON = r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\.?"
_D = r"(\d{1,2})(?:st|nd|rd|th)?"
_Y = r"(?:,?\s*(20\d\d))?"
_DATE_PATTERNS = [
    ("dm-dm", re.compile(rf"\b{_D}\s+{_MON}{_Y}\s*-\s*{_D}\s+{_MON}{_Y}\b", re.I)),
    ("d-dm", re.compile(rf"\b{_D}\s*-\s*{_D}\s+{_MON}{_Y}\b", re.I)),
    ("md-md", re.compile(rf"\b{_MON}\s+{_D}{_Y}\s*-\s*{_MON}\s+{_D}{_Y}\b", re.I)),
    ("md-d", re.compile(rf"\b{_MON}\s+{_D}\s*-\s*{_D}{_Y}\b", re.I)),
    ("dm", re.compile(rf"\b{_D}\s+{_MON}{_Y}\b", re.I)),
    ("md", re.compile(rf"\b{_MON}\s+{_D}{_Y}\b", re.I)),
]

# Nom de pays (anglais) -> code CIO/UCI à 3 lettres.
COUNTRY_NAMES = {
    "france": "FRA", "belgium": "BEL", "netherlands": "NED", "the netherlands": "NED", "germany": "GER",
    "switzerland": "SUI", "spain": "ESP", "italy": "ITA", "united kingdom": "GBR", "great britain": "GBR",
    "england": "GBR", "scotland": "GBR", "wales": "GBR", "denmark": "DEN", "norway": "NOR", "sweden": "SWE",
    "finland": "FIN", "portugal": "POR", "austria": "AUT", "poland": "POL", "czech republic": "CZE",
    "czechia": "CZE", "slovakia": "SVK", "slovenia": "SLO", "croatia": "CRO", "hungary": "HUN", "romania": "ROU",
    "bulgaria": "BUL", "serbia": "SRB", "turkey": "TUR", "türkiye": "TUR", "turkiye": "TUR", "greece": "GRE",
    "ireland": "IRL", "luxembourg": "LUX", "lithuania": "LTU", "latvia": "LVA", "estonia": "EST", "ukraine": "UKR",
    "belarus": "BLR", "russia": "RUS", "israel": "ISR", "monaco": "MON", "andorra": "AND", "cyprus": "CYP",
    "malta": "MLT", "georgia": "GEO", "armenia": "ARM", "azerbaijan": "AZE", "kazakhstan": "KAZ",
    "bosnia and herzegovina": "BIH", "north macedonia": "MKD", "albania": "ALB", "montenegro": "MNE",
    "kosovo": "KOS", "iceland": "ISL", "morocco": "MAR", "algeria": "ALG", "tunisia": "TUN", "egypt": "EGY",
    "rwanda": "RWA", "south africa": "RSA", "united arab emirates": "UAE", "oman": "OMA", "saudi arabia": "KSA",
    "qatar": "QAT", "australia": "AUS", "new zealand": "NZL", "china": "CHN", "japan": "JPN", "south korea": "KOR",
    "taiwan": "TPE", "thailand": "THA", "indonesia": "INA", "united states": "USA", "canada": "CAN",
    "mexico": "MEX", "argentina": "ARG", "brazil": "BRA", "colombia": "COL", "chile": "CHI", "ecuador": "ECU",
    "uruguay": "URU", "costa rica": "CRC", "cuba": "CUB", "eritrea": "ERI", "ethiopia": "ETH", "malaysia": "MAS",
    "turkmenistan": "TKM", "uzbekistan": "UZB", "iran": "IRN", "india": "IND", "kenya": "KEN",
}
# Noms de pays français (clés normalisées : sans accent, minuscules, tirets -> espaces) -> code CIO/UCI.
COUNTRY_NAMES_FR = {
    "france": "FRA", "belgique": "BEL", "pays bas": "NED", "allemagne": "GER", "suisse": "SUI", "espagne": "ESP",
    "italie": "ITA", "royaume uni": "GBR", "grande bretagne": "GBR", "angleterre": "GBR", "ecosse": "GBR",
    "pays de galles": "GBR", "danemark": "DEN", "norvege": "NOR", "suede": "SWE", "finlande": "FIN",
    "portugal": "POR", "autriche": "AUT", "pologne": "POL", "tchequie": "CZE", "republique tcheque": "CZE",
    "slovaquie": "SVK", "slovenie": "SLO", "croatie": "CRO", "hongrie": "HUN", "roumanie": "ROU",
    "bulgarie": "BUL", "serbie": "SRB", "turquie": "TUR", "grece": "GRE", "irlande": "IRL", "luxembourg": "LUX",
    "lituanie": "LTU", "lettonie": "LVA", "estonie": "EST", "ukraine": "UKR", "bielorussie": "BLR", "russie": "RUS",
    "israel": "ISR", "monaco": "MON", "andorre": "AND", "chypre": "CYP", "malte": "MLT", "georgie": "GEO",
    "armenie": "ARM", "azerbaidjan": "AZE", "kazakhstan": "KAZ", "bosnie herzegovine": "BIH",
    "macedoine du nord": "MKD", "albanie": "ALB", "montenegro": "MNE", "kosovo": "KOS", "islande": "ISL",
    "maroc": "MAR", "algerie": "ALG", "tunisie": "TUN", "egypte": "EGY", "rwanda": "RWA", "afrique du sud": "RSA",
    "emirats arabes unis": "UAE", "oman": "OMA", "arabie saoudite": "KSA", "qatar": "QAT", "australie": "AUS",
    "nouvelle zelande": "NZL", "chine": "CHN", "japon": "JPN", "coree du sud": "KOR", "taiwan": "TPE",
    "thailande": "THA", "indonesie": "INA", "etats unis": "USA", "canada": "CAN", "mexique": "MEX",
    "argentine": "ARG", "bresil": "BRA", "colombie": "COL", "chili": "CHI", "equateur": "ECU", "uruguay": "URU",
    "costa rica": "CRC", "cuba": "CUB", "erythree": "ERI", "ethiopie": "ETH", "malaisie": "MAS",
    "turkmenistan": "TKM", "ouzbekistan": "UZB", "iran": "IRN", "inde": "IND", "kenya": "KEN",
}
# Codes des modèles français qui diffèrent du code CIO/UCI.
CODES_FR_ALIAS = {"MAL": "MAS", "DAN": "DEN", "ALL": "GER", "PBA": "NED", "SUS": "SWE", "GRB": "GBR"}
_ISO2_TO_CODE: Dict[str, str] = {}
for _c, _f in netutil.FLAG_CODES.items():
    _ISO2_TO_CODE.setdefault(_f, _c)


# ---------------------------------------------------------------------------------------------- API MediaWiki
def _api(params: Dict[str, str], api: str = API) -> Optional[Dict[str, Any]]:
    """Une requête API (séquentielle, maxlag=5). Reprend après pause si le serveur répond « maxlag »."""
    global REQUESTS
    import urllib.parse
    qs = urllib.parse.urlencode(dict(params, format="json", formatversion="2", maxlag=str(MAXLAG)))
    for essai in range(3):
        REQUESTS += 1
        data = netutil.fetch_json(f"{api}?{qs}", retries=2)
        if not isinstance(data, dict):
            return None
        err = data.get("error")
        if isinstance(err, dict) and err.get("code") == "maxlag":
            print(f"[WARN] Wikipédia : serveur chargé (maxlag), nouvel essai dans {5 * (essai + 1)} s")
            time.sleep(5 * (essai + 1))
            continue
        if err:
            print(f"[WARN] Wikipédia : erreur API {err.get('code')}")
            return None
        return data
    return None


def _wikitexts(titles: List[str], api: str = API) -> Dict[str, str]:
    """Wikitexte des pages existantes (clé = titre demandé), en UNE requête ; repli page par page si elle échoue."""
    def une_requete(lot: List[str]) -> Optional[Dict[str, str]]:
        data = _api({"action": "query", "prop": "revisions", "rvprop": "content", "rvslots": "main",
                     "redirects": "1", "titles": "|".join(lot)}, api)
        if data is None:
            return None
        q = data.get("query") or {}
        vers_final = {t: t for t in lot}
        for lien in (q.get("normalized") or []) + (q.get("redirects") or []):
            for t, f in list(vers_final.items()):
                if f == lien.get("from"):
                    vers_final[t] = lien.get("to")
        par_titre = {}
        for p in q.get("pages") or []:
            if p.get("missing") or not p.get("revisions"):
                continue
            slot = (p["revisions"][0].get("slots") or {}).get("main") or {}
            if slot.get("content"):
                par_titre[p.get("title")] = slot["content"]
        return {t: par_titre[f] for t, f in vers_final.items() if f in par_titre}

    res = une_requete(titles)
    if res is None:
        res = {}
        for t in titles:
            lu = une_requete([t])
            if lu is None:                      # panne (une page absente, elle, donne une réponse valide et vide)
                PANNES.add((api, tuple(titles)))
            res.update(lu or {})
    return res


def fetch_pages(year: int) -> Dict[str, str]:
    """Wikitexte des pages de l'année (titre demandé -> wikitexte), mémorisés pour le passage."""
    if year not in _cache:
        titres = [p.format(y=year) for p in CALENDAR_PAGES] + [p.format(y=year) for p in CHAMP_PAGES]
        _cache[year] = _wikitexts(titres)
    return _cache[year]


def fetch_pages_fr(year: int) -> Dict[str, str]:
    """Wikitexte des trois pages de calendrier françaises de l'année (une requête), mémorisés pour le passage."""
    if year not in _cache_fr:
        _cache_fr[year] = _wikitexts([p.format(y=year) for p in CALENDAR_PAGES_FR], API_FR)
    return _cache_fr[year]


# ---------------------------------------------------------------------------------------------- texte / wikitexte
def _split_top(s: str, seps: Tuple[str, ...]) -> List[str]:
    """Découpe sur les séparateurs situés hors [[…]] et {{…}}."""
    out, cur, depth, i = [], [], 0, 0
    while i < len(s):
        two = s[i:i + 2]
        if two in ("[[", "{{"):
            depth += 1
            cur.append(two)
            i += 2
        elif two in ("]]", "}}"):
            depth = max(0, depth - 1)
            cur.append(two)
            i += 2
        elif depth == 0 and two in seps:
            out.append("".join(cur))
            cur = []
            i += 2
        else:
            cur.append(s[i])
            i += 1
    out.append("".join(cur))
    return out


def _strip_attrs(cell: str) -> str:
    """« rowspan=2 | texte » -> « texte » (la barre d'attributs hors liens/modèles)."""
    parts, depth, i = None, 0, 0
    while i < len(cell):
        two = cell[i:i + 2]
        if two in ("[[", "{{"):
            depth += 1
            i += 2
        elif two in ("]]", "}}"):
            depth = max(0, depth - 1)
            i += 2
        elif cell[i] == "|" and depth == 0:
            parts = (cell[:i], cell[i + 1:])
            break
        else:
            i += 1
    if parts and "=" in parts[0]:
        return parts[1].strip()
    return cell.strip()


_FLAG_TPL = re.compile(r"\{\{\s*(?:flag\w*|ioc\w*|fis|drapeau\w*|pays)\s*\|[^{}]*\}\}", re.I)


def _plain(s: str) -> str:
    """Wikitexte -> texte brut (liens réduits à leur libellé, modèles de drapeau supprimés, autres modèles dépliés)."""
    s = re.sub(r"<!--.*?-->", "", s, flags=re.S)
    s = re.sub(r"<ref[^>]*/>|<ref[^>]*>.*?</ref>", "", s, flags=re.S | re.I)
    s = re.sub(r"<br\s*/?>", " ", s, flags=re.I)
    s = _FLAG_TPL.sub(" ", s)
    s = re.sub(r"\{\{\s*[A-Z]{3}\s*\}\}", " ", s)
    # modèles français : {{1er}}, {{er}}, {{Date|19|janvier|2027}}, <sup>er</sup>, {{France}} (drapeau seul)
    s = re.sub(r"\{\{\s*date-?\s*\|\s*(\d{1,2})(?:er)?\s*\|\s*([^|{}]+?)\s*(?:\|\s*(\d{4}))?\s*\}\}",
               lambda m: " ".join(x for x in m.groups() if x), s, flags=re.I)
    s = re.sub(r"\{\{\s*1(?:er|re)\s*\}\}", "1", s, flags=re.I)
    s = re.sub(r"\{\{\s*(?:er|re|e|ère)\s*\}\}|<sup>\s*(?:er|re|e|ère|ème)\s*</sup>", "", s, flags=re.I)
    s = re.sub(r"\{\{\s*([^{}|]+?)\s*\}\}", lambda m: " " if country_code(m.group(1)) else m.group(0), s)
    s = re.sub(r"\[\[\s*(?:File|Image|Fichier):[^\]]*\]\]", " ", s, flags=re.I)
    for _ in range(3):
        s = re.sub(r"\{\{\s*[^{}|]*\|([^{}]*)\}\}", lambda m: m.group(1).split("|")[-1].split("=")[-1], s)
    s = re.sub(r"\[\[([^\]|]*)\|([^\]]*)\]\]", r"\2", s)
    s = re.sub(r"\[\[([^\]]*)\]\]", r"\1", s)
    s = re.sub(r"\[https?://\S+\s+([^\]]*)\]", r"\1", s)
    s = re.sub(r"<[^>]+>", " ", s)
    s = s.replace("'''", "").replace("''", "")
    return " ".join(html.unescape(s).replace("\xa0", " ").split())


def _nom_course(raw: str) -> Optional[str]:
    """Nom de la course : libellé du premier lien non-fichier, sinon texte brut ; sans année en tête ni suffixe."""
    sans = re.sub(r"\[\[\s*(?:File|Image|Fichier):[^\]]*\]\]", " ", raw, flags=re.I)
    sans = _FLAG_TPL.sub(" ", sans)
    nom = None
    for m in re.finditer(r"\[\[([^\]|]*)(?:\|([^\]]*))?\]\]", sans):
        cand = _plain((m.group(2) or m.group(1)).strip())
        if country_code(cand):                      # lien vers un pays (drapeau en wikitexte) : pas le nom
            continue
        nom = re.sub(r"\s*\((?:race|cycling race|cycle race|course cycliste|compétition cycliste|épreuve cycliste)\)$",
                     "", cand, flags=re.I)
        break
    if not nom:
        nom = _plain(sans)
    nom = re.sub(r"^20\d\d\s+|\s+20\d\d$", "", _plain(nom)).strip(" -–,;")
    return nom or None


def country_code(valeur: str) -> Optional[str]:
    v = (valeur or "").strip()
    if not v:
        return None
    if re.fullmatch(r"[A-Za-z]{3}", v) and v.upper() in netutil.FLAG_CODES:
        return v.upper()
    if v.upper() in CODES_FR_ALIAS:
        return CODES_FR_ALIAS[v.upper()]
    if v.lower() in COUNTRY_NAMES:
        return COUNTRY_NAMES[v.lower()]
    if re.fullmatch(r"[A-Z]{3}", v):
        return v
    if v.lower() in _ISO2_TO_CODE:
        return _ISO2_TO_CODE[v.lower()]
    n = re.sub(r"^(?:la|le|les|l|du|des|de la|de l|d|de)\s+", "", netutil.normalize(v))   # « la France », « l'Italie »
    return COUNTRY_NAMES_FR.get(n)


_FLAG_VALUE = re.compile(r"\{\{\s*(?:flag\w*|ioc\w*|fis|drapeau\w*|pays)\s*\|\s*([^|{}]+)", re.I)


def pays_dans(raw: str) -> Optional[str]:
    """Premier pays trouvé dans un fragment de wikitexte : modèle de drapeau, {{FRA}}, fichier « Flag of X.svg »."""
    for m in _FLAG_VALUE.finditer(raw or ""):
        code = country_code(m.group(1))
        if code:
            return code
    m = re.search(r"\{\{\s*([A-Z]{3})\s*\}\}", raw or "")
    if m:
        return CODES_FR_ALIAS.get(m.group(1), m.group(1))
    for m in re.finditer(r"\{\{\s*([^{}|]+?)\s*\}\}", raw or ""):          # {{France}}, {{Belgique}}
        code = country_code(m.group(1))
        if code:
            return code
    m = re.search(r"Drapeau (?:de |du |des |d')\s*(?:la |l')?([^.\]|]+?)\.(?:svg|png)", raw or "")
    if m:
        return country_code(m.group(1))
    m = re.search(r"Flag of ([A-Za-z .'ü-]+?)\.(?:svg|png)", raw or "")
    if m:
        return country_code(m.group(1).replace("the ", "") if m.group(1).startswith("the ") else m.group(1))
    return None


def _pays_texte(raw: str) -> Optional[str]:
    """Pays écrit en toutes lettres (« France », « [[Belgium]] ») dans un fragment sans drapeau."""
    txt = _plain(raw)
    code = country_code(txt)
    if code:
        return code
    for part in re.split(r"[,/;]| and ", txt):
        code = country_code(part.strip())
        if code:
            return code
    return None


# ---------------------------------------------------------------------------------------------- dates
_MOIS_FR = {"janvier": "jan", "janv": "jan", "fevrier": "feb", "fevr": "feb", "mars": "mar", "avril": "apr",
            "avr": "apr", "mai": "may", "juin": "jun", "juillet": "jul", "juil": "jul", "aout": "aug",
            "septembre": "sep", "sept": "sep", "octobre": "oct", "novembre": "nov", "decembre": "dec"}
_MOIS_FR_RX = re.compile(r"\b(" + "|".join(sorted(_MOIS_FR, key=len, reverse=True)) + r")\b\.?")


def _dates_fr_vers_en(t: str) -> str:
    """« du 19 au 24 janvier », « 1er mars », « 22 et 23 mars » -> « 19-24 jan », « 1 mar », « 22-23 mar »."""
    t = unicodedata.normalize("NFKD", t).encode("ascii", "ignore").decode().lower()
    t = re.sub(r"\b(\d{1,2})\s*(?:er|ere|re)\b", r"\1", t)
    t = _MOIS_FR_RX.sub(lambda m: _MOIS_FR[m.group(1)], t)
    t = re.sub(r"\bdu\s+(?=\d)", "", t)
    return re.sub(r"\s+(?:au|et)\s+(?=\d)", "-", t)


def parse_dates(texte: str, annee: int, fr: bool = False) -> Optional[Tuple[str, str]]:
    """« 19–24 January », « 31 Jan – 2 Feb », « January 19–24, 2027 », « 30 March » -> (début, fin) ISO, ou None.
    `fr=True` : dates françaises (« 19 au 24 janvier », « 1er mars », « 31 janvier au 2 février »)."""
    t = _plain(texte)
    if fr:
        t = _dates_fr_vers_en(t)
    t = re.sub(r"\s*(?:[–—−‒-]|&ndash;|\bto\b)\s*", "-", t, flags=re.I)
    for kind, rx in _DATE_PATTERNS:
        m = rx.search(t)
        if not m:
            continue
        g = m.groups()
        try:
            if kind == "dm-dm":
                d1, m1, y1, d2, m2, y2 = g
            elif kind == "d-dm":
                d1, d2, m1, y1 = g
                m2, y2 = m1, y1
            elif kind == "md-md":
                m1, d1, y1, m2, d2, y2 = g
            elif kind == "md-d":
                m1, d1, d2, y1 = g
                m2, y2 = m1, y1
            elif kind == "dm":
                d1, m1, y1 = g
                d2, m2, y2 = d1, m1, y1
            else:
                m1, d1, y1 = g
                d2, m2, y2 = d1, m1, y1
            a1 = int(y1 or y2 or annee)
            a2 = int(y2 or y1 or annee)
            debut = datetime.date(a1, MONTHS[m1[:3].lower()], int(d1))
            fin = datetime.date(a2, MONTHS[m2[:3].lower()], int(d2))
            if fin < debut and not (y1 or y2):
                if kind == "d-dm" and fin.month > 1:         # « 30-2 mars » : le premier jour est dans le mois précédent
                    debut = debut.replace(month=fin.month - 1)
                elif kind == "d-dm":                          # « 30-2 janvier » -> 30 décembre de l'année précédente
                    debut = debut.replace(year=debut.year - 1, month=12)
                elif debut.month == 12 and fin.month == 1:    # chevauchement d'année (« 28 décembre – 3 janvier »)
                    fin = fin.replace(year=fin.year + 1)
            if fin < debut:
                return None
            return debut.isoformat(), fin.isoformat()
        except (ValueError, KeyError):
            continue
    return None


# ---------------------------------------------------------------------------------------------- tableaux
def parse_tables(wikitexte: str) -> List[Dict[str, Any]]:
    """Tableaux `{| … |}` : {"headings": [titres de section], "headers": [noms de colonnes en minuscules],
    "rows": [[cellules brutes]]}. Les lignes uniquement composées de « ! » sont des en-têtes (la première donne
    les noms de colonnes) ; un « ! » dans une ligne de données est une cellule ordinaire."""
    wt = re.sub(r"<!--.*?-->", "", wikitexte, flags=re.S)
    wt = re.sub(r"<ref[^>]*/>|<ref[^>]*>.*?</ref>", "", wt, flags=re.S | re.I)
    titres: List[Tuple[int, str]] = []
    tables: List[Dict[str, Any]] = []
    cur: Optional[Dict[str, Any]] = None
    row: Optional[Dict[str, Any]] = None
    prof = 0

    def clore_table() -> None:
        entetes = [r["cells"] for r in cur["_lignes"] if r["bang"] and r["bang"] == len(r["cells"])]
        cur["headers"] = [_plain(c).lower() for c in entetes[0]] if entetes else []
        cur["rows"] = [r["cells"] for r in cur["_lignes"] if r["cells"] and r["bang"] != len(r["cells"])]
        del cur["_lignes"]
        tables.append(cur)

    for line in wt.splitlines():
        s = line.strip()
        m = re.match(r"^(={2,6})\s*(.*?)\s*\1\s*$", s)
        if m and prof == 0:
            niv = len(m.group(1))
            titres = [t for t in titres if t[0] < niv] + [(niv, _plain(m.group(2)))]
            continue
        if s.startswith("{|"):
            prof += 1
            if prof == 1:
                cur = {"headings": [t[1] for t in titres], "_lignes": []}
                row = None
            continue
        if cur is None:
            continue
        if s.startswith("|}"):
            prof -= 1
            if prof == 0:
                clore_table()
                cur = None
            continue
        if prof > 1 or s.startswith("|+"):
            continue
        if s.startswith("|-"):
            row = None
        elif s[:1] in ("|", "!"):
            bang = s[0] == "!"
            cellules = [_strip_attrs(c) for c in _split_top(s[1:], ("||", "!!") if bang else ("||",))]
            if row is None:
                row = {"cells": [], "bang": 0}
                cur["_lignes"].append(row)
            row["cells"].extend(cellules)
            row["bang"] += len(cellules) if bang else 0
        elif row is not None and row["cells"] and s:
            row["cells"][-1] += " " + s
    return tables


# ---------------------------------------------------------------------------------------------- lignes -> courses
_CLASSE_RX = re.compile(r"^[12]\.(?:UWT|Pro|HC|Ncup|\d[A-Z]*|MJ\w*|WWT|W\w*)$", re.I)
_CLASSE_PARTOUT = re.compile(r"\b([12])\.(UWT|Pro)\b", re.I)
_CLASSES_HOMMES = {"UWT", "PRO", "1", "2"}                    # suffixes retenus (hommes élite)
CODES_CHAMP = {"CN", "CC", "CM", "WC"}


def _norm_classe(txt: str) -> Optional[str]:
    """Texte -> classe UCI normalisée (« 2.uwt » -> « 2.UWT »), « CN »/« CC »/« CM », ou None."""
    t = _plain(txt).replace(" ", "")
    if t.upper() in CODES_CHAMP:
        return t.upper()
    if _CLASSE_RX.match(t):
        a, b = t.split(".", 1)
        return f"{a}.{'UWT' if b.upper() == 'UWT' else 'Pro' if b.upper() == 'PRO' else b.upper() if not b.isdigit() else b}"
    m = _CLASSE_PARTOUT.search(txt)
    if m:
        return f"{m.group(1)}.{'UWT' if m.group(2).upper() == 'UWT' else 'Pro'}"
    return None


def classe_hommes_elite(classe: Optional[str]) -> bool:
    """Vrai pour 1/2.UWT, 1/2.Pro, 1/2.1, 1/2.2 ; faux pour 2.2U, 1.Ncup, MJ, WWT…"""
    if not classe or "." not in classe:
        return classe in CODES_CHAMP
    return classe.split(".", 1)[1].upper() in _CLASSES_HOMMES


def _index_colonne(headers: List[str], *mots: str) -> Optional[int]:
    for i, h in enumerate(headers):
        if any(mot in h for mot in mots):
            return i
    return None


_EXCLU_LIGNE = re.compile(r"women|cancel|postponed|\bfemmes?\b|f[ée]minin|\bdames?\b|annul|report[ée]|supprim[ée]"
                          r"|<\s*(?:s|del|strike)\s*>", re.I)
_EXCLU_SECTION = re.compile(r"women|junior|under.?23|\bu23\b|youth|mixed|femmes?|f[ée]minin|espoirs?|moins de 23"
                            r"|mixte|jeunes|annul|report[ée]", re.I)


def ligne_vers_course(cells: List[str], headers: List[str], annee: int, classe_defaut: Optional[str],
                      indice_section: str = "", lang: str = "en") -> Optional[Dict[str, Any]]:
    """Une ligne de tableau -> UpcomingRace (sans category/flag), ou None si ce n'est pas une ligne de course
    (pas de date ou pas de nom). Champs introuvables : None."""
    brut = " ".join(cells)
    fr = lang == "fr"
    source = "wikipedia-fr" if fr else "wikipedia"
    if _EXCLU_LIGNE.search(brut):
        return None
    n = len(cells)
    hd = headers if len(headers) == n else []
    i_date = _index_colonne(hd, "date")
    dates = parse_dates(cells[i_date], annee, fr) if i_date is not None else None
    if dates is None and fr and i_date is not None and indice_section:      # « 14-17 » sous le titre « Janvier »
        dates = parse_dates(f"{cells[i_date]} {indice_section}", annee, True)
    if dates is None:
        i_date = None
        for i, c in enumerate(cells):
            dates = parse_dates(c, annee, fr)
            if dates:
                i_date = i
                break
    if dates is None:
        return None
    i_course = _index_colonne(hd, "race", "name", "event", "competition", "course", "épreuve", "epreuve", "compétition", "nom")
    if i_course is None or i_course == i_date:
        i_course = None
        for i, c in enumerate(cells):
            txt = _plain(c)
            if i == i_date or not re.search(r"[A-Za-zÀ-ÿ]{3}", txt) or _norm_classe(c) or country_code(txt):
                continue
            i_course = i
            break
    if i_course is None:
        return None
    nom = _nom_course(cells[i_course])
    if not nom:
        return None
    # classe : colonne dédiée, sinon cellule qui est une classe, sinon titre de section, sinon défaut de la page
    classe = None
    i_cl = _index_colonne(hd, "class", "category", "rank", "type", "classe", "catégorie", "categorie", "cat.")
    if i_cl is not None:
        classe = _norm_classe(cells[i_cl])
    if classe is None:
        for i, c in enumerate(cells):
            if i not in (i_date, i_course) and _norm_classe(c):
                classe = _norm_classe(c)
                break
    if classe is None and indice_section:
        m = re.search(r"\b([12])\.(UWT|Pro|1|2)\b", indice_section, re.I)
        if m:
            classe = _norm_classe(f"{m.group(1)}.{m.group(2)}")
    if classe is None and classe_defaut:
        un_jour = dates[0] == dates[1]
        classe = f"{'1' if un_jour else '2'}.{classe_defaut}"
    # pays : drapeau dans la cellule du nom, puis colonne pays/lieu, puis premier drapeau de la ligne
    pays = pays_dans(cells[i_course])
    if pays is None:
        i_p = _index_colonne(hd, "country", "location", "venue", "nation", "host", "pays", "lieu", "localisation")
        if i_p is not None:
            pays = pays_dans(cells[i_p]) or _pays_texte(cells[i_p])
    if pays is None:
        pays = pays_dans(" ".join(c for i, c in enumerate(cells) if i != i_date))
    return {"name": nom, "country": pays, "flag": netutil.flag_code(pays), "uci_class": classe,
            "category": selection.categorie_classe(classe or "") if classe and "." in classe else None,
            "start_date": dates[0], "end_date": dates[1], "source": source}


def _lignes_liste(wikitexte: str) -> List[Tuple[str, List[str]]]:
    """Repli pour une page sans tableau de calendrier : lignes à puces « * 19 au 24 janvier : {{Drapeau|AUS}} [[Course]] (2.UWT) »
    -> (titre de section, [cellule date, cellule course]). Une ligne sans « : » ni tiret long est ignorée."""
    wt = re.sub(r"<!--.*?-->", "", wikitexte, flags=re.S)
    wt = re.sub(r"<ref[^>]*/>|<ref[^>]*>.*?</ref>", "", wt, flags=re.S | re.I)
    titres: List[Tuple[int, str]] = []
    sortie: List[Tuple[str, List[str]]] = []
    for line in wt.splitlines():
        s = line.strip()
        m = re.match(r"^(={2,6})\s*(.*?)\s*\1\s*$", s)
        if m:
            niv = len(m.group(1))
            titres = [t for t in titres if t[0] < niv] + [(niv, _plain(m.group(2)))]
        elif s[:1] in ("*", "#"):
            corps = s.lstrip("*# ").strip()
            morceaux = _split_top(corps, (" :", " –", " —"))
            if len(morceaux) >= 2:
                reste = " ".join(morceaux[1:]).lstrip(": ")
                classe = re.search(r"\(\s*([12]\.[A-Za-z0-9]+)\s*\)", reste)       # « (2.UWT) » : cellule à part
                cellules = [morceaux[0], re.sub(r"\(\s*[12]\.[A-Za-z0-9]+\s*\)", "", reste)]
                sortie.append((" / ".join(t[1] for t in titres), cellules + ([classe.group(1)] if classe else [])))
    return sortie


def parse_calendar_page(titre: str, wikitexte: str, annee: int, lang: str = "en") -> List[Dict[str, Any]]:
    """Courses hommes élite d'une page de calendrier (World Tour / ProSeries / Europe Tour), anglaise ou française
    (`lang="fr"` : dates et pays français, `source` = « wikipedia-fr »)."""
    base = re.sub(r"\s*\d{4}\s*$|^\d{4}\s+", "", titre)
    defaut = PAGE_DEFAULT_CLASS.get(base)
    courses: List[Dict[str, Any]] = []
    for tab in parse_tables(wikitexte):
        sections = " / ".join(tab["headings"])
        if _EXCLU_SECTION.search(sections):
            continue
        for cells in tab["rows"]:
            c = ligne_vers_course(cells, tab["headers"], annee, defaut, tab["headings"][-1] if tab["headings"] else "",
                                  lang)
            if not c:
                continue
            if c["uci_class"] and not classe_hommes_elite(c["uci_class"]):
                continue
            courses.append(c)
    if not courses and lang == "fr":                 # page française sans tableau exploitable : lignes à puces
        for section, cells in _lignes_liste(wikitexte):
            if _EXCLU_SECTION.search(section):
                continue
            c = ligne_vers_course(cells, [], annee, defaut, section.split(" / ")[-1], lang)
            if c and (not c["uci_class"] or classe_hommes_elite(c["uci_class"])):
                courses.append(c)
    return courses


def parse_championship_page(wikitexte: str, annee: int, classe: str, nom: str,
                            pays_force: Optional[str]) -> List[Dict[str, Any]]:
    """Championnats : dates (et pays d'accueil si on le lit) depuis l'infobox ou, à défaut, le début de l'article."""
    wt = re.sub(r"<!--.*?-->", "", wikitexte, flags=re.S)
    boite = wt[:6000]
    dates = None
    for m in re.finditer(r"\|\s*(?:dates?|start_?date|date_?held)\s*=\s*([^\n]*(?:\n(?!\s*\|)[^\n]*)?)", boite, re.I):
        dates = parse_dates(m.group(1), annee)
        if dates:
            break
    if dates is None:
        dates = parse_dates(_plain(wt[:3000]), annee)
    if dates is None:
        return []
    pays = pays_force
    if pays is None:
        for m in re.finditer(r"\|\s*(?:location|host\w*|venue|city|country)\s*=\s*([^\n]*)", boite, re.I):
            pays = pays_dans(m.group(1)) or _pays_texte(m.group(1))
            if pays:
                break
    if pays is None:
        pays = pays_dans(boite)
    return [{"name": nom, "country": pays, "flag": netutil.flag_code(pays), "uci_class": classe,
             "category": "Champ.", "start_date": dates[0], "end_date": dates[1], "source": "wikipedia"}]


def parse_pages(annee: int, pages: Dict[str, str]) -> Dict[str, List[Dict[str, Any]]]:
    """titre -> courses, pour les pages obtenues (ordre : World Tour, ProSeries, Europe Tour, championnats)."""
    out: Dict[str, List[Dict[str, Any]]] = {}
    for modele in CALENDAR_PAGES:
        t = modele.format(y=annee)
        if t in pages:
            out[t] = parse_calendar_page(t, pages[t], annee)
    for modele, (classe, nom, pays) in CHAMP_PAGES.items():
        t = modele.format(y=annee)
        if t in pages:
            out[t] = parse_championship_page(pages[t], annee, classe, nom, pays)
    return out


def parse_pages_fr(annee: int, pages: Dict[str, str]) -> Dict[str, List[Dict[str, Any]]]:
    """titre français -> courses, pour les pages de calendrier françaises obtenues."""
    out: Dict[str, List[Dict[str, Any]]] = {}
    for modele in CALENDAR_PAGES_FR:
        t = modele.format(y=annee)
        if t in pages:
            out[t] = parse_calendar_page(t, pages[t], annee, "fr")
    return out


def _en_panne(year: int, api: str) -> bool:
    titres = [p.format(y=year) for p in CALENDAR_PAGES + list(CHAMP_PAGES)] if api == API else \
        [p.format(y=year) for p in CALENDAR_PAGES_FR]
    return (api, tuple(titres)) in PANNES


def list_calendar(year: int, pannes: Optional[set] = None) -> List[Dict[str, Any]]:
    """Calendrier hommes élite de l'année : union des pages anglaises (`source` = « wikipedia ») et françaises
    (« wikipedia-fr »), dédoublonnée, toutes catégories confondues ; liste vide si Wikipédia est injoignable ou
    n'a encore aucune des pages. Une langue en échec n'empêche pas l'autre."""
    tout: List[Dict[str, Any]] = []
    muettes: set = set()                            # langue qui n'a donné aucune course (pages absentes, vides ou illisibles)
    try:
        for courses in parse_pages(year, fetch_pages(year)).values():
            tout.extend(courses)
    except Exception as e:  # le calendrier n'est jamais bloquant
        PANNES.add((API, tuple(p.format(y=year) for p in CALENDAR_PAGES + list(CHAMP_PAGES))))
        print(f"[WARN] Wikipédia (en) : calendrier {year} illisible : {e}")
    try:
        for courses in parse_pages_fr(year, fetch_pages_fr(year)).values():
            tout.extend(courses)
    except Exception as e:
        PANNES.add((API_FR, tuple(p.format(y=year) for p in CALENDAR_PAGES_FR)))
        print(f"[WARN] Wikipédia (fr) : calendrier {year} illisible : {e}")
    muettes.update({"wikipedia", "wikipedia-fr"} - {c.get("source") for c in tout})
    if pannes is not None:
        pannes.update((source, year) for source in muettes)
        pannes.update((source, year) for source, api in (("wikipedia", API), ("wikipedia-fr", API_FR)) if _en_panne(year, api))
    return _dedoublonner(tout)


# ---------------------------------------------------------------------------------------------- dédoublonnage / sélection
_RANG = {"WT": 0, "Pro": 1, ".1": 2, ".2": 3, "Champ.": 4}


_CHAMPS_FUSION = ("country", "flag", "uci_class", "category")


def _jours_proches(a: Optional[str], b: Optional[str]) -> bool:
    try:
        return abs((datetime.date.fromisoformat(a or "") - datetime.date.fromisoformat(b or "")).days) <= 1
    except ValueError:
        return False


def _meme_cle(a: Dict[str, Any], b: Dict[str, Any]) -> bool:
    """Débuts et fins à ± 1 jour, même pays, même classe (champs tous renseignés) : noms différents d'une langue à
    l'autre (« Tour of Flanders » / « Tour des Flandres »)."""
    if not all(x.get(k) for x in (a, b) for k in ("country", "uci_class", "start_date", "end_date")):
        return False
    return (a["country"] == b["country"] and a["uci_class"] == b["uci_class"]
            and _jours_proches(a["start_date"], b["start_date"]) and _jours_proches(a["end_date"], b["end_date"]))


def _meme_alias(a: Dict[str, Any], b: Dict[str, Any]) -> bool:
    """Deux noms d'une même course d'après alias_courses.json (liste explicite), même jour de départ, même pays, même
    classe. Seule la LNC peut laisser pays et classe vides. La date de fin peut différer d'une page à l'autre."""
    import collector
    if not a.get("start_date") or a.get("start_date") != b.get("start_date"):
        return False
    for champ in ("country", "uci_class"):
        x, y = a.get(champ), b.get(champ)
        if x != y and not ((x is None and a.get("source") == "lnc") or (y is None and b.get("source") == "lnc")):
            return False
    pays = a.get("country") or b.get("country")
    alias = collector.charger_alias(os.path.join(os.path.dirname(os.path.abspath(__file__)), "alias_courses.json"))
    ka, kb = (collector.cle_edition(x.get("name") or "", pays) for x in (a, b))
    return alias.get(ka, ka) == alias.get(kb, kb)


def _finit_grand_tour(c: Dict[str, Any]) -> bool:
    """Trois semaines, arrivée un dimanche."""
    try:
        debut, fin = (datetime.date.fromisoformat(c[k]) for k in ("start_date", "end_date"))
    except (KeyError, TypeError, ValueError):
        return False
    return (fin - debut).days >= 20 and fin.weekday() == 6


def _dedoublonner(courses: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Même course : début à ± 1 jour et nom normalisé identique ou très proche ; ou, entre deux sources différentes
    (EN / FR), mêmes dates, pays et classe s'il n'y a qu'une seule candidate de chaque côté. On garde la mieux
    renseignée (classe la plus haute, puis le plus de champs renseignés, puis la source anglaise) et on lui
    complète seulement les champs vides par ceux de l'autre ; rien n'est inventé."""
    def remplis(c: Dict[str, Any]) -> int:
        return sum(1 for k in ("name", "country", "flag", "uci_class", "category", "start_date", "end_date") if c.get(k))

    def cle(c: Dict[str, Any]) -> Tuple[int, int, int]:
        return _RANG.get(c.get("category") or "", 9), -remplis(c), 1 if c.get("source") == "wikipedia-fr" else 0

    def meme_cle_unique(g: Dict[str, Any], c: Dict[str, Any]) -> bool:
        """Source différente, clé relâchée commune, et une seule candidate de chaque côté (sinon on ne fusionne pas)."""
        if g.get("source") == c.get("source") or not _meme_cle(g, c):
            return False
        return (sum(1 for x in courses if x.get("source") == c.get("source") and _meme_cle(g, x)) == 1
                and sum(1 for x in courses if x.get("source") == g.get("source") and _meme_cle(x, c)) == 1)

    gardees: List[Dict[str, Any]] = []
    for c in sorted(courses, key=cle):
        for g in gardees:
            if (_jours_proches(g["start_date"], c["start_date"]) and (
                    netutil.normalize(g["name"]) == netutil.normalize(c["name"])
                    or selection._noms_proches(g["name"], c["name"]))) or meme_cle_unique(g, c) or _meme_alias(g, c):
                # fins divergentes d'une course de plus de deux semaines : celle qui tombe un dimanche, comme tout grand tour
                if g.get("end_date") != c.get("end_date") and _finit_grand_tour(c) and not _finit_grand_tour(g):
                    g["end_date"] = c["end_date"]
                for champ in _CHAMPS_FUSION:
                    if g.get(champ) is None and c.get(champ) is not None:
                        g[champ] = c[champ]
                break
        else:
            gardees.append(dict(c))
    return sorted(gardees, key=lambda c: (c["start_date"], c["name"]))


def garder_precedentes(sortie: List[Dict[str, Any]], precedent: List[Dict[str, Any]], pannes: set, iso: str) -> None:
    """Source en panne (ou muette : aucune course lue sur une année pour laquelle elle avait publié) : ses courses encore à venir sont reprises du passage
    précédent, sans doublon avec les autres sources. `pannes` = {(source, année)} ; « lnc » couvre aussi la catégorie FDJ."""
    lnc_neuf = {c["start_date"][:4] for c in sortie if c.get("category") == "FDJ"}
    repris = 0
    for p in precedent:
        debut, an = p.get("start_date") or "", (p.get("start_date") or "")[:4]
        if debut <= iso:
            continue
        lnc_muette = p.get("category") == "FDJ" and (("lnc", int(an)) in pannes or an not in lnc_neuf)
        wiki = p.get("source") != "lnc" and (p.get("source"), int(an)) in pannes
        if not (lnc_muette or wiki):
            continue
        manche = {"name": p["name"], "date": debut}
        jumelle = next((c for c in sortie if selection.match_fdj(c, [manche])), None) or next(
            (c for c in sortie if len(_dedoublonner([dict(c), dict(p)])) == 1), None)      # autre nom de la même course (alias_courses.json)
        if jumelle:
            if lnc_muette and jumelle.get("category") not in ("WT", "Pro"):
                jumelle["category"] = "FDJ"
        else:
            sortie.append(dict(p))
            repris += 1
    if repris:
        print(f"[CALENDRIER] {repris} course(s) à venir reprise(s) du passage précédent (source injoignable ou illisible)")


def list_upcoming(today: datetime.date, precedent: Optional[List[Dict[str, Any]]] = None) -> List[Dict[str, Any]]:
    """Courses suivies (SPEC §3) dont le début est après `today` : WT / Pro, .1 / .2 en France, championnats
    (CN en France, CC, CM) et manches FDJ United Series (catégorie « FDJ », sauf WT / Pro qui gardent leur rang
    comme dans `selection.classer`). Saisons today.year et, à partir d'octobre, today.year + 1. Triées par date."""
    import lnc
    annees = [today.year] + ([today.year + 1] if today.month >= 10 else [])
    iso = today.isoformat()
    fdj: List[Dict[str, Any]] = []
    calendrier: List[Dict[str, Any]] = []
    pannes: set = set()
    for a in annees:
        calendrier.extend(list_calendar(a, pannes))
        try:
            manches = lnc.get_fdj_calendar(a)
        except Exception as e:
            print(f"[WARN] LNC : calendrier {a} illisible : {e}")
            manches = None
        if manches is None:
            pannes.add(("lnc", a))
        fdj.extend(manches or [])
    fdj = [r for r in fdj if r.get("date") and r["date"] > iso]
    sortie: List[Dict[str, Any]] = []
    for c in calendrier:
        if c["start_date"] <= iso:
            continue
        r = selection.classer(c, fdj)
        if r:
            sortie.append(dict(c, category=r[0]))
    for m in fdj:                                   # manches FDJ absentes de Wikipédia
        proche = {"name": m["name"], "start_date": m["date"], "end_date": m["date"]}
        if not any(s["category"] == "FDJ" and selection.match_fdj(s, [m]) for s in sortie) \
                and not any(selection.match_fdj(dict(proche), [m]) and s["start_date"] <= m["date"] <= s["end_date"]
                            and selection._noms_proches(s["name"], m["name"]) for s in sortie):
            sortie.append({"name": m["name"], "country": None, "flag": None, "uci_class": None, "category": "FDJ",
                           "start_date": m["date"], "end_date": m["date"], "source": "lnc"})
    garder_precedentes(sortie, precedent or [], pannes, iso)
    return sorted(_dedoublonner(sortie), key=lambda c: (c["start_date"], c["name"]))


# ---------------------------------------------------------------------------------------------- tests locaux
def _tests_pannes() -> None:
    def c(nom, debut, source="wikipedia", cat=".1"):
        return {"name": nom, "country": "FRA", "flag": "fr", "uci_class": "1.1", "category": cat, "start_date": debut, "end_date": debut,
                "source": source}
    iso = "2026-12-23"
    avant = [c("Grand Prix La Marseillaise", "2027-01-31", cat="FDJ"), c("Tro-Bro Léon", "2027-05-02", "lnc", "FDJ"),
             c("Course passée", "2026-12-01", "lnc", "FDJ"), c("Tour de Test", "2027-03-01", "wikipedia-fr"), c("Autre", "2027-04-01")]
    # LNC en panne : la manche propre à la LNC revient, la course Wikipédia retrouve sa catégorie FDJ, sans doublon
    s = [c("Grand Prix La Marseillaise", "2027-01-31"), c("Autre", "2027-04-01"), c("Tour de Test", "2027-03-01", "wikipedia-fr")]
    garder_precedentes(s, avant, {("lnc", 2027)}, iso)
    assert [(x["name"], x["category"]) for x in s] == [("Grand Prix La Marseillaise", "FDJ"), ("Autre", ".1"), ("Tour de Test", ".1"),
                                                       ("Tro-Bro Léon", "FDJ")], s
    # même course sous un autre nom (alias_courses.json) : catégorie retrouvée, aucun doublon
    denain = dict(c("Grand Prix de Denain - Porte du Hainaut", "2027-03-18", "lnc", "FDJ"), country=None, uci_class=None)
    s = [c("GP de Denain", "2027-03-18")]
    garder_precedentes(s, [denain], {("lnc", 2027)}, iso)
    assert [(x["name"], x["category"]) for x in s] == [("GP de Denain", "FDJ")], s
    # Wikipédia FR en panne : sa course est gardée ; EN répond : une course qu'elle a retirée disparaît bien
    s = [c("Nouvelle", "2027-02-01"), c("Manche", "2027-02-02", "lnc", "FDJ")]
    garder_precedentes(s, avant[3:], {("wikipedia-fr", 2027)}, iso)
    assert [x["name"] for x in s] == ["Nouvelle", "Manche", "Tour de Test"], s
    # aucune source muette : ce qui a disparu reste disparu ; toutes muettes (list_calendar les note) : tout ce qui est à venir revient
    s = []
    garder_precedentes(s, avant[3:], set(), iso)
    assert s == [], s
    garder_precedentes(s, avant, {("wikipedia", 2027), ("wikipedia-fr", 2027)}, iso)
    assert len(s) == 4 and all(x["start_date"] > iso for x in s), s
    reel = globals()["_wikitexts"]
    globals()["_wikitexts"] = lambda titres, api=API: {}
    try:
        lues: set = set()
        _cache.pop(2099, None), _cache_fr.pop(2099, None)
        assert list_calendar(2099, lues) == [] and lues == {("wikipedia", 2099), ("wikipedia-fr", 2099)}, lues
    finally:
        globals()["_wikitexts"] = reel
        _cache.pop(2099, None), _cache_fr.pop(2099, None)


def _tests_alias() -> None:
    def c(nom, debut, fin=None, pays="FRA", classe="1.2", source="wikipedia"):
        return {"name": nom, "country": pays, "uci_class": classe, "category": ".2", "start_date": debut,
                "end_date": fin or debut, "source": source}
    n = lambda *x: len(_dedoublonner(list(x)))
    assert n(c("Grand Prix de Lillers-Souvenir Bruno Comini", "2027-03-07", source="wikipedia-fr"),
             c("Grand Prix de la Ville de Lillers", "2027-03-07")) == 1
    assert n(c("GP du Morbihan", "2027-05-08"), c("Grand Prix du Morbihan", "2027-05-08", source="wikipedia-fr")) == 1
    assert n(c("Vuelta a España", "2027-09-04", "2027-09-24", "ESP", "2.UWT"),
             c("Tour d'Espagne", "2027-09-04", "2027-09-26", "ESP", "2.UWT", "wikipedia-fr")) == 1
    vuelta = [c("Vuelta a España", "2027-09-04", "2027-09-24", "ESP", "2.UWT"), c("Tour d'Espagne", "2027-09-04", "2027-09-26", "ESP", "2.UWT", "wikipedia-fr")]
    assert [x["end_date"] for x in _dedoublonner(vuelta)] == ["2027-09-26"]      # le 24 est un vendredi
    assert n(c("Tre Valli Varesine", "2027-10-05", pays="ITA"), c("Trois vallées varésines", "2027-10-05", pays="ITA", source="wikipedia-fr")) == 1
    assert n(c("GP de Denain", "2027-03-18"), c("Grand Prix de Denain - Porte du Hainaut", "2027-03-18", pays=None, classe=None, source="lnc")) == 1
    # deux dates différentes : deux courses
    assert n(c("Tour de Bretagne", "2027-03-25", "2027-04-01"), c("Tour de Bretagne", "2027-04-25", "2027-05-01", source="wikipedia-fr")) == 2
    assert n(c("GP du Morbihan", "2027-05-08"), c("Grand Prix du Morbihan", "2027-05-09", classe="1.1", source="wikipedia-fr")) == 2


def _tests() -> None:
    _tests_pannes()
    _tests_alias()
    assert parse_dates("19–24 January", 2027) == ("2027-01-19", "2027-01-24")
    assert parse_dates("2 July – 25 July", 2027) == ("2027-07-02", "2027-07-25")
    assert parse_dates("31 Jan – 2 Feb", 2027) == ("2027-01-31", "2027-02-02")
    assert parse_dates("March 5–10, 2027", 2027) == ("2027-03-05", "2027-03-10")
    assert parse_dates("30 March", 2027) == ("2027-03-30", "2027-03-30")
    assert parse_dates("25-1er mai", 2027, True) == ("2027-04-25", "2027-05-01")
    assert parse_dates("28 décembre au 3 janvier", 2027, True) == ("2027-12-28", "2028-01-03")
    assert parse_dates("25 avril au 1er avril", 2027, True) is None          # intervalle incohérent : pas de date
    assert parse_dates("Paris–Roubaix", 2027) is None
    assert country_code("France") == "FRA" and country_code("FRA") == "FRA" and country_code("fr") == "FRA"
    assert _norm_classe("2.uwt") == "2.UWT" and _norm_classe("[[UCI World Tour|1.UWT]]") == "1.UWT"
    assert _norm_classe("1.1") == "1.1" and _norm_classe("2.2U") == "2.2U" and _norm_classe("Paris") is None
    assert classe_hommes_elite("2.Pro") and classe_hommes_elite("1.2") and not classe_hommes_elite("2.2U") \
        and not classe_hommes_elite("1.Ncup") and not classe_hommes_elite("1.WWT")
    wt = """{| class="wikitable sortable"
|-
! Date !! Race !! Country !! Class
|-
| 19–24 January || {{flagicon|AUS}} [[2027 Tour Down Under|Tour Down Under]] || [[Australia]] || 2.UWT
|-
| 2–25 July
| {{flagicon|FRA}} [[Tour de France]]
| France
| 2.UWT
|-
! scope=row | 14 February
| rowspan=1 | {{flagicon|FRA}} [[Grand Prix de la Marseillaise]]
| 1.1
|-
| 3 March || {{flagicon|BEL}} [[Women's Race]] || 1.WWT
|}
== 2.2U ==
{| class="wikitable"
|-
! Date !! Race !! Class
|-
| 1 May || {{flagicon|FRA}} [[Course U23]] || 2.2U
|}
"""
    cs = parse_calendar_page("2027 UCI Europe Tour", wt, 2027)
    noms = {c["name"]: c for c in cs}
    assert set(noms) == {"Tour Down Under", "Tour de France", "Grand Prix de la Marseillaise"}, noms.keys()
    assert noms["Tour Down Under"]["country"] == "AUS" and noms["Tour Down Under"]["category"] == "WT"
    assert noms["Tour de France"]["start_date"] == "2027-07-02" and noms["Tour de France"]["end_date"] == "2027-07-25"
    assert noms["Grand Prix de la Marseillaise"]["uci_class"] == "1.1" and noms["Grand Prix de la Marseillaise"]["flag"] == "fr"
    wt2 = "{|\n|-\n! Race !! Date\n|-\n| {{flagicon|ITA}} [[Strade Bianche]] || 6 March\n|-\n| [[Tour of X]] || 3–8 March\n|}"
    cs = parse_calendar_page("2027 UCI World Tour", wt2, 2027)
    assert [(c["name"], c["uci_class"]) for c in cs] == [("Strade Bianche", "1.UWT"), ("Tour of X", "2.UWT")], cs
    ch = parse_championship_page("{{Infobox\n| date = 19–26 September 2027\n| location = {{flagicon|FRA}} [[Haute-Savoie]]\n}}",
                                 2027, "CM", "Championnats du monde sur route", None)
    assert ch[0]["start_date"] == "2027-09-19" and ch[0]["country"] == "FRA", ch
    d = _dedoublonner([{"name": "Tour de Foo", "start_date": "2027-03-01", "end_date": "2027-03-01", "category": ".1", "country": None},
                       {"name": "Tour de Foo", "start_date": "2027-03-01", "end_date": "2027-03-01", "category": "Pro", "country": "FRA"}])
    assert len(d) == 1 and d[0]["category"] == "Pro"
    # --- pages françaises
    assert parse_dates("19 au 24 janvier", 2027, True) == ("2027-01-19", "2027-01-24")
    assert parse_dates("1er mars", 2027, True) == ("2027-03-01", "2027-03-01")
    assert parse_dates("{{1er}} mars", 2027, True) == ("2027-03-01", "2027-03-01")
    assert parse_dates("31 janvier au 2 février", 2027, True) == ("2027-01-31", "2027-02-02")
    assert parse_dates("du 3 au 8 août 2027", 2027, True) == ("2027-08-03", "2027-08-08")
    assert parse_dates("22 et 23 mars", 2027, True) == ("2027-03-22", "2027-03-23")
    assert parse_dates("{{Date|5|décembre|2027}}", 2027, True) == ("2027-12-05", "2027-12-05")
    assert parse_dates("{{nobr|19 au 24 juin}}", 2027, True) == ("2027-06-19", "2027-06-24")
    assert country_code("Pays-Bas") == "NED" and country_code("la Belgique") == "BEL" and country_code("Suisse") == "SUI"
    assert pays_dans("{{Drapeau|France}} x") == "FRA" and pays_dans("{{Drapeau|FRA}}") == "FRA"
    assert pays_dans("{{France}} [[Tour]]") == "FRA" and pays_dans("{{Belgique}}") == "BEL" and pays_dans("{{ITA}}") == "ITA"
    assert pays_dans("[[Fichier:Drapeau de la Belgique.svg|20px]]") == "BEL"
    fr = """== Calendrier ==
{| class="wikitable sortable"
|-
! Dates !! Course !! Pays !! Catégorie
|-
| 19 au 24 janvier || {{Drapeau|AUS}} [[Tour Down Under 2027|Tour Down Under]] || [[Australie]] || 2.UWT
|-
| {{1er}} mars || {{nobr|{{Drapeau|BEL}} [[Omloop Het Nieuwsblad]]}} || {{Belgique}} || 1.Pro
|-
| 14 février || {{France}} [[Grand Prix de la Marseillaise]] || France || 1.1
|-
| 20 mars || {{Drapeau|ITA}} [[Milan-San Remo]] || Italie || 1.UWT
|-
| 3 avril || {{Drapeau|FRA}} [[Course annulée]] || France || 1.1
|-
| 5 avril || {{Drapeau|NED}} [[Tour des Flandres]] || Pays-Bas || 1.Pro
|}
== Femmes ==
{| class="wikitable"
|-
! Date !! Course !! Pays !! Catégorie
|-
| 7 mars || [[Strade Bianche Donne]] || Italie || 1.WWT
|}
"""
    cs = parse_calendar_page("UCI ProSeries 2027", fr, 2027, "fr")
    d = {c["name"]: c for c in cs}
    assert set(d) == {"Tour Down Under", "Omloop Het Nieuwsblad", "Grand Prix de la Marseillaise", "Milan-San Remo",
                      "Tour des Flandres"}, d.keys()
    assert d["Tour Down Under"]["source"] == "wikipedia-fr" and d["Tour Down Under"]["country"] == "AUS"
    assert d["Omloop Het Nieuwsblad"]["start_date"] == "2027-03-01" and d["Omloop Het Nieuwsblad"]["country"] == "BEL"
    assert d["Grand Prix de la Marseillaise"]["country"] == "FRA" and d["Grand Prix de la Marseillaise"]["uci_class"] == "1.1"
    liste = "== Janvier ==\n* 19 au 24 janvier : {{Drapeau|AUS}} [[Tour Down Under]] (2.UWT)\n* texte sans date\n"
    cs = parse_calendar_page("UCI World Tour 2027", liste, 2027, "fr")
    assert [(c["name"], c["uci_class"], c["country"]) for c in cs] == [("Tour Down Under", "2.UWT", "AUS")], cs
    # fusion EN + FR : même course (nom proche, début à ± 1 jour), noms différents mais même clé unique, ligne la plus complète
    en = [{"name": "Tour Down Under", "start_date": "2027-01-19", "end_date": "2027-01-24", "country": "AUS", "flag": "au",
           "uci_class": "2.UWT", "category": "WT", "source": "wikipedia"},
          {"name": "Tour of Flanders", "start_date": "2027-04-04", "end_date": "2027-04-04", "country": "BEL", "flag": "be",
           "uci_class": "1.UWT", "category": "WT", "source": "wikipedia"}]
    frl = [{"name": "Tour Down Under", "start_date": "2027-01-20", "end_date": "2027-01-24", "country": None, "flag": None,
            "uci_class": "2.UWT", "category": "WT", "source": "wikipedia-fr"},
           {"name": "Tour des Flandres", "start_date": "2027-04-04", "end_date": "2027-04-04", "country": "BEL", "flag": "be",
            "uci_class": "1.UWT", "category": "WT", "source": "wikipedia-fr"},
           {"name": "Nouvelle Course", "start_date": "2027-05-01", "end_date": "2027-05-01", "country": None, "flag": None,
            "uci_class": "1.1", "category": ".1", "source": "wikipedia-fr"}]
    u = _dedoublonner(en + frl)
    assert [(c["name"], c["source"]) for c in u] == [("Tour Down Under", "wikipedia"), ("Tour of Flanders", "wikipedia"),
                                                     ("Nouvelle Course", "wikipedia-fr")], u
    assert u[0]["country"] == "AUS"
    eu = "== Janvier ==\n{|\n|-\n! Date !! Course !! Pays !! Classe\n|-\n| 14-17 || [[Vuelta Ciclista a Canarias]] || {{ESP}} || 2.1\n|-\n| 23 || [[Grand Prix Castellón]] || {{ESP}} || 1.1\n|}"
    cs = parse_calendar_page("UCI Europe Tour 2027", eu, 2027, "fr")
    assert [(c["name"], c["start_date"], c["end_date"]) for c in cs] == [
        ("Vuelta Ciclista a Canarias", "2027-01-14", "2027-01-17"), ("Grand Prix Castellón", "2027-01-23", "2027-01-23")], cs
    assert pays_dans("{{MAL}}") == "MAS"
    print("[OK] wikipedia_cal.py : tests locaux réussis")


if __name__ == "__main__":
    _tests()
