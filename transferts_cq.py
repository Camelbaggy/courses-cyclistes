#!/usr/bin/env python3
"""Transferts de la saison suivante et niveau des équipes par saison, d'après CQ Ranking (accord obtenu ; crédit « CQ Ranking »).

Politesse : celle de `cqranking.py` (même User-Agent, >= 2,5 s entre requêtes). Aucune URL devinée : la page des transferts est le
lien de l'accueil (`transfers.asp?year=AAAA`), les pays sont les valeurs de SON formulaire, les fiches les liens `rider.asp` lus.

- `python transferts_cq.py --data data [--budget-min 5]` : data/transferts-<AAAA>.json (une page par pays, puis la fiche des seuls
  coureurs dont le nom est l'un des nôtres : `rider_id` posé seulement si la date de naissance est ÉGALE). Reprenable : les fiches lues
  sont gardées dans data/transferts_cq_fiches.json ; les pages sont relues au plus une fois par jour (août-janvier), sinon par semaine.
- `python transferts_cq.py --niveaux [--depuis 2002]` : niveaux_equipes.json {saison: [[équipe, niveau, code CQ]]} (liste déroulante
  des équipes de la page de chaque saison). Niveau : « WT » (WTT, PRO 2005-2014), « Pro » (PROT, PCT), « Cont » (CONT), « GS1/2/3 »
  (TT1/2/3, avant 2005) ; autre (cyclo-cross) : absent.
- `python transferts_cq.py --test` (sans réseau, page réelle allégée).
"""
import argparse
import datetime
import html
import os
import re
import sys
import urllib.parse
from typing import Any, Dict, List, Optional

import cqranking
import netutil
import wikidata

SOURCE = "CQ Ranking"
ICI = os.path.dirname(os.path.abspath(__file__))
NIVEAUX_FICHIER = os.path.join(ICI, "niveaux_equipes.json")
NIVEAUX = {"WTT": "WT", "PRO": "WT", "PROT": "Pro", "PCT": "Pro", "CONT": "Cont", "TT1": "GS1", "TT2": "GS2", "TT3": "GS3"}
CATEGORIES = ("Junior", "Elite-2")


# Coquille avérée de la source (vérifiée : même équipe, même code DCT) : CQ écrit « Decathlon - CMA CMG Team » pour CMA CGM
COQUILLES = {"cma cmg": "cma cgm"}
VIDES = {"team", "pro", "cycling", "procycling", "professional", "the", "p", "b", "pb", "presented", "by"}


def _cles_equipe(nom: str) -> List[str]:
    """Nom normalisé puis, à défaut, les mêmes mots collés sans les mots génériques (« Quick-Step » = « Quickstep ») : jamais flou."""
    nom = netutil.normalize(nom)
    for faux, juste in COQUILLES.items():
        nom = nom.replace(faux, juste)
    mots = nom.split()
    return [" ".join(mots), "".join(m for m in mots if m not in VIDES)]


def index_niveaux(chemin: str = NIVEAUX_FICHIER) -> Dict[str, List[Dict[str, set]]]:
    """{saison: [{clé exacte: niveaux}, {clé compacte: niveaux}]} d'après niveaux_equipes.json."""
    out: Dict[str, List[Dict[str, set]]] = {}
    for an, equipes in (cqranking._lire_json(chemin, {}).get("saisons") or {}).items():
        cles: List[Dict[str, set]] = [{}, {}]
        for nom, niveau, _ in equipes:
            for i, c in enumerate(_cles_equipe(nom)):
                if c:
                    cles[i].setdefault(c, []).append(niveau)
        out[an] = cles
    return out


