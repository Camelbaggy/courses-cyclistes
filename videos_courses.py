#!/usr/bin/env python3
"""Résumés vidéo officiels des courses et des étapes (YouTube). Demande du propriétaire du 30/12/2026 ; règles, chaînes et pièges : `docs/regles/videos.md`.

Lit les dernières vidéos d'une liste FERMÉE de chaînes officielles et rattache chacune à une course (et à une étape) par un faisceau d'indices : nom de la course,
date, numéro d'étape ou vainqueur cité, description, durée. Le mot « résumé » n'est pas exigé. Un seul candidat possible, sinon rien.
Choix : jamais une vidéo connue comme bloquée en France ; français, anglais, autre ; résumé avant « derniers kilomètres » ; puis lisible dans la page.

`YOUTUBE_API_KEY` (facultative) : pays bloqués, durée, et toute la saison au premier passage ; sans elle, flux RSS (15 vidéos par chaîne) et oEmbed.

Sortie `data/videos-<saison>.json` : {"version", "courses": {race_id: {"<n° d'étape>" | "F": [vidéo, chaîne, langue, lisible dans la page 1/0, 1 si derniers km]}}}
(« F » = course d'un jour) + `data/videos-etat.json` (interne).

    python videos_courses.py [--data data] [--depuis AAAA-MM-JJ]        python videos_courses.py --test
"""
import argparse
import datetime as dt
import html
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

from netutil import normalize

VERSION = 1
REGLES = 5            # à augmenter quand la reconnaissance change : avec la clé, toute la saison est rejugée au passage suivant
JOURS = 10            # courses relues à chaque passage
JOURS_PUBLICATION = 2
MATIN = 12           # avant midi UTC, une vidéo raconte le plus souvent l'étape de la veille
JOURS_VERIF = 25      # données YouTube relues avant 30 jours (conditions de l'API)
API = "https://www.googleapis.com/youtube/v3/"
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"

# Chaînes officielles : id -> (nom affiché, langue, `souple` : le titre raconte la course sans annoncer un résumé), dans l'ordre de préférence à langue égale.
CHAINES = {
    "UCozt5iXNqmhU1I7tcjJ0UFQ": ("Eurosport", "fr", True),
    "UCRm-DLbhzojKd10edotYxMg": ("France TV Sport", "fr", True),
    "UCLrFHKfx_Fs8vBJBRBeGIKg": ("RTBF Sport", "fr", False),
    "UCSpycUnuU0IVF7gGIhGojhg": ("Tour de France", "fr", False),
    "UCfDfvvMARk4TKcC62ALi6eA": ("TNT Sports", "en", False),
    "UCe10BxbsFg9Kbmkg-ean_Dg": ("Giro d'Italia", "en", True),
    "UCljVdpux_uz7NydDWYEeSIA": ("FloBikes", "en", False),
}
ORDRE = {c: i for i, c in enumerate(CHAINES)}

# Autres écritures d'une course, par fragment de son nom normalisé (le nom entier est toujours reconnu)
ALIAS = {
    "giro d italia": ("giro", "tour d italie"), "vuelta ciclista a espana": ("vuelta", "tour d espagne", "vuelta a espana"), "tour de france": ("tdf",),
    "paris roubaix": ("paris roubaix",), "milano sanremo": ("milan san remo", "milan sanremo", "milano sanremo"), "ronde van vlaanderen": ("tour des flandres", "tour of flanders"),
    "liege bastogne liege": ("liege bastogne liege",), "il lombardia": ("tour de lombardie", "giro di lombardia", "lombardia"), "tour auvergne rhone alpes": ("tour auvergne rhone alpes", "criterium du dauphine", "tour auvergne"),
    "fleche wallonne": ("fleche wallonne",), "itzulia": ("tour du pays basque", "itzulia", "basque country"), "volta ciclista a catalunya": ("tour de catalogne", "volta a catalunya", "catalunya"),
    "tirreno": ("tirreno adriatico",), "santos tour down under": ("tour down under",), "cadel evans": ("cadel evans",), "e3 saxo": ("e3 saxo", "e3 harelbeke", "gp e3"),
    "wevelgem": ("gand wevelgem", "gent wevelgem", "in flanders fields"), "dwars door": ("a travers la flandre", "dwars door vlaanderen"), "tour of bruges": ("bruges la panne", "tour of bruges", "ronde van brugge"),
    "san sebastian": ("clasica san sebastian", "classique de saint sebastien", "san sebastian"), "cyclassics": ("cyclassics",), "bretagne classic": ("bretagne classic",), "renewi": ("renewi tour",),
    "tour de pologne": ("tour of poland",), "tour de suisse": ("tour of switzerland",), "tour de romandie": ("romandie",), "tour of guangxi": ("tour du guangxi", "guangxi"), "cycliste de quebec": ("gp de quebec", "gp quebec"),
    "cycliste de montreal": ("gp de montreal", "gp montreal"), "tour de luxembourg": ("tour of luxembourg", "tour du luxembourg"), "tour of denmark": ("tour du danemark", "tour of denmark"),
    "tour of slovenia": ("tour de slovenie",), "tour of britain": ("tour of britain", "tour de grande bretagne"), "tour of the alps": ("tour des alpes",), "gran piemonte": ("granpiemonte", "gran piemonte"),
    "milano torino": ("milan turin", "milano torino"), "brabantse pijl": ("fleche brabanconne", "brabantse pijl"), "tour de wallonie": ("tour de wallonie",), "comunitat valenciana": ("tour de valence", "volta valenciana", "comunitat valenciana"),
    "algarve": ("tour d algarve", "volta ao algarve"), "ruta ciclista del sol": ("ruta del sol", "tour d andalousie"), "alula": ("alula tour",), "nokere": ("nokere koerse",), "denain": ("gp de denain", "grand prix de denain"),
    "paris tours": ("paris tours",), "tro bro leon": ("tro bro leon",), "4 jours de dunkerque": ("quatre jours de dunkerque", "4 jours de dunkerque"), "arctic race": ("arctic race",), "vuelta a burgos": ("tour de burgos",),
    "belgium tour": ("tour de belgique", "belgium tour"), "deutschland tour": ("tour d allemagne", "deutschland tour"), "giro dell emilia": ("tour d emilie",), "omloop": ("omloop nieuwsblad",), "kuurne": ("kuurne bruxelles kuurne", "kuurne brussel kuurne", "kuurne brussels kuurne"),
}
ALIAS_CHAMP = {"du monde": ("mondiaux", "championnats du monde", "world championships", "championnat du monde", "worlds"), "d europe": ("euro", "championnats d europe", "european championships", "championnat d europe"), "de france": ("championnats de france", "championnat de france")}
CLM = re.compile(r"\b(contre la montre|chrono|clm|time trial|itt)\b")
LIGNE = re.compile(r"\b(course en ligne|road race)\b")

