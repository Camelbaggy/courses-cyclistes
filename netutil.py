#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Accès HTTP commun à toutes les sources : politesse (pause minimale par hôte, User-Agent honnête),
reprises, détection des pages anti-robot (abandon sans contournement), sauvegarde brute optionnelle."""

import functools
import gzip
import json
import os
import re
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import zlib
from typing import Any, Dict, Optional

USER_AGENT = "courses-cyclistes/1.0 (+https://github.com/Camelbaggy/courses-cyclistes)"
DEFAULT_DELAY = 1.2
HOST_DELAYS = {"www.directvelo.com": 10.5}  # Crawl-delay: 10 déclaré dans robots.txt

_last_call: Dict[str, float] = {}
_blocked_hosts: set = set()
# Statut de la dernière requête de `fetch_text` : 200 (corps lu), code HTTP d'erreur, ou None (erreur réseau, délai,
# hôte abandonné). Permet aux collecteurs de distinguer « page absente » (404 / 410) d'une panne passagère.
dernier_statut: Optional[int] = None
_RAW_DIR: Optional[str] = None

# Coupure d'un hôte en panne (lncpro.fr, 23/12/2026 : passages de 10 min au lieu de 2) : après ECHECS_COUPURE adresses de suite en échec
# réseau / 5xx, plus aucune requête vers lui pendant le passage. Jamais pour la source principale (DataRide) ni pour les collecteurs longs,
# qui gèrent leurs propres reprises.
ECHECS_COUPURE = 2
SANS_COUPURE = ("dataride.uci.org", "the-sports.org", "memoireducyclisme.fr", "memoire-du-cyclisme.org", "cqranking.com", "museociclismo.it",
                "clicssurlecyclisme.net", "cyclingranking.com", "cyclingnews.com", "web.archive.org", "wikidata.org", "commons.wikimedia.org")
_echecs_suite: Dict[str, set] = {}


def _noter_panne(host: str, url: str) -> None:
    if any(host == h or host.endswith("." + h) for h in SANS_COUPURE):
        return
    echecs = _echecs_suite.setdefault(host, set())
    echecs.add(url)
    if len(echecs) >= ECHECS_COUPURE:
        print(f"[WARN] {host} en panne ({len(echecs)} adresses de suite en échec) : plus interrogé pendant ce passage")
        _blocked_hosts.add(host)


def set_raw_dir(path: Optional[str]) -> None:
    """Si défini, chaque réponse est aussi sauvegardée dans ce dossier (debug)."""
    global _RAW_DIR
    if path:
        os.makedirs(path, exist_ok=True)
    _RAW_DIR = path


def _wait_for_host(host: str) -> None:
    delay = HOST_DELAYS.get(host, DEFAULT_DELAY)
    elapsed = time.monotonic() - _last_call.get(host, 0.0)
    if elapsed < delay:
        time.sleep(delay - elapsed)
    _last_call[host] = time.monotonic()


def _save_raw(raw_name: str, text: str) -> None:
    if _RAW_DIR and raw_name:
        safe = re.sub(r"[^A-Za-z0-9._-]+", "_", raw_name)[:150]
        with open(os.path.join(_RAW_DIR, safe), "w", encoding="utf-8") as f:
            f.write(text)


def page_absente() -> bool:
    """Vrai si la dernière requête de `fetch_text` a reçu 400, 404 ou 410 (la page n'existe pas, ou son adresse est refusée pour de
    bon : 400 « requête invalide » ne change pas d'un jour à l'autre, vu sur Mémoire du Cyclisme le 26/11/2026) : seul vrai échec d'une fiche."""
    return dernier_statut in (400, 404, 410)


def hote_bloque(url: str) -> bool:
    """Vrai si l'hôte de `url` a été abandonné pour ce passage (403, 429 sans attente, défi anti-robot)."""
    return urllib.parse.urlparse(url).netloc in _blocked_hosts


def _looks_like_challenge(status: int, text: str) -> bool:
    """Défi anti-robot. Un 503 n'en est un QUE s'il porte un marqueur explicite (« Just a moment », challenge-platform) :
    une page d'erreur Cloudflare ordinaire (serveur d'origine surchargé, contient « cf- ») est une indisponibilité
    passagère, retentée, et ne fait pas abandonner l'hôte (constaté le 18/11/2026 sur the-sports.org)."""
    if status not in (403, 429, 503):
        return False
    if "Just a moment" in text or "challenge-platform" in text:
        return True
    return status != 503 and "cf-" in text


