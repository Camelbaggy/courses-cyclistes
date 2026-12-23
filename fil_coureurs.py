#!/usr/bin/env python3
"""Fil de la page Coureurs : data/fil_coureurs.json, calcul DÉTERMINISTE sur les courses publiées (data/races/), rien n'est inventé.

- `francais` : les Français classés dans les 20 premiers (étape, course d'un jour, classement final) sur 7 jours, meilleurs résultats
  d'abord (points UCI, puis rang). Sans résultat français depuis 7 jours (hors saison) : les 7 jours qui se terminent au dernier.
- `forme` : somme des points UCI publiés sur les résultats des 30 jours qui se terminent à la même date (étapes, courses d'un jour et
  classements finaux) ; 20 premiers, et les 20 premiers Français.
- `saison` : victoires (étapes et courses d'un jour), généraux gagnés et podiums de la saison en cours (définitions de riders.py).
Réécrit seulement si le contenu change. `python fil_coureurs.py [--data data]`, `--test` (sans réseau).
"""
import argparse
import datetime
import os
import sys
from typing import Any, Dict, List, Optional

import netutil
import riders
import uci

ICI = os.path.dirname(os.path.abspath(__file__))
FICHIER = "fil_coureurs.json"
JOURS_FRANCAIS, JOURS_FORME, RANG_MAX, TOP = 7, 30, 20, 20
RESULTATS_PAR_COUREUR = 3
METHODE_FORME = "Somme des points UCI des résultats publiés sur les 30 jours (étapes, courses d'un jour, classements finaux)."