EXCLUS = re.compile(
    r"\b(femmes?|feminin\w*|femenin\w*|women s?|womens|donne|ladies|dames|tdff\w*|cyclo ?cross|superprestige|gravel|vtt|mtb|cross country|piste|track|espoirs|juniors?|u ?23|under 23|next gen|giro e|giroe\w*|relais|mixed|par equipes|"
    r"parcours|official route|the route|route (?:of )?(?:the )?stage|teaser|promo|preview|presentation|avant course|reco|recon|minute maillot|onboard|best of|last km|flamme rouge|emotions?|coulisses|decrypt\w*|analyses?|analysis|interviews?|reactions?|react|bistrot|palette|"
    r"podcast|debriefs?|debats?|conference|pronostic\w*|zapping|top \d+|plus belles?|plus beaux?|greatest|best moments of|le jour ou|retro|film du|grand recit|toutes les victoires|best|semaine|week|edition|21 etapes|live|en direct|replay|diffuse|"
    r"for dummies|pour les nuls|victoire a retardement|criterium de (singapour|saitama)|singapore|saitama|course by|explained|explique\w*|gruppetto|quel(?:le)?s? (?:est|sont)|qui est|discours)\b")
RESUME = re.compile(r"\b(resumes?|temps forts|moments forts|meilleurs moments|highlights?)\b")
RESUME_DESC = re.compile(r"\b(resume|temps forts|meilleurs moments|highlights|revivez|moments forts)\b")
DERNIERS_KM = re.compile(r"\b(derniers? (kilometres?|km)|final km\w*|final kilomet\w+)\b")
ETAPE = re.compile(r"\b(?:(?:etape|stage) (\d{1,2})|(\d{1,2}) ?(?:e|er|ere|eme|re)? (?:etape|stage)|(\d{1,2})(?:st|nd|rd|th) stage|(prologue)|((?<!avant )derniere etape|final stage)(?! \d)|(premiere etape))\b")
COMPTEUR = {"rss": 0, "oembed": 0, "api": 0}


# ------------------------------------------------------------------ YouTube
def _get(url):
    """(code HTTP, texte) ; 0 = panne réseau."""
    for essai in range(3):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "fr"}), timeout=20) as r:
                return r.status, r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            if e.code < 500 and not (e.code == 404 and "feeds/" in url):   # le flux RSS répond parfois 404 à tort
                return e.code, ""
        except Exception:
            pass
        time.sleep(1 + essai)
    return 0, ""


def _api(ressource, cle, **p):
    COMPTEUR["api"] += 1
    code, t = _get(API + ressource + "?" + urllib.parse.urlencode({**p, "key": cle}))
    if code != 200:
        print(f"[VIDEOS] API YouTube, {ressource} : réponse {code}")   # jamais l'adresse : elle contient la clé
        return None
    try:
        return json.loads(t)
    except ValueError:
        return None


def duree_s(iso):
    m = re.fullmatch(r"P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", iso or "")
    return sum(int(x or 0) * k for x, k in zip(m.groups(), (86400, 3600, 60, 1))) if m else None


def heure(iso):
    """Heure UTC d'une date de publication (YouTube la donne en UTC), None si absente."""
    m = re.match(r"\d{4}-\d\d-\d\dT(\d\d)", iso or "")
    return int(m.group(1)) if m else None


def lisible_fr(restriction):
    r = restriction or {}
    return "FR" in r["allowed"] if isinstance(r.get("allowed"), list) else "FR" not in (r.get("blocked") or [])