MAX_ATTENTE_429 = 120      # secondes : plafond d'une attente `Retry-After`
MAX_REPRISES_429 = 10      # 429 consécutifs sur une même requête avant de l'abandonner (sans bloquer l'hôte)


def _retry_after(valeur: Optional[str]) -> float:
    """Délai demandé par l'en-tête `Retry-After` (secondes entières), borné ; 15 s à défaut."""
    try:
        return min(max(float(str(valeur).strip()), 1.0), MAX_ATTENTE_429)
    except (TypeError, ValueError):
        return 15.0


def fetch_text(url: str, data: Optional[bytes] = None, headers: Optional[Dict[str, str]] = None,
               retries: int = 3, raw_name: str = "", attendre_429: bool = False,
               encoding: Optional[str] = None, timeout: float = 30.0) -> Optional[str]:
    """GET (ou POST si `data`) poli ; renvoie le corps décodé ou None. Un hôte qui renvoie un challenge
    anti-robot, un 403 ou un 429 est abandonné pour toute la durée du passage.
    `attendre_429=True` (limite par IP partagée, ex. Wikimedia) : un 429 attend le `Retry-After` (borné à
    MAX_ATTENTE_429 s) puis reprend la même requête, sans abandonner l'hôte ; après MAX_REPRISES_429 réponses 429 de
    suite la requête échoue (None) sans bloquer l'hôte. `encoding` : jeu de caractères imposé pour décoder le corps
    (site qui ne l'annonce pas dans Content-Type, ex. cqranking.com en ISO-8859-1 / cp1252) ; sinon celui de
    l'en-tête, à défaut UTF-8. `timeout` : délai de lecture (serveur lent). Le comportement par défaut est inchangé."""
    global dernier_statut
    dernier_statut = None
    host = urllib.parse.urlparse(url).netloc
    if host in _blocked_hosts:
        return None
    n429 = 0
    hdrs = {"User-Agent": USER_AGENT, "Accept": "*/*", "Accept-Encoding": "gzip"}
    hdrs.update(headers or {})
    attempt = 0
    while attempt < retries:
        _wait_for_host(host)
        try:
            req = urllib.request.Request(url, data=data, headers=hdrs, method="POST" if data else "GET")
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                body = resp.read()
                if body[:2] == b"\x1f\x8b":
                    body = gzip.decompress(body)
                text = body.decode(encoding or resp.headers.get_content_charset() or "utf-8", "replace")
            _save_raw(raw_name, text)
            dernier_statut = 200
            _echecs_suite.pop(host, None)
            return text
        except urllib.error.HTTPError as e:
            dernier_statut = e.code
            try:
                raw = e.read(16384)
                if raw[:2] == b"\x1f\x8b":
                    try:
                        raw = zlib.decompressobj(16 + zlib.MAX_WBITS).decompress(raw)
                    except Exception:
                        pass
                txt = raw[:4000].decode("utf-8", "replace")
            except Exception:
                txt = ""
            if e.code == 429 and attendre_429 and not _looks_like_challenge(e.code, txt):
                n429 += 1
                if n429 > MAX_REPRISES_429:
                    print(f"[WARN] {host} : {n429} réponses 429 de suite, requête abandonnée (hôte conservé)")
                    return None
                pause = _retry_after(e.headers.get("Retry-After"))
                print(f"[WARN] {host} : HTTP 429, reprise dans {pause:.0f} s ({n429}/{MAX_REPRISES_429})")
                time.sleep(pause)
                continue                       # ne consomme pas un essai ordinaire
            if e.code in (403, 429) or _looks_like_challenge(e.code, txt):
                print(f"[WARN] {host} refuse l'accès (HTTP {e.code}) : source abandonnée pour ce passage")
                _blocked_hosts.add(host)
                return None
            print(f"[WARN] HTTP {e.code} sur {url}")
            if e.code in (400, 404, 410):
                _echecs_suite.pop(host, None)
                return None
        except Exception as e:
            dernier_statut = None
            print(f"[WARN] Erreur réseau sur {url} : {e}")
        time.sleep(2 ** attempt)
        attempt += 1
    if dernier_statut is None or dernier_statut >= 500:
        _noter_panne(host, url)
    return None


def fetch_json(url: str, retries: int = 3, raw_name: str = "", attendre_429: bool = False) -> Optional[Any]:
    text = fetch_text(url, headers={"Accept": "application/json"}, retries=retries, raw_name=raw_name,
                      attendre_429=attendre_429)
    return _parse_json(text, url)