def resultats(courses: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Toutes les lignes individuelles classées : {rider_id, date, course_id, course, etape?, classement, rang, points?}."""
    out = []
    for c in courses:
        etapes = riders._etapes(c)
        lignes = []
        for s in etapes:
            if not uci.est_ttt(s):
                lignes.append((s.get("date") or c.get("start_date"), s.get("number"), "stage", riders._classement_course(c, s)))
        if c.get("status") == "finished":
            fin = riders._classements_finaux(c)
            date_fin = (etapes[-1].get("date") if etapes else None) or c.get("end_date")
            lignes += [(date_fin, None, cle, fin.get(cle) or []) for cle, _ in riders.FINAUX]
        for date, numero, classement, rangs in lignes:
            for r in rangs:
                if not (date and r.get("rider_id") and isinstance(r.get("rank"), int)) or r.get("status"):
                    continue
                x = {"rider_id": r["rider_id"], "date": date, "course_id": c.get("id"), "course": c.get("name"),
                     "classement": classement, "rang": r["rank"]}
                if numero is not None:
                    x["etape"] = numero
                if r.get("uci_points"):
                    x["points"] = r["uci_points"]
                out.append(x)
    return out


def _fiches(courses: List[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """Identité de chaque coureur : celle de sa course la plus récente."""
    out: Dict[str, Dict[str, Any]] = {}
    for c in sorted(courses, key=lambda c: (c.get("start_date") or "", c.get("id") or "")):
        for rid, ref in (c.get("riders") or {}).items():
            f = out.setdefault(rid, {"rider_id": rid})
            for src, dst in (("name", "nom"), ("nationality", "nat"), ("flag", "flag"), ("team", "equipe")):
                if ref.get(src):
                    f[dst] = ref[src]
            if ref.get("is_french"):
                f["fr"] = True
    return out


def _fenetre(au: datetime.date, jours: int) -> str:
    return (au - datetime.timedelta(days=jours - 1)).isoformat()


def construire(courses: List[Dict[str, Any]], saison: int, aujourdhui: datetime.date) -> Dict[str, Any]:
    fiches = _fiches(courses)
    tous = [x for x in resultats(courses) if x["date"] <= aujourdhui.isoformat()]
    francais = [x for x in tous if x["rang"] <= RANG_MAX and fiches.get(x["rider_id"], {}).get("fr")]
    au, hors = aujourdhui, False
    if francais and max(x["date"] for x in francais) < _fenetre(aujourdhui, JOURS_FRANCAIS):
        au, hors = datetime.date.fromisoformat(max(x["date"] for x in francais)), True
    haut = au.isoformat()

    def meilleur(x: Dict[str, Any]) -> tuple:
        return (-(x.get("points") or 0), x["rang"], x["date"], x["course_id"] or "")

    du = _fenetre(au, JOURS_FRANCAIS)
    par: Dict[str, List[Dict[str, Any]]] = {}
    for x in francais:
        if du <= x["date"] <= haut:
            par.setdefault(x["rider_id"], []).append(x)
    liste_fr = []
    for rid, lst in sorted(par.items(), key=lambda kv: (meilleur(min(kv[1], key=meilleur))[:2], netutil.normalize(fiches[kv[0]].get("nom") or ""))):
        lst.sort(key=meilleur)
        liste_fr.append(dict(fiches[rid], resultats=[{k: v for k, v in x.items() if k != "rider_id"} for x in lst[:RESULTATS_PAR_COUREUR]]))

    du_forme = _fenetre(au, JOURS_FORME)
    points: Dict[str, float] = {}
    jours: Dict[str, set] = {}
    for x in tous:
        if du_forme <= x["date"] <= haut and x.get("points"):
            points[x["rider_id"]] = points.get(x["rider_id"], 0) + x["points"]
            jours.setdefault(x["rider_id"], set()).add((x["course_id"], x.get("etape")))
    ordre = sorted(points, key=lambda r: (-points[r], netutil.normalize(fiches.get(r, {}).get("nom") or ""), r))

    def forme(ids: List[str]) -> List[Dict[str, Any]]:
        return [dict(fiches.get(r) or {"rider_id": r}, points=round(points[r], 2), resultats=len(jours[r])) for r in ids[:TOP]]

    agreg = riders._agreger([c for c in courses if c.get("season") == saison])
    lignes = []
    for rid, f in agreg.items():
        s = f["stats"]
        if s["wins"] or s["gc_wins"] or s["podiums"]:
            lignes.append(dict(fiches.get(rid) or {"rider_id": rid}, victoires=s["wins"], generaux=s["gc_wins"], podiums=s["podiums"]))
    lignes.sort(key=lambda x: (-(x["victoires"] + x["generaux"]), -x["podiums"], netutil.normalize(x.get("nom") or ""), x["rider_id"]))
    return {"source": "UCI", "methode_forme": METHODE_FORME,
            "francais": {"du": du, "au": haut, "hors_saison": hors, "coureurs": liste_fr},
            "forme": {"du": du_forme, "au": haut, "coureurs": forme(ordre),
                      "francais": forme([r for r in ordre if fiches.get(r, {}).get("fr")])},
            "saison": {"saison": saison, "coureurs": lignes[:TOP], "francais": [x for x in lignes if x.get("fr")][:TOP]}}


def ecrire(data: str, aujourdhui: Optional[datetime.date] = None) -> bool:
    """data/fil_coureurs.json ; faux si inchangé ou sans course (le fichier précédent est gardé)."""
    import collector                        # tardif : collector charge beaucoup de modules
    courses = riders.charger_courses(os.path.join(data, "races"))
    if not courses:
        return False
    saison = (collector._load(os.path.join(data, "seasons.json"), {}) or {}).get("current") or max(c.get("season") or 0 for c in courses)
    doc = construire(courses, saison, aujourdhui or datetime.date.today())
    doc["maj"] = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return collector._dump_if_changed(os.path.join(data, FICHIER), doc, ignore=("maj",))


def _tests() -> None:
    def course(cid: str, date: str, lignes: List[tuple], saison: int = 2026) -> Dict[str, Any]:
        refs = {r: {"name": r.title(), "nationality": "FRA" if r.startswith("fr") else "BEL", "is_french": r.startswith("fr"), "team": "T"}
                for r, _, _ in lignes}
        return {"id": cid, "name": cid, "season": saison, "status": "finished", "race_type": "one_day", "start_date": date,
                "end_date": date, "riders": refs, "stages": [{"number": None, "date": date, "type": "road",
                "results": {"stage": [{"rank": k, "rider_id": r, "uci_points": p, "status": None} for r, k, p in lignes]}}]}

    courses = [course("a", "2026-10-01", [("be", 1, 100), ("fr-un", 2, 80), ("fr-loin", 30, 1)]),
               course("b", "2026-10-12", [("fr-deux", 1, 125), ("fr-un", 3, 60)]),
               course("vieux", "2026-08-01", [("fr-un", 1, 500)])]
    d = construire(courses, 2026, datetime.date(2026, 12, 23))
    assert d["francais"]["hors_saison"] and (d["francais"]["du"], d["francais"]["au"]) == ("2026-10-06", "2026-10-12")
    assert [c["rider_id"] for c in d["francais"]["coureurs"]] == ["fr-deux", "fr-un"]
    assert d["francais"]["coureurs"][1]["resultats"] == [{"date": "2026-10-12", "course_id": "b", "course": "b", "classement": "stage", "rang": 3, "points": 60}]
    assert [(c["rider_id"], c["points"]) for c in d["forme"]["coureurs"]] == [("fr-un", 140), ("fr-deux", 125), ("be", 100), ("fr-loin", 1)]
    assert d["saison"]["coureurs"][0]["rider_id"] == "fr-un" and d["saison"]["coureurs"][0]["victoires"] == 1
    assert d["saison"]["coureurs"][0]["podiums"] == 3 and all(c.get("fr") for c in d["saison"]["francais"])
    vif = construire(courses, 2026, datetime.date(2026, 10, 14))
    assert not vif["francais"]["hors_saison"] and vif["francais"]["au"] == "2026-10-14"
    print("fil_coureurs : essais OK")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--data", default=os.path.join(ICI, "data"))
    ap.add_argument("--test", action="store_true")
    a = ap.parse_args()
    if a.test:
        _tests()
        return 0
    print("[FIL] %s" % ("écrit" if ecrire(a.data) else "inchangé"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
