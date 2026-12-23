#!/usr/bin/env python3
"""Y a-t-il aujourd'hui une course en Océanie, en Asie ou au Moyen-Orient (arrivées entre 3 h et 9 h UTC) ?

    course_lointaine.py --memoriser [--data data]          après la collecte : écrit data/calendrier_lointain.json
    course_lointaine.py --jour AAAA-MM-JJ [--data data]    code 0 si oui, 1 sinon (veille_update.sh)

La mémoire est nécessaire : une course quitte `upcoming` le jour de son départ et n'entre dans `races` qu'avec ses
premiers résultats UCI."""

import argparse
import datetime as dt
import glob
import json
import os
import sys

PAYS = frozenset(
    "AUS NZL "                                                          # Océanie
    "CHN JPN KOR TPE HKG MAC THA MAS INA PHI SGP VIE CAM LAO BRU MGL "  # Asie orientale
    "IND SRI PAK KAZ UZB KGZ TJK TKM "                                  # Asie du Sud et centrale
    "UAE OMA QAT KSA BRN KUW IRI IRQ JOR LBN SYR ISR".split())          # Moyen-Orient
FICHIER = "calendrier_lointain.json"


def _lire(chemin):
    try:
        with open(chemin, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def courses(data_dir):
    """{(début, fin, pays, nom)} des courses lointaines connues (mémoire + index de saison)."""
    vues = set()
    lignes = list(_lire(os.path.join(data_dir, FICHIER)).get("courses") or [])
    for chemin in glob.glob(os.path.join(data_dir, "index*.json")):
        index = _lire(chemin)
        lignes += (index.get("upcoming") or []) + (index.get("races") or [])
    for c in lignes:
        debut = c.get("start_date")
        if c.get("country") in PAYS and debut:
            vues.add((debut, c.get("end_date") or debut, c["country"], c.get("name") or ""))
    return vues


def en_cours(data_dir, jour):
    return sorted(c for c in courses(data_dir) if c[0] <= jour <= c[1])


def memoriser(data_dir, jour):
    """Garde les courses lointaines pas encore finies ; n'écrit que si la liste change."""
    liste = [{"start_date": d, "end_date": f, "country": p, "name": n}
             for d, f, p, n in sorted(courses(data_dir)) if f >= jour]
    chemin = os.path.join(data_dir, FICHIER)
    if liste == (_lire(chemin).get("courses") or []):
        return False
    with open(chemin, "w", encoding="utf-8") as f:
        json.dump({"courses": liste}, f, ensure_ascii=False, separators=(",", ":"))
    return True


def _tests():
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        def index(upcoming, races=()):
            with open(os.path.join(d, "index-2027.json"), "w") as f:
                json.dump({"upcoming": upcoming, "races": list(races)}, f)
        tdu = {"name": "Tour Down Under", "country": "AUS", "start_date": "2027-01-19", "end_date": "2027-01-24"}
        fr = {"name": "Marseillaise", "country": "FRA", "start_date": "2027-01-31", "end_date": "2027-01-31"}
        index([tdu, fr])
        assert memoriser(d, "2027-01-18") and not memoriser(d, "2027-01-18")
        index([fr])                                        # le jour du départ, la course quitte « upcoming »
        assert en_cours(d, "2027-01-19") and en_cours(d, "2027-01-24")
        assert not en_cours(d, "2027-01-18") and not en_cours(d, "2027-01-25") and not en_cours(d, "2027-01-31")
        assert memoriser(d, "2027-01-25") and not courses(d)          # finie : oubliée
        index([], [{"name": "UAE Tour", "country": "UAE", "start_date": "2027-02-15", "end_date": None}])
        assert en_cours(d, "2027-02-15") and not en_cours(d, "2027-02-16")
    print("[OK] course_lointaine.py : essais réussis")


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--data", default="data")
    p.add_argument("--jour", default="")
    p.add_argument("--memoriser", action="store_true")
    p.add_argument("--test", action="store_true")
    a = p.parse_args()
    if a.test:
        _tests()
        return 0
    jour = a.jour or dt.datetime.now(dt.timezone.utc).date().isoformat()
    if a.memoriser:
        memoriser(a.data, jour)
        return 0
    trouvees = en_cours(a.data, jour)
    if trouvees:
        print("[VEILLE] course(s) lointaine(s) : " + ", ".join(f"{n} ({p})" for _, _, p, n in trouvees))
    return 0 if trouvees else 1


if __name__ == "__main__":
    sys.exit(main())