def post_form_json(url: str, fields: Any, headers: Optional[Dict[str, str]] = None,
                   retries: int = 3, raw_name: str = "") -> Optional[Any]:
    """POST application/x-www-form-urlencoded (dict ou liste de paires), réponse JSON attendue."""
    body = urllib.parse.urlencode(fields).encode("utf-8")
    hdrs = {"Content-Type": "application/x-www-form-urlencoded; charset=UTF-8", "Accept": "application/json"}
    hdrs.update(headers or {})
    return _parse_json(fetch_text(url, data=body, headers=hdrs, retries=retries, raw_name=raw_name), url)


def _parse_json(text: Optional[str], url: str) -> Optional[Any]:
    if text is None:
        return None
    try:
        return json.loads(text)
    except ValueError:
        print(f"[WARN] Réponse non JSON sur {url} : {text[:120]!r}")
        return None


@functools.lru_cache(maxsize=16384)
def normalize(name: str) -> str:
    """Minuscules ASCII sans ponctuation, espaces simples (rapprochements de noms)."""
    txt = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode()
    txt = re.sub(r"[^a-z0-9]+", " ", txt.lower())
    return " ".join(txt.split())


_PREFIXE_EDITION = re.compile(r"^\d{1,3}\s*(?:\^|°|º|ème(?=\s)|e(?=\s)|th(?=\s)|st(?=\s)|nd(?=\s)|rd(?=\s)|\.(?=\s))\s*(?=(?!(?:Mai|Maio|Maggio|Mayo|May)\b)[A-ZÉ]|tour\s)")


def nom_affiche(nom: str, course: bool = False) -> str:
    """Nom tel qu'on l'affiche : scories des sources retirées (un ou deux astérisques, « Ã‰ », apostrophe échappée ; `course` : numéro
    d'édition en tête). Jamais pour une clé ou un identifiant. Jumeau de `nomAffiche` (index.html)."""
    t = (nom or "").replace("Ã‰", "É").replace("\\'", "'")
    t = re.sub(r"(?<!\*)[ \t]*\*{1,2}(?!\*)", "", t)
    if course:
        sans = _PREFIXE_EDITION.sub("", t)
        if sans != t:
            t = sans[:1].upper() + sans[1:]
    return t.strip()


def slugify(name: str) -> str:
    return normalize(name).replace(" ", "-")


def flag_code(code3: Optional[str]) -> Optional[str]:
    """Code pays 3 lettres (CIO/UCI) -> code flagcdn.com, ou None."""
    return FLAG_CODES.get((code3 or "").strip().upper())