def fiches_api(ids, cle, jour):
    """{vidéo: fiche}, None = supprimée ou privée ; un lot en panne est absent."""
    ids, out = sorted(set(ids)), {}
    for i in range(0, len(ids), 50):
        d = _api("videos", cle, part="contentDetails,status", id=",".join(ids[i:i + 50]), maxResults=50)
        if d is None:
            continue
        out.update({v: None for v in ids[i:i + 50]})
        for x in d.get("items") or []:
            c, st = x.get("contentDetails") or {}, x.get("status") or {}
            if st.get("privacyStatus") != "private":
                out[x["id"]] = {"i": int(bool(st.get("embeddable"))), "fr": int(lisible_fr(c.get("regionRestriction"))), "d": duree_s(c.get("duration")), "v": jour}
    return out


def fiche_oembed(vid, jour):
    """Sans clé : 200 = lisible dans une page, 401 = lecture refusée ; None = panne ou vidéo disparue."""
    COMPTEUR["oembed"] += 1
    code, _ = _get("https://www.youtube.com/oembed?" + urllib.parse.urlencode({"format": "json", "url": "https://www.youtube.com/watch?v=" + vid}))
    return {"i": int(code == 200), "v": jour} if code in (200, 401, 403) else None


def videos_rss(chaine):
    COMPTEUR["rss"] += 1
    _, t = _get("https://www.youtube.com/feeds/videos.xml?channel_id=" + chaine)
    out = []
    for e in re.findall(r"<entry>(.*?)</entry>", t, re.S):
        def g(p):
            m = re.search(p, e, re.S)
            return html.unescape(m.group(1)) if m else ""
        if "/shorts/" not in g(r'<link rel="alternate" href="([^"]*)"'):
            out.append({"id": g(r"<yt:videoId>(.*?)</yt:videoId>"), "c": chaine, "t": g(r"<title>(.*?)</title>"), "p": g(r"<published>(.*?)</published>")[:10], "h": heure(g(r"<published>(.*?)</published>")), "desc": g(r"<media:description>(.*?)</media:description>")})
    return [v for v in out if v["id"] and v["p"]]


def videos_api(chaine, cle, depuis):
    out, page = [], ""
    for _ in range(80):
        p = {"part": "snippet,contentDetails", "playlistId": "UU" + chaine[2:], "maxResults": 50}
        if page:
            p["pageToken"] = page
        d = _api("playlistItems", cle, **p) or {}
        lot = [{"id": (x.get("contentDetails") or {}).get("videoId") or "", "c": chaine, "t": (x.get("snippet") or {}).get("title") or "", "desc": (x.get("snippet") or {}).get("description") or "",
                "p": ((x.get("contentDetails") or {}).get("videoPublishedAt") or "")[:10], "h": heure((x.get("contentDetails") or {}).get("videoPublishedAt"))} for x in d.get("items") or []]
        lot = [v for v in lot if v["id"] and v["p"]]
        out += lot
        page = d.get("nextPageToken") or ""
        if not page or not lot or min(v["p"] for v in lot) < depuis:
            break
    return [v for v in out if v["p"] >= depuis]


# ------------------------------------------------------------------ reconnaissance (sans réseau)
def norm(s):
    s = (s or "").translate(str.maketrans({"ø": "o", "Ø": "O", "æ": "ae", "ł": "l", "Ł": "L", "đ": "d", "ß": "ss", "œ": "oe", "’": " ", "'": " "}))
    return re.sub(r"[^a-z0-9]+", " ", normalize(s)).strip()


def noms_course(nom):
    """Écritures normalisées d'une course ; championnats : (écritures, « ligne » | « clm »)."""
    if nom.startswith("Championnats ") and " · " in nom:
        base, epreuve = norm(nom.split(" · ")[0]), norm(nom.split(" · ")[1])
        ecr = {base} | {a for k, l in ALIAS_CHAMP.items() if base == "championnats " + k for a in l}
        return ecr, "clm" if CLM.search(epreuve) else "ligne"
    n = norm(nom)
    out = {n, *(x for x in [norm(re.split(r" - | \(| / ", nom)[0])] if len(x.split()) > 1 and x not in ("grand prix", "le tour"))}
    for k, l in ALIAS.items():
        if k in n:
            out |= {k, *l}
    return {re.sub(r"^(le|la|les|il) ", "", x) for x in out}, ""


# « giro », « vuelta » et « euro » seuls désignent le grand tour ou le championnat, jamais « Giro d'Abruzzo » ni « Vuelta a Burgos »
SEUL = {"giro": r"(?! (?:d|di|del|dell|della|dello|delle|e|next)\b)", "vuelta": r"(?! (?:a|al|ciclista)\b)", "euro": r"(?! \d)"}


def cite(t, ecritures):
    return max((len(e) for e in ecritures if re.search(rf"\b{re.escape(e)}\b" + SEUL.get(e, ""), t)), default=0)


def numero_etape(t):
    """Numéro d'étape écrit dans un titre normalisé ; 0 = prologue, -1 = dernière étape, None = aucun ou plusieurs différents."""
    vus = {int(a or b or c) if a or b or c else 0 if p else 1 if un else -1 for a, b, c, p, d, un in ETAPE.findall(t)}
    return vus.pop() if len(vus) == 1 else None


def noms_famille(nom):
    """Mots du nom qui suffisent à citer un coureur (« Jonas Vingegaard Hansen » : Vingegaard ou Hansen)."""
    m = norm(nom).split()
    return {x for x in m[1:] if len(x) > 3} or {" ".join(m)} - {""}