def niveau_equipe(index: Dict[str, List[Dict[str, set]]], saison: int, libelles: Any) -> Optional[str]:
    """Niveau de l'équipe CETTE saison : un seul candidat de ce nom, sinon None (inconnu)."""
    cles = index.get(str(saison))
    if not cles:
        return None
    for i in (0, 1):
        trouves = [cles[i][k] for k in {_cles_equipe(l)[i] for l in libelles} if k in cles[i]]
        if trouves:
            valeurs = {v for t in trouves for v in t}
            return next(iter(valeurs)) if len(valeurs) == 1 else None
    return None


def _texte(x: str) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", x)).replace("\xa0", " ").split())


def options(page: str, nom: str) -> List[List[str]]:
    """[[valeur, libellé]] de la liste déroulante `nom` de la page."""
    i = page.find('id="%s"' % nom)
    if i < 0:
        return []
    bloc = page[i:page.find("</select>", i)]
    return [[v, _texte(t)] for v, t in re.findall(r"<option[^>]*?value=\"?(\d+)\"?[^>]*>([^<]*)", bloc)]


def lire_equipes(page: str) -> List[List[Any]]:
    """[[équipe, niveau, code CQ]] de la saison affichée."""
    out = []
    for _, libelle in options(page, "listTeams"):
        code, _, nom = libelle.partition(" - ")
        if nom:
            out.append([nom.strip(), NIVEAUX.get(code), code])
    return out


def lire_transferts(page: str) -> List[Dict[str, Any]]:
    """Blocs d'une page de résultats : [{equipe, niveau?, nom_avant?, arretee?, mouvements: [{section, cq_id, nom, nat?, note?,
    autre: {nom, code?} | {categorie} | {retraite} | None}]}]."""
    morceaux = re.split(r"(?s)<th class=navbar colspan=4 align=left>", page)[1:]
    blocs = []
    for m in morceaux:
        titre = _texte(m[:m.find("</th>")])
        niv = re.search(r"\s*\((\w+)\)$", titre)
        nom = titre[:niv.start()] if niv else titre
        nom = re.sub(r"\s+(19|20)\d\d$", "", nom)
        bloc: Dict[str, Any] = {"equipe": nom, "mouvements": []}
        if niv and NIVEAUX.get(niv.group(1)):
            bloc["niveau"] = NIVEAUX[niv.group(1)]
        avant = re.search(r"Name \d{4}: (?:&quot;|\")(.*?)(?:&quot;|\")", m)
        if avant and _texte(avant.group(1)) != nom:
            bloc["nom_avant"] = _texte(avant.group(1))
        if re.search(r"Team stops in \d{4}", m):
            bloc["arretee"] = True
        section = ""
        for tr in re.findall(r"(?s)<tr[^>]*>(.*?)</tr>", m):
            th = re.search(r"(?s)<th class=tabheader\w* colspan=6 align=left>(.*?)</th>", tr)
            if th:
                section = _texte(th.group(1))
                continue
            r = re.search(r"(?s)<a href=rider\.asp\?riderid=(\d+)>(.*?)</a>(.*?)</td>", tr)
            if not r or not section:
                continue
            mouvement: Dict[str, Any] = {"section": section, "cq_id": int(r.group(1)), "nom": _texte(r.group(2))}
            drapeau = re.search(r"flags/(\w+)\.gif", tr)
            if drapeau:
                mouvement["nat"] = drapeau.group(1).upper()
            note = re.search(r"\((from|until) (\d{1,2}) (\w{3,4})\)", _texte(r.group(3)))
            if note:
                mouvement["note"] = list(note.groups())
            derniere = re.findall(r"(?s)<td[^>]*width=44%[^>]*>(.*?)</td>", tr)
            autre = derniere[-1] if len(derniere) > 1 else ""
            lien = re.search(r"(?s)<a href=transfers\.asp\?year=\d+&teamcode=([^>\s\"']+)>(.*?)</a>", autre)
            if lien:
                mouvement["autre"] = {"nom": _texte(lien.group(2)), "code": lien.group(1)}
            elif _texte(autre) == "Retires":
                mouvement["autre"] = {"retraite": True}
            elif _texte(autre) in CATEGORIES:
                mouvement["autre"] = {"categorie": _texte(autre)}
            elif _texte(autre) not in ("", "???"):
                mouvement["autre"] = {"nom": _texte(autre)}
            bloc["mouvements"].append(mouvement)
        blocs.append(bloc)
    return blocs