# Code pays CIO/UCI (3 lettres) -> code drapeau flagcdn.com (ISO 3166-1 ; sous-divisions pour le Royaume-Uni).
# Les 55 fédérations UEFA + les nationalités les plus fréquentes hors d'Europe.
FLAG_CODES = {
    "ALB": "al", "AND": "ad", "ARM": "am", "AUT": "at", "AZE": "az", "BLR": "by", "BEL": "be", "BIH": "ba",
    "BUL": "bg", "CRO": "hr", "CYP": "cy", "CZE": "cz", "DEN": "dk", "ENG": "gb-eng", "EST": "ee", "FRO": "fo",
    "FIN": "fi", "FRA": "fr", "GEO": "ge", "GER": "de", "GIB": "gi", "GRE": "gr", "HUN": "hu", "ISL": "is",
    "IRL": "ie", "ISR": "il", "ITA": "it", "KAZ": "kz", "KOS": "xk", "LVA": "lv", "LIE": "li", "LTU": "lt",
    "LUX": "lu", "MLT": "mt", "MDA": "md", "MNE": "me", "NED": "nl", "MKD": "mk", "NIR": "gb-nir", "NOR": "no",
    "POL": "pl", "POR": "pt", "ROU": "ro", "RUS": "ru", "SMR": "sm", "SCO": "gb-sct", "SRB": "rs", "SVK": "sk",
    "SVN": "si", "SLO": "si", "GBR": "gb", "ESP": "es", "SWE": "se", "SUI": "ch", "TUR": "tr", "UKR": "ua", "WAL": "gb-wls", "MON": "mc",
    # Amériques
    "ARG": "ar", "BRA": "br", "URU": "uy", "PAR": "py", "CHI": "cl", "COL": "co", "ECU": "ec", "PER": "pe",
    "VEN": "ve", "BOL": "bo", "MEX": "mx", "USA": "us", "CAN": "ca", "JAM": "jm", "CRC": "cr", "HON": "hn",
    "PAN": "pa", "HAI": "ht", "SUR": "sr", "CUW": "cw", "GUA": "gt", "SLV": "sv", "TRI": "tt", "DOM": "do",
    "CUB": "cu", "GRN": "gd", "MTQ": "mq", "GLP": "gp", "GUF": "gf",
    # Afrique
    "MAR": "ma", "ALG": "dz", "TUN": "tn", "EGY": "eg", "LBY": "ly", "SEN": "sn", "CIV": "ci", "CMR": "cm",
    "NGA": "ng", "GHA": "gh", "MLI": "ml", "BFA": "bf", "GUI": "gn", "COD": "cd", "CGO": "cg", "GAB": "ga",
    "GAM": "gm", "CPV": "cv", "ZAM": "zm", "ZIM": "zw", "RSA": "za", "ANG": "ao", "MOZ": "mz", "KEN": "ke",
    "TOG": "tg", "BEN": "bj", "NIG": "ne", "GNB": "gw", "SLE": "sl", "LBR": "lr", "MTN": "mr", "MAD": "mg",
    "COM": "km", "CTA": "cf", "EQG": "gq", "BDI": "bi", "ERI": "er", "RWA": "rw", "TAN": "tz", "UGA": "ug", "ETH": "et",
    "SUD": "sd", "MWI": "mw", "NAM": "na", "BOT": "bw",
    # Asie / Océanie
    "JPN": "jp", "KOR": "kr", "CHN": "cn", "AUS": "au", "NZL": "nz", "IRN": "ir", "IRQ": "iq", "KSA": "sa",
    "QAT": "qa", "UAE": "ae", "UZB": "uz", "JOR": "jo", "SYR": "sy", "LBN": "lb", "PLE": "ps", "IND": "in",
    "IDN": "id", "THA": "th", "MAS": "my", "OMA": "om", "BRN": "bh", "SGP": "sg", "TPE": "tw", "HKG": "hk", "MGL": "mn", "LAO": "la", "CAM": "kh", "BAN": "bd", "SRI": "lk", "NEP": "np", "VIE": "vn", "PHI": "ph", "KGZ": "kg", "TJK": "tj", "TKM": "tm", "PAK": "pk",
    # Variantes de codes rencontrées
    "TGO": "tg", "NCL": "nc", "REU": "re", "MYT": "yt", "MRI": "mu", "CHA": "td", "DJI": "dj",
    "SSD": "ss", "SOM": "so", "LES": "ls", "SWZ": "sz", "SEY": "sc", "STP": "st", "GUY": "gy", "BRB": "bb",
    "LCA": "lc", "SKN": "kn", "ATG": "ag", "BLZ": "bz", "NCA": "ni", "ARU": "aw", "BER": "bm", "PUR": "pr",
}


def _test() -> None:
    """Sans réseau : `urlopen` et `sleep` simulés."""
    appels = []

    def faux(req, timeout=0):
        appels.append(req.full_url)
        if "404" in req.full_url:
            raise urllib.error.HTTPError(req.full_url, 404, "absent", {}, None)
        raise TimeoutError("délai dépassé")
    reel, dormir, delai = urllib.request.urlopen, time.sleep, dict(HOST_DELAYS)
    urllib.request.urlopen, time.sleep = faux, lambda s: None
    try:
        for hote, attendu in (("www.lncpro.fr", 2), ("dataride.uci.org", 4), ("www.the-sports.org", 4)):
            appels.clear()
            for i in range(4):
                assert fetch_text(f"https://{hote}/p{i}", retries=1) is None
            assert len(appels) == attendu, (hote, appels)
        appels.clear()                                   # un 404 entre deux pannes remet le compte à zéro
        for chemin in ("a", "404", "b", "404bis", "c"):
            fetch_text("https://source.test/" + chemin, retries=1)
        assert len(appels) == 5 and not hote_bloque("https://source.test/")
        appels.clear()
        for _ in range(3):
            fetch_text("https://une.test/meme", retries=1)  # la même adresse ne compte qu'une fois
        assert len(appels) == 3
    finally:
        urllib.request.urlopen, time.sleep = reel, dormir
        _blocked_hosts.clear()
        _echecs_suite.clear()
    print("[OK] netutil : tests passés")


if __name__ == "__main__" and "--test" in __import__("sys").argv:
    _test()