def vainqueur_cite(t, nom):
    return any(f" {x} " in f" {t} " for x in noms_famille(nom))


def recaler(liens, courses, ev):
    """Vidéo sans numéro publiée le LENDEMAIN après-midi (Algarve, Luxembourg 2026) : elle passe à la veille si elle en cite le vainqueur, que la chaîne n'a rien d'autre
    pour la veille, et que le vainqueur du jour n'est pas cité ou que la chaîne a une autre vidéo du jour. Sans effet si on la relance."""
    for c in courses:
        if c["jour"]:
            continue
        E = sorted(c["etapes"], key=lambda e: e[1])
        cle = lambda e: f"{c['saison']}|{c['id']}|{e[0]}"
        for avant, e in zip(E, E[1:]):
            if (dt.date.fromisoformat(e[1]) - dt.date.fromisoformat(avant[1])).days != 1:
                continue
            for v in sorted(liens.get(cle(e)) or {}, key=lambda v: ev[v].get("p") or ""):
                t, ch = norm(ev[v]["t"]), ev[v]["c"]
                chaine = lambda k: [x for x in liens.get(k) or {} if ev[x]["c"] == ch]
                if numero_etape(t) is None and vainqueur_cite(t, avant[2]) and not chaine(cle(avant)) and e[2] and (not vainqueur_cite(t, e[2]) or len(chaine(cle(e))) > 1):
                    liens.setdefault(cle(avant), {})[v] = liens[cle(e)].pop(v)
    for k in [k for k, l in liens.items() if not l]:
        del liens[k]


def description_propre(videos):
    vus = {}
    for v in videos:
        for l in {norm(x) for x in v["desc"].split("\n")}:
            vus[l] = vus.get(l, 0) + 1
    for v in videos:
        v["propre"] = " ".join([x for x in v["desc"].split("\n") if x.strip() and vus[norm(x)] < 3 and "http" not in x][:3])[:500]


def associer(v, courses):
    """(race_id, « n » | « F », 1 si derniers km) du seul rattachement possible, sinon None.
    `courses` : {id, noms, champ, jour (True = course d'un jour), etapes: [(n, date, nom du vainqueur)]}."""
    t = norm(v["t"])
    souple, d = CHAINES[v["c"]][2], v.get("d")
    if EXCLUS.search(t) or re.search(r"[\"«“]", v["t"]) or "#shorts" in v["t"].lower() or "#" in v["t"] and d is not None and d <= 180 or d is not None and not 150 <= d <= 1800:
        return None
    annees = {int(a) for a in re.findall(r"\b(?:19|20)\d\d\b", t)}
    if annees and int(v["p"][:4]) not in annees:
        return None
    km = int(bool(DERNIERS_KM.search(t)))
    annonce = bool(RESUME.search(t) or km or RESUME_DESC.search(norm(v.get("propre"))))
    pub = dt.date.fromisoformat(v["p"])

    def ecart(date):
        return (pub - dt.date.fromisoformat(date)).days
    cands = []
    for c in courses:
        if not any(0 <= ecart(e[1]) <= JOURS_PUBLICATION for e in c["etapes"]):
            continue
        force = cite(t, c["noms"])
        if not force or c["champ"] and (c["champ"] == "clm") != bool(CLM.search(t)) or c["champ"] == "ligne" and not (LIGNE.search(t) or (annonce or souple and vainqueur_cite(t, c["etapes"][0][2])) and not CLM.search(t)):
            continue
        cands.append((force, c))
    if not cands:
        return None
    mieux = max(f for f, _ in cands)
    cands = [c for f, c in cands if f == mieux]
    if len(cands) != 1:
        return None
    c = cands[0]
    gagne = lambda e: vainqueur_cite(t, e[2])
    if c["jour"]:
        return (c["id"], "F", km) if annonce or souple and (d >= 300 if d is not None else gagne(c["etapes"][0])) else None
    proches = [e for e in c["etapes"] if 0 <= ecart(e[1]) <= JOURS_PUBLICATION]
    n = numero_etape(t)
    if n is not None:
        n = max(e[0] for e in c["etapes"]) if n == -1 else n
        e = [e for e in proches if e[0] == n]
        return (c["id"], str(n), km) if len(e) == 1 and (annonce or souple) else None
    if ETAPE.search(t):
        return None                                    # plusieurs étapes citées : jamais deviné
    # pas de numéro : la seule étape du jour de publication, à défaut celle de la veille (jamais la veille si une étape s'est courue le jour même)
    jour, veille = [e for e in proches if ecart(e[1]) == 0], [e for e in proches if ecart(e[1]) == 1]
    if jour and veille and (v.get("h") if v.get("h") is not None else 24) < MATIN:      # publiée le matin : le vainqueur cité décide, la veille d'abord
        jour = [e for e in veille if gagne(e)] or [e for e in jour if gagne(e)]
        if not jour:
            return None
    e = jour or [e for e in proches if ecart(e[1]) == 1]
    if len(e) > 1:
        e = [x for x in e if gagne(x)]                 # deux demi-étapes : le vainqueur départage
    if len(e) != 1 or not souple and not gagne(e[0]):          # une chaîne qui numérote ses étapes : sans numéro, c'est le bilan de la course ou de la semaine
        return None
    return (c["id"], str(e[0][0]), km) if annonce or souple and (d >= 300 if d is not None else gagne(e[0])) else None