MOIS = {"jan": 1, "feb": 2, "mrt": 3, "mar": 3, "apr": 4, "mei": 5, "may": 5, "jun": 6, "jul": 7, "aug": 8, "sep": 9, "okt": 10,
        "oct": 10, "nov": 11, "dec": 12}


def construire(blocs: List[Dict[str, Any]], saison: int) -> List[Dict[str, Any]]:
    """Mouvements dédoublonnés (la même arrivée et le même départ n'en font qu'un). « STAY » et « STAY or OUT ? » : ignorés."""
    equipes = {netutil.slugify(b["equipe"]): {k: v for k, v in (("nom", b["equipe"]), ("niveau", b.get("niveau")),
                                                                  ("nom_avant", b.get("nom_avant"))) if v} for b in blocs}
    codes = {netutil.slugify(m["autre"]["nom"]): m["autre"]["code"] for b in blocs for m in b["mouvements"]
             if (m.get("autre") or {}).get("code")}

    avant = {netutil.slugify(b["nom_avant"]): netutil.slugify(b["equipe"]) for b in blocs if b.get("nom_avant")}

    def equipe(nom: str) -> Dict[str, Any]:
        s = netutil.slugify(nom)
        if s not in equipes and s in avant:            # cité sous son nom de la saison passée : même équipe
            s = avant[s]
            nom = equipes[s]["nom"]
        e = dict(equipes.get(s) or {"nom": nom})
        if s in codes:
            e["code"] = codes[s]
        return e

    out: Dict[tuple, Dict[str, Any]] = {}
    for b in blocs:
        for m in b["mouvements"]:
            sec = m["section"]
            entree = sec == "IN" or sec.startswith("IN during")
            if not entree and not (sec == "OUT" or sec.startswith("OUT during")):
                continue
            autre = m.get("autre")
            ici = equipe(b["equipe"])
            la = equipe(autre["nom"]) if autre and autre.get("nom") else None
            de, vers = (la, ici) if entree else (ici, la)
            en_saison = "during" in sec
            t: Dict[str, Any] = {"coureur": {"nom": m["nom"], "cq_id": m["cq_id"]}}
            if m.get("nat"):
                t["coureur"]["nat"] = m["nat"]
            if de:
                t["de"] = de
            if vers:
                t["vers"] = vers
            if autre and autre.get("retraite"):
                t["type"] = "retraite"
            elif autre and autre.get("categorie"):
                t["type"] = "arrivee" if entree else "depart"
                t["de" if entree else "vers"] = {"categorie": autre["categorie"]}
            elif de and vers:
                t["type"] = "transfert"
            else:
                t["type"] = "arrivee" if entree else "depart"
            if en_saison:
                t["en_saison"] = saison - 1
                note = m.get("note")
                mois = MOIS.get((note[2] if note else "").lower())
                if mois:
                    t["date"] = "%d-%02d-%02d" % (saison - 1, mois, int(note[1]))
                    t["date_type"] = "depuis" if note[0] == "from" else "jusqu_au"
            cle = (m["cq_id"], netutil.slugify((t.get("de") or {}).get("nom", "")), netutil.slugify((t.get("vers") or {}).get("nom", "")))
            autre_cle = next((k for k in out if k[0] == m["cq_id"] and (not cle[1] or not k[1] or k[1] == cle[1])
                              and (not cle[2] or not k[2] or k[2] == cle[2])), None)
            if autre_cle:
                deja = out[autre_cle]
                for k, v in t.items():
                    deja.setdefault(k, v)
                if deja.get("de", {}).get("nom") and deja.get("vers", {}).get("nom"):
                    deja["type"] = "transfert"
            else:
                out[cle] = t
    # un coureur ne rejoint pas la même équipe depuis deux équipes : ancien nom cité sans lien = même départ (on garde l'équipe liée)
    uniques: Dict[tuple, Dict[str, Any]] = {}
    for (cq, _, vers), t in sorted(out.items(), key=lambda kv: ("code" not in (kv[1].get("de") or {}), "niveau" not in (kv[1].get("de") or {}))):
        uniques.setdefault((cq, vers or id(t), t.get("en_saison")), t)
    return sorted(uniques.values(), key=lambda t: (netutil.normalize(t["coureur"]["nom"]), t["coureur"]["cq_id"],
                                                (t.get("vers") or {}).get("nom", "")))


def nos_coureurs(data: str) -> Dict[str, List[Dict[str, str]]]:
    """Coureurs de nos fichiers ayant une date de naissance, indexés par chaque mot de leur nom."""
    vus: Dict[str, Dict[str, str]] = {}
    for f in sorted(os.listdir(data)) if os.path.isdir(data) else []:
        if re.fullmatch(r"riders-\d{4}\.json", f):
            for rid, c in (cqranking._lire_json(os.path.join(data, f), {}).get("riders") or {}).items():
                if c.get("birth_date"):
                    vus.setdefault(rid, {"rider_id": rid, "name": c.get("name") or "", "naissance": c["birth_date"]})
        elif re.fullmatch(r"ranking(-\d{4})?\.json", f):
            for r in cqranking._lire_json(os.path.join(data, f), {}).get("rows") or []:
                if r.get("rider_id") and r.get("birth_date"):
                    vus.setdefault(r["rider_id"], {"rider_id": r["rider_id"], "name": r.get("name") or "", "naissance": r["birth_date"]})
    index: Dict[str, List[Dict[str, str]]] = {}
    for c in vus.values():
        for mot in set(netutil.normalize(c["name"]).split()):
            index.setdefault(mot, []).append(c)
    return index


def candidats(nom: str, index: Dict[str, List[Dict[str, str]]]) -> List[Dict[str, str]]:
    vus = {c["rider_id"]: c for mot in netutil.normalize(nom).split() for c in index.get(mot, [])}
    return [c for c in vus.values() if wikidata.nom_concorde(c["name"], [nom])]


def rider_id(nom: str, naissance: Optional[str], index: Dict[str, List[Dict[str, str]]]) -> Optional[str]:
    """Notre identifiant seulement si la date de naissance est égale, le nom concordant et le candidat unique."""
    ok = [c for c in candidats(nom, index) if naissance and c["naissance"] == naissance]
    return ok[0]["rider_id"] if len(ok) == 1 else None


class Session(cqranking.Session):
    def poster(self, rel: str, champs: Dict[str, str]) -> Optional[str]:
        if self.epuise():
            return None
        self.requetes += 1
        texte = netutil.fetch_text(cqranking.BASE + rel, data=urllib.parse.urlencode(champs).encode(), encoding=cqranking.ENCODAGE,
                                   headers={"User-Agent": cqranking.USER_AGENT, "Accept": "text/html",
                                            "Content-Type": "application/x-www-form-urlencoded"})
        if texte is None:
            self.echecs += 1
        return texte