def rang(x, chaine, duree=None, titre=""):
    """x : [vidéo, chaîne, langue, lisible, derniers km] ; à égalité, celle qui s'annonce comme un résumé, puis la plus longue."""
    return ({"fr": 0, "en": 1}.get(x[2], 2) + 3 * x[4], 1 - x[3], ORDRE[chaine], not RESUME.search(norm(titre)), -(duree or 0))


# ------------------------------------------------------------------ passage
def _lire(chemin):
    try:
        with open(chemin, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _ecrire(chemin, d):
    t = json.dumps(d, ensure_ascii=False, sort_keys=True, separators=(",", ":")).replace("},", "},\n") + "\n"
    try:
        with open(chemin, encoding="utf-8") as f:
            if f.read() == t:
                return
    except OSError:
        pass
    with open(chemin + ".tmp", "w", encoding="utf-8") as f:
        f.write(t)
    os.replace(chemin + ".tmp", chemin)


def lire_courses(data, depuis, jusqua):
    """Courses qui ont une étape courue entre les deux dates, d'après les fiches publiées."""
    out = []
    for an in (_lire(os.path.join(data, "seasons.json")) or {}).get("available") or []:
        for r in (_lire(os.path.join(data, f"index-{an}.json")) or {}).get("races") or []:
            if (r.get("end_date") or r["start_date"]) < depuis or r["start_date"] > jusqua:
                continue
            f = _lire(os.path.join(data, "races", r["id"] + ".json")) or {}
            jour, etapes = f.get("race_type") != "stage_race", []
            for i, s in enumerate(f.get("stages") or []):
                g = [x for x in (s.get("results") or {}).get("stage") or [] if x.get("rank") == 1 and x.get("rider_id")]
                nom = ((f.get("riders") or {}).get(g[0]["rider_id"]) or {}).get("name") or "" if len(g) == 1 else ""
                if s.get("date") and (jour or s.get("number") is not None) and not s.get("cancelled"):
                    etapes.append((s.get("number") if s.get("number") is not None else i, s["date"], nom))
            if etapes:
                noms, champ = noms_course(r["name"])
                out.append({"id": r["id"], "saison": an, "noms": noms, "champ": champ, "jour": jour, "etapes": etapes})
    return out


def passer(data, depuis="", cle="", maintenant=None):
    maintenant = maintenant or dt.datetime.now(dt.timezone.utc)
    auj = maintenant.date().isoformat()
    chemin = os.path.join(data, "videos-etat.json")
    etat = _lire(chemin) or {}
    liens, ev = etat.setdefault("liens", {}), etat.setdefault("videos", {})     # liens : {"saison|race|étape": {vidéo: derniers km}} ; videos : {c, t, i, fr, d, v}
    if cle and etat.get("regles") != REGLES:                                      # règles changées : tout est rejugé
        etat.pop("saison_lue", None)
    if cle and not etat.get("saison_lue") and not depuis:                         # premier passage avec la clé : toute la saison
        depuis = f"{maintenant.year if maintenant.month > 1 else maintenant.year - 1}-01-01"
    entier = bool(depuis)
    depuis = depuis or (maintenant.date() - dt.timedelta(days=JOURS)).isoformat()
    courses = lire_courses(data, depuis, auj)
    if courses:
        with ThreadPoolExecutor(4) as pool:
            lots = list(pool.map(lambda c: videos_api(c, cle, depuis) if cle else videos_rss(c), CHAINES))
        for l in lots:
            description_propre(l)
        lues = [v for l in lots for v in l]
        if cle and entier and all(lots) and etat.get("regles") != REGLES:
            for k in [k for k in liens if k.split("|")[1] in {c["id"] for c in courses}]:
                del liens[k]
            etat["regles"] = REGLES
        fiches = {}
        if cle:
            fiches = fiches_api([v["id"] for v in lues if v["id"] not in ev and any(cite(norm(v["t"]), c["noms"]) for c in courses)], cle, auj)
        saison = {c["id"]: c["saison"] for c in courses}
        for v in lues:
            f = fiches.get(v["id"]) or ev.get(v["id"]) or {}
            r = associer({**v, "d": f.get("d")}, courses)
            if r:
                liens.setdefault(f"{saison[r[0]]}|{r[0]}|{r[1]}", {})[v["id"]] = r[2]
                ev[v["id"]] = {**f, "c": v["c"], "t": v["t"], "p": v["p"] + (f"T{v['h']:02d}" if v.get("h") is not None else "")}
        recaler(liens, courses, ev)
        if cle and entier and all(lots):       # une chaîne en panne : toute la saison sera relue au passage suivant
            etat["saison_lue"] = auj
    limite = (maintenant.date() - dt.timedelta(days=JOURS_VERIF)).isoformat()
    if cle:
        for x, f in fiches_api([x for x, f in ev.items() if f.get("fr") is None or f["v"] < limite], cle, auj).items():
            ev[x].update(f or {"fr": 0, "i": 0, "v": auj})
    else:
        for x in [x for x, f in ev.items() if "v" not in f or f.get("fr") is None and f["v"] < limite]:
            ev[x].update(fiche_oembed(x, auj) or {})
    sorties = {str(an): {} for an in (_lire(os.path.join(data, "seasons.json")) or {}).get("available") or []}   # fichier vide plutôt qu'absent
    for k, l in liens.items():
        an, race, ref = k.split("|")
        choix = [([x, *CHAINES[ev[x]["c"]][:2], ev[x]["i"], km], ev[x]["c"], ev[x].get("d"), ev[x].get("t") or "") for x, km in l.items() if ev[x].get("fr") != 0 and "i" in ev[x]]
        sorties.setdefault(an, {})
        if choix:
            sorties[an].setdefault(race, {})[ref] = min(choix, key=lambda c: rang(*c))[0]
    for an, s in sorties.items():
        _ecrire(os.path.join(data, f"videos-{an}.json"), {"version": VERSION, "courses": s})
    if liens or etat.get("saison_lue"):
        _ecrire(chemin, etat)
    n = sum(len(r) for s in sorties.values() for r in s.values())
    print(f"[VIDEOS] {len(courses)} course(s) depuis le {depuis}, {n} vidéo(s) publiée(s) ; requêtes {COMPTEUR} ; clé YouTube : {'oui' if cle else 'NON (pays non contrôlés)'}")
    return n


# ------------------------------------------------------------------ essais sans réseau (titres réels de 2026)
def _test():
    def C(i, nom, jour, *etapes):
        n, champ = noms_course(nom)
        return {"id": i, "saison": 2026, "noms": n, "champ": champ, "jour": jour, "etapes": list(etapes)}
    cs = [C("giro", "Giro d'Italia", False, (8, "2026-05-15", "Jhonatan Narvaez"), (9, "2026-05-16", "Jonas Vingegaard Hansen"), (10, "2026-05-19", "Filippo Ganna"), (11, "2026-05-20", "Jhonatan Narvaez")),
          C("tdf", "Tour de France", False, (9, "2026-07-12", "Tim Merlier"), (10, "2026-07-14", "Tadej Pogačar"), (11, "2026-07-15", "Tadej Pogačar")),
          C("vuelta", "La Vuelta Ciclista a España", False, (4, "2026-08-25", "Tadej Pogačar"), (5, "2026-08-26", "Matthew Brennan"), (21, "2026-09-13", "Tobias Halland Johannessen")),
          C("prx", "Paris-Roubaix Hauts-de-France", True, (0, "2026-04-12", "Wout Van Aert")), C("msr", "Milano-Sanremo", True, (0, "2026-03-21", "Tadej Pogačar")),
          C("lom", "Il Lombardia", True, (0, "2026-10-10", "Paul Seixas")), C("mr", "Championnats du monde · course en ligne", True, (0, "2026-09-27", "Brandon McNulty")),
          C("mc", "Championnats du monde · contre-la-montre", True, (0, "2026-09-20", "Remco Evenepoel")), C("pn", "Paris-Nice", False, (1, "2026-03-08", "Luke Lamperti")),
          C("strade", "Strade Bianche", True, (0, "2026-03-07", "Tadej Pogačar")), C("tda", "Tour Auvergne - Rhône-Alpes", False, (7, "2026-06-13", "Paul Seixas"), (8, "2026-06-14", "Paul Seixas"))]
    EU, RT, AS, TN, GI, FL = ("UCozt5iXNqmhU1I7tcjJ0UFQ", "UCLrFHKfx_Fs8vBJBRBeGIKg", "UCSpycUnuU0IVF7gGIhGojhg", "UCfDfvvMARk4TKcC62ALi6eA", "UCe10BxbsFg9Kbmkg-ean_Dg", "UCljVdpux_uz7NydDWYEeSIA")

    def essai(c, titre, p, attendu, d=None, desc="", h=None):
        r = associer({"c": c, "t": titre, "p": p, "d": d, "h": h, "propre": desc}, cs)
        assert (r and r[:2]) == attendu, (titre, r)
        return r
    # Eurosport raconte sans dire « résumé »
    essai(EU, "GIRO D'ITALIA 2026 - DUEL AU GÉNÉRAL ! Jonas Vingegaard SURPASSE Felix Gall et remporte l'étape 9", "2026-05-16", ("giro", "9"))
    essai(EU, "GIRO D'ITALIA 2026 - IMBATTABLE ! Jhonatan Narvaez décroche une TROISIÈME VICTOIRE sur l'étape 11", "2026-05-20", ("giro", "11"))
    essai(EU, "VUELTA 2026 - FINAL MOUVEMENTÉ ! Wout Van Aert et Tadej Pogacar à L'ATTAQUE, Brennan l'emporte", "2026-08-26", ("vuelta", "5"))
    essai(EU, "VUELTA 2026 : IL LA TIENT ENFIN ! Johannessen remporte la dernière étape après un duel DÉLICIEUX", "2026-09-13", ("vuelta", "21"))
    essai(EU, "VUELTA 2026 - POGACAR PLIE DÉJÀ TOUT ! Le Slovène triomphe après 50 km en SOLITAIRE", "2026-08-25", ("vuelta", "4"))
    essai(EU, "TOUR DE FRANCE 2026 - LE CHAOS TOTAL sur la route des Alpes", "2026-07-14", None)                         # « route », rien de sûr
    essai(EU, "TOUR DE FRANCE 2026 - LE CHAOS TOTAL dans les Alpes !", "2026-07-14", ("tdf", "10"), 800)               # durée connue (clé), jour même
    essai(EU, "TOUR DE FRANCE 2026 - LE CHAOS TOTAL dans les Alpes !", "2026-07-14", None)
    essai(FL, "Moments forts de la course en ligne Hommes Élites - Championnats du Monde Route UCI 2026", "2026-09-28", ("mr", "F"))
    essai(EU, "PARIS-ROUBAIX 2026 - LÉGENDAIRE ! Wout van Aert bat Pogacar au vélodrome", "2026-04-12", ("prx", "F"))
    # réactions, analyses, archives, films de la saison : jamais
    for t, p in (("GIRO D'ITALIA 2026 - \"Vingegaard a mis un coup sur la tête de ses adversaires\" : L'analyse des RP", "2026-05-16"), ("Le film du GIRO 2026 : Les 21 étapes réunies (4K)", "2026-05-20"),
                 ("PARIS-ROUBAIX 2023 - Le jour où van der Poel et van Aert se sont livré un duel ÉPIQUE dans le Nord", "2026-04-12"), ("TOUR DE FRANCE 2025 - HISTORIQUE ! Van Aert fait craquer Pogacar", "2026-07-14"),
                 ("CYCLISME - Tadej Pogacar remporte une course", "2026-07-14")):
        essai(EU, t, p, None, 700)
    essai(RT, "Tour de France 2026 : 10e étape, le résumé", "2026-07-14", ("tdf", "10"))
    essai(RT, "Tour de France 2026 - Résumé de la 9e étape", "2026-07-13", ("tdf", "9"))
    essai(RT, "Tour de France Femmes 2026 : 10e étape, le résumé", "2026-07-14", None)
    essai(RT, "Tour de France 2026 : 3e étape, le résumé", "2026-07-14", None)                                        # numéro sans étape proche
    essai(RT, "Cyclisme : Tadej Pogacar remporte son premier Milan-Sanremo | Résumé", "2026-03-21", ("msr", "F"))
    essai(RT, "Mondiaux de cyclisme : résumé du contre-la-montre hommes", "2026-09-20", ("mc", "F"))
    essai(RT, "Mondiaux de cyclisme : résumé de la course en ligne hommes", "2026-09-28", ("mr", "F"))
    essai(AS, "Paris-Nice 2026 - Étape 1 - Le Résumé Long", "2026-03-08", ("pn", "1"))
    essai(AS, "Tour Auvergne-Rhône-Alpes 2026 - Étape 8 - Résumé Long", "2026-06-14", ("tda", "8"))
    essai(AS, "Paris-Roubaix Hauts-de-France 2026 - Flamme Rouge / Last Km", "2026-04-12", None)
    essai(AS, "Paris-Nice - Best of de l'édition 2026", "2026-03-08", None)
    essai(TN, "SUPER SEIXAS MAKES HISTORY! 👑 | 2026 Men's Il Lombardia Highlights | TNT Sports Cycling", "2026-10-10", ("lom", "F"))
    assert essai(TN, "WHAT A FINISH! | 2026 Men's Tour de France Stage 10 Final KM's | TNT Sports Cycling", "2026-07-14", ("tdf", "10"))[2] == 1
    essai(TN, "UNSTOPPABLE | 2026 Women's Giro d'Italia Stage 9 Highlights", "2026-05-16", None)
    essai(GI, "TADEJ POGAČAR IGNITES ON MONTE SANTE MARIE!! 🔥 | Strade Bianche 2026", "2026-03-07", ("strade", "F"))
    essai(GI, "THE STAGE EXPLODES WITH ATTACK AFTER ATTACK!! 🔥🔥 | Giro d'Italia 2026 - Stage 11 | Highlights", "2026-05-20", ("giro", "11"))
    essai(GI, "Best of Giro-E Stage 10 ⚡️⏮️🎬#GiroE26", "2026-05-19", None)
    essai(FL, "Tour de France 2026 Stage 10 Highlights", "2026-07-15", ("tdf", "10"))
    essai(FL, "Tour de France 2026 Stage 10 Highlights", "2026-07-14", None, 90)
    essai(EU, "VUELTA 2026 - La CHUTE TERRIBLE de Tadej Pogacar qui ABANDONNE sur le Tour d'Espagne !", "2026-08-26", None, 273)
    essai(EU, "Cyclisme : Paris-Roubaix, Mondiaux... Quelle est la meilleure course de l'année ?", "2026-04-12", None, 690)
    essai(GI, "ATTACK AFTER ATTACK IN A THRILLING FINAL! 🔥 | Stage 10 | Il Giro d'Abruzzo 2026", "2026-05-19", None)       # une autre course que le Giro
    # championnat en ligne : Eurosport n'écrit ni « résumé » ni « course en ligne », le vainqueur cité suffit (lien envoyé par le propriétaire)
    cs += [C("fr", "Championnats de France · course en ligne", True, (0, "2026-06-28", "Romain Gregoire"))]
    essai(EU, "CHAMPIONNATS DE FRANCE 2026 - STRATÉGIE PARFAITE ! Romain Grégoire sacré après une course palpitante", "2026-06-28", ("fr", "F"), 700)
    essai(EU, "CHAMPIONNATS DE FRANCE 2026 - STRATÉGIE PARFAITE ! Une autre sacrée après une course palpitante", "2026-06-28", None, 700)
    # publiées le lendemain matin (cas réels : Tours de l'Algarve et d'AlUla) : l'étape de la veille
    cs += [C("alg", "Volta ao Algarve em Bicicleta", False, (2, "2026-02-19", "Paul Seixas"), (3, "2026-02-20", "Filippo Ganna"), (4, "2026-02-21", "Paul Magnier")),
           C("ula", "AlUla Tour", False, (1, "2026-01-27", "Jonathan Milan"), (2, "2026-01-28", "Jonathan Milan"), (3, "2026-01-29", "Yannis Voisard"))]
    essai(EU, "TOUR DE L'ALGARVE - INCROYABLE ! PAUL SEIXAS signe sa PREMIÈRE victoire en dominant AYUSO et ALMEIDA", "2026-02-20", ("alg", "2"), 661, h=8)
    essai(EU, "TOUR DE L'ALGARVE - Seixas IMPRESSIONNE ENCORE sur un chrono, Ganna intouchable", "2026-02-21", ("alg", "3"), 620, h=8)
    essai(EU, "TOUR DE L'ALGARVE - Une étape folle", "2026-02-21", None, 620, h=8)
    essai(EU, "ALULA TOUR 2026 - Jonathan Milan s'offre son premier bouquet de 2026 !", "2026-01-28", ("ula", "1"), 489, h=8)
    essai(EU, "ALULA TOUR 2026 - Jonathan Milan reçu 2 sur 2 !", "2026-01-29", ("ula", "2"), 483, h=8)
    essai(AS, "Tour de France 2026 - First week highlights", "2026-07-12", None, 400)
    essai(AS, "Tour Auvergne-Rhône-Alpes 2026 - Race Highlights", "2026-06-14", None, 400)
    liens = {"2026|alg|4": {"a": 0}, "2026|ula|2": {"b": 0, "c": 0}, "2026|alg|2": {"d": 0}}
    fiches = {"a": {"c": EU, "t": "TOUR DE L'ALGARVE - Seixas IMPRESSIONNE ENCORE sur un chrono, Ganna intouchable", "p": "2026-02-21T15"}, "b": {"c": EU, "t": "ALULA TOUR 2026 - Jonathan Milan s'offre son premier bouquet de 2026 !", "p": "2026-01-28T14"},
              "c": {"c": EU, "t": "ALULA TOUR 2026 - Jonathan Milan reçu 2 sur 2 !", "p": "2026-01-29T09"}, "d": {"c": EU, "t": "TOUR DE L'ALGARVE - PAUL SEIXAS", "p": "2026-02-20T08"}}
    for _ in range(2):
        recaler(liens, cs, fiches)
        assert liens == {"2026|alg|3": {"a": 0}, "2026|ula|1": {"b": 0}, "2026|ula|2": {"c": 0}, "2026|alg|2": {"d": 0}}, liens
    fiches["d"]["t"] = "TOUR DE L'ALGARVE - Filippo Ganna s'impose"
    liens = {"2026|alg|4": {"a": 0}, "2026|alg|3": {"d": 0}}                         # la veille a déjà sa vidéo : le titre parle du jour
    recaler(liens, cs, fiches)
    assert liens == {"2026|alg|4": {"a": 0}, "2026|alg|3": {"d": 0}}
    essai(EU, "🚀🚴 Paul Magnier s'impose sur le Tour de l'Algarve ! #cycling", "2026-02-21", None, 165, h=17)
    essai(TN, "Paul Seixas STUNS With Maiden Lombardia Win! 🔥| The Gruppetto", "2026-10-11", None, 1500)
    # deux étapes citées ; numéros
    essai(RT, "Tour de France 2026 : résumé, étape 9 et étape 10", "2026-07-14", None)
    assert [numero_etape(norm(x)) for x in ("la 1ère étape", "Étape 12 -", "Stage 7 |", "dernière étape", "avant-dernière étape", "FINAL! | Stage 2 |", "Prologue", "rien")] == [1, 12, 7, -1, None, 2, 0, None]
    assert duree_s("PT8M5S") == 485 and lisible_fr({"blocked": ["US"]}) and not lisible_fr({"allowed": ["BE"]})
    # choix : le français d'abord, un résumé avant des derniers kilomètres
    x = [(["a", "RTBF Sport", "fr", 1, 0], RT), (["b", "Eurosport", "fr", 1, 0], EU), (["c", "TNT Sports", "en", 1, 0], TN), (["d", "Tour de France", "fr", 0, 0], AS), (["e", "TNT Sports", "en", 1, 1], TN)]
    assert [v[0][0] for v in sorted(x, key=lambda c: rang(*c))] == ["b", "a", "d", "c", "e"]
    print("[OK] videos_courses : tests passés")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Résumés vidéo officiels des courses")
    ap.add_argument("--data", default="data")
    ap.add_argument("--depuis", default="")
    ap.add_argument("--test", action="store_true")
    a = ap.parse_args()
    if a.test:
        _test()
    else:
        passer(a.data, a.depuis, os.environ.get("YOUTUBE_API_KEY", "").strip())