def a_relire(doc: Dict[str, Any], maintenant: datetime.datetime) -> bool:
    try:
        lu = datetime.datetime.strptime(doc["lu_le"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.timezone.utc)
    except (KeyError, ValueError):
        return True
    delai = 20 if maintenant.month >= 8 or maintenant.month == 1 else 7 * 24
    return maintenant - lu >= datetime.timedelta(hours=delai)


def mettre_a_jour(data: str, budget_min: float = 5.0, sess: Optional[Session] = None,
                  maintenant: Optional[datetime.datetime] = None) -> Optional[Dict[str, Any]]:
    """Écrit data/transferts-<AAAA>.json ; lecture incomplète des pages = fichier précédent gardé."""
    maintenant = maintenant or datetime.datetime.now(datetime.timezone.utc)
    sess = sess or Session(data, budget_min=budget_min)
    existants = sorted(f for f in os.listdir(data) if re.fullmatch(r"transferts-\d{4}\.json", f))
    chemin = os.path.join(data, existants[-1]) if existants else ""
    doc = cqranking._lire_json(chemin, {}) if chemin else {}
    if a_relire(doc, maintenant):
        accueil = sess.page("start.asp") or ""
        lien = re.search(r"transfers\.asp\?year=(\d{4})", accueil)
        page = sess.page(lien.group(0)) if lien else None
        pays = options(page or "", "listCountries")
        blocs: List[Dict[str, Any]] = []
        lus = 0
        for valeur, _ in pays:
            r = sess.poster("transfers.asp", {"listYears": lien.group(1), "listCountries": valeur, "butSearch": " Search "})
            if r is None:
                break
            lus += 1
            blocs += lire_transferts(r)
        mouvements = construire(blocs, int(lien.group(1))) if pays and lus == len(pays) else []
        ancien = len(doc.get("transferts") or []) if doc.get("saison") == (int(lien.group(1)) if lien else 0) else 0
        if not mouvements or len(mouvements) < 0.8 * ancien:
            print("[TRANSFERTS] pages incomplètes ou liste réduite (%d/%d pays, %d mouvements) : fichier précédent gardé"
                  % (lus, len(pays), len(mouvements)))
            if not doc:
                return None
        else:
            doc = {"saison": int(lien.group(1)), "source": SOURCE, "url": cqranking.BASE + lien.group(0),
                   "lu_le": maintenant.strftime("%Y-%m-%dT%H:%M:%SZ"), "transferts": mouvements,
                   "equipes_arretees": sorted(b["equipe"] for b in blocs if b.get("arretee"))}
            chemin = os.path.join(data, "transferts-%d.json" % doc["saison"])
    if not doc:
        return None
    # fiches (naissance) des coureurs qui portent l'un de nos noms : Français puis WorldTeams / ProTeams d'abord
    cache_chemin = os.path.join(data, "transferts_cq_fiches.json")
    fiches = cqranking._lire_json(cache_chemin, {})
    index = nos_coureurs(data)
    voulus = [t for t in doc["transferts"] if candidats(t["coureur"]["nom"], index)]

    def rang(t: Dict[str, Any]) -> tuple:
        niveaux = {(t.get(k) or {}).get("niveau") for k in ("de", "vers")}
        return (t["coureur"].get("nat") != "FRA", "WT" not in niveaux, "Pro" not in niveaux, t["coureur"]["nom"])

    nouvelles = pannes = 0
    for t in sorted(voulus, key=rang):
        cle = str(t["coureur"]["cq_id"])
        if cle in fiches:
            continue
        page = sess.page("rider.asp?riderid=%s" % cle)
        if page is None:
            if sess.absente:
                continue
            pannes += 1                                  # connexion coupée : on passe à la suivante, 5 de suite = fin du passage
            if pannes >= 5 or sess.epuise() or netutil.hote_bloque(cqranking.BASE):
                break
            continue
        pannes = 0
        fiche, statut, _ = cqranking.lire_fiche(page)
        if fiche:
            fiches[cle] = fiche.get("naissance") if statut == "jour" else None
            nouvelles += 1
    for t in doc["transferts"]:
        r = rider_id(t["coureur"]["nom"], fiches.get(str(t["coureur"]["cq_id"])), index)
        if r:
            t["coureur"]["rider_id"] = r
        else:
            t["coureur"].pop("rider_id", None)
    doc["fiches_restantes"] = sum(1 for t in voulus if str(t["coureur"]["cq_id"]) not in fiches)
    if nouvelles:
        cqranking._ecrire_json(cache_chemin, fiches, compact=True)
    if cqranking._lire_json(chemin, None) != doc:
        cqranking._ecrire_json(chemin, doc, compact=True)
    print("[TRANSFERTS] %d : %d mouvements, %d avec notre rider_id, %d fiches à lire (%d requêtes)" % (
        doc["saison"], len(doc["transferts"]), sum(1 for t in doc["transferts"] if t["coureur"].get("rider_id")),
        doc["fiches_restantes"], sess.requetes))
    return doc


def niveaux(depuis: int, sess: Session, chemin: str = NIVEAUX_FICHIER) -> int:
    doc = cqranking._lire_json(chemin, {"saisons": {}})
    accueil = sess.page("start.asp") or ""
    lien = re.search(r"transfers\.asp\?year=(\d{4})", accueil)
    page = sess.page(lien.group(0)) if lien else None
    for valeur, _ in options(page or "", "listYears"):
        an = int(valeur)
        if an < depuis or (str(an) in doc["saisons"] and an < int(lien.group(1)) - 1):
            continue                                        # saison passée déjà lue : figée
        p = page if an == int(lien.group(1)) else sess.page("transfers.asp?year=%d" % an)
        equipes = lire_equipes(p or "")
        if equipes:
            doc["saisons"][str(an)] = equipes
    doc.update(source=SOURCE, url=cqranking.BASE + (lien.group(0) if lien else ""))
    cqranking._ecrire_json(chemin, doc, compact=True)
    print("[TRANSFERTS] niveaux : %d saisons (%d requêtes)" % (len(doc["saisons"]), sess.requetes))
    return len(doc["saisons"])


def _tests() -> None:
    import shutil
    import tempfile
    with open(os.path.join(ICI, "tools", "fixtures", "cqranking", "transferts_2027.html"), encoding="cp1252") as f:
        page = f.read()
    assert options(page, "listCountries")[0] == ["16", "France"] and options(page, "listYears")[0] == ["2027", "2026-2027"]
    eq = lire_equipes(page)
    assert ["Cofidis", "Pro", "PROT"] in eq and ["Groupama - FDJ United", "WT", "WTT"] in eq, eq
    blocs = lire_transferts(page)
    assert [b["equipe"] for b in blocs] == ["AVC Aix-en-Provence - Dole", "St Michel - Preference Home - Auber 93", "XEFI"], blocs
    assert blocs[1]["arretee"] and blocs[2]["nom_avant"] == "TotalEnergies" and blocs[2]["niveau"] == "Pro"
    t = {x["coureur"]["nom"]: x for x in construire(blocs, 2027)}
    assert t["LUZI Maxime"] == {"coureur": {"nom": "LUZI Maxime", "cq_id": 39467, "nat": "FRA"}, "de": {"categorie": "Elite-2"},
                                "vers": {"nom": "AVC Aix-en-Provence - Dole", "niveau": "Cont"}, "type": "arrivee",
                                "en_saison": 2026, "date": "2026-07-09", "date_type": "depuis"}, t["LUZI Maxime"]
    xefi = {"equipe": "XEFI", "nom_avant": "TotalEnergies", "mouvements": [{"section": "OUT", "cq_id": 1, "nom": "A B", "autre": {"nom": "Cofidis"}}]}
    cof = {"equipe": "Cofidis", "mouvements": [{"section": "IN", "cq_id": 1, "nom": "A B", "autre": {"nom": "TotalEnergies"}}]}
    assert [(x["de"]["nom"], x["vers"]["nom"]) for x in construire([xefi, cof], 2027)] == [("XEFI", "Cofidis")]
    ancien = {"equipe": "Cofidis", "mouvements": [{"section": "IN", "cq_id": 1, "nom": "A B", "autre": {"nom": "Ancien Nom"}}]}
    assert [x["de"]["nom"] for x in construire([xefi, ancien], 2027)] == ["XEFI"]
    assert not any(x["coureur"]["nom"] == "ANDRE GALLIS Alix" for x in t.values())          # « STAY or OUT ? » ignoré
    assert any(x["type"] == "retraite" and "vers" not in x for x in t.values())
    assert any(x["type"] == "transfert" and x["de"]["nom"] and x["vers"].get("code") for x in t.values())
    niv = {"2012": [{}, {}]}
    d = tempfile.mkdtemp()
    cqranking._ecrire_json(os.path.join(d, "n.json"), {"saisons": {"2012": [["Omega Pharma - Quick Step", "WT", "PRO"], ["Sky ProCycling", "WT", "PRO"]]}})
    niv = index_niveaux(os.path.join(d, "n.json"))
    shutil.rmtree(d)
    assert niveau_equipe(niv, 2012, ["Omega Pharma-Quickstep"]) == "WT" and niveau_equipe(niv, 2012, ["Sky Procycling"]) == "WT"
    assert niveau_equipe(niv, 2012, ["Omega Pharma"]) is None and niveau_equipe(niv, 2013, ["Sky ProCycling"]) is None
    # rider_id : date de naissance égale seulement
    index = {"luzi": [{"rider_id": "luzi-maxime-20070101", "name": "Maxime Luzi", "naissance": "2007-01-01"}]}
    assert rider_id("LUZI Maxime", "2007-01-01", index) == "luzi-maxime-20070101"
    assert rider_id("LUZI Maxime", "2007-01-02", index) is None and rider_id("LUZI Maxime", None, index) is None

    class Fausse(Session):
        def page(self, rel: str) -> Optional[str]:
            self.requetes += 1
            if rel == "start.asp":
                return "<a href=../gen/transfers.asp?year=2027>x</a>"
            if rel.startswith("transfers"):
                return page
            return "fiche" if rel.startswith("rider") else None

        def poster(self, rel: str, champs: Dict[str, str]) -> Optional[str]:
            self.requetes += 1
            return page if champs["listCountries"] == "16" else ""

    d = tempfile.mkdtemp()
    lire = cqranking.lire_fiche
    cqranking.lire_fiche = lambda p: ({"nom": "x", "naissance": "2007-01-01"}, "jour", "")
    try:
        cqranking._ecrire_json(os.path.join(d, "riders-2026.json"), {"riders": {"luzi-maxime-20070101": {"name": "Maxime Luzi", "birth_date": "2007-01-01"}}})
        quand = datetime.datetime(2026, 12, 23, tzinfo=datetime.timezone.utc)
        doc = mettre_a_jour(d, sess=Fausse(d), maintenant=quand)
        assert doc and doc["saison"] == 2027 and doc["fiches_restantes"] == 0 and doc["equipes_arretees"] == ["St Michel - Preference Home - Auber 93"]
        assert [x["coureur"].get("rider_id") for x in doc["transferts"] if x["coureur"]["nom"] == "LUZI Maxime"] == ["luzi-maxime-20070101"]
        s = Fausse(d)
        assert mettre_a_jour(d, sess=s, maintenant=quand + datetime.timedelta(hours=1)) == doc and s.requetes == 0
    finally:
        cqranking.lire_fiche = lire
        shutil.rmtree(d)
    print("transferts_cq : essais OK")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--data", default=os.path.join(ICI, "data"))
    ap.add_argument("--budget-min", type=float, default=5.0)
    ap.add_argument("--max-requetes", type=int, default=0)
    ap.add_argument("--niveaux", action="store_true")
    ap.add_argument("--depuis", type=int, default=2002)
    ap.add_argument("--test", action="store_true")
    a = ap.parse_args()
    if a.test:
        _tests()
        return 0
    sess = Session(a.data, budget_min=a.budget_min, max_pages=a.max_requetes)
    if a.niveaux:
        return 0 if niveaux(a.depuis, sess) else 1
    return 0 if mettre_a_jour(a.data, sess=sess) else 1


if __name__ == "__main__":
    sys.exit(main())
