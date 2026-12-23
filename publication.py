#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Notification APRÈS publication vérifiée, et alerte d'échec.

Chaîne du workflow update.yml : collecte (`run_pipeline.py`) -> commit + push (`.github/scripts/publier.sh`) ->
`run_pipeline.py --notifier` (la page publique sert les données à jour, puis push ntfy, puis étape marquée notifiée)
-> republication de l'état (`publier.sh --etat-seul`). `data/state.json` :
  notified : étapes notifiées (envoi RÉUSSI) ou définitivement sans push (rattrapage de plus de NOTIFY_DAYS jours) ;
  attente  : {"<race_id>:<étape>": {"race_id", "date"}} à envoyer (un échec est retenté au passage suivant).
Alerte d'échec : une par cause et par jour, mémorisée dans `data/etat_alertes.json` (fichier séparé : publiable même
quand la collecte ou le push a échoué).

Essais sans réseau : `python publication.py --test`.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

import agents_flash
import notify
import uci

DATA_DIR = "data"
NOTIFY_DAYS = 2        # au-delà : rattrapage, pas de push
PAS_S = 20             # sondage de la page publique
DELAI_MAX_S = 600
MAX_SEPAREES = 1       # au-delà : une seule notification groupée par passage
CAUSES = {"collecte": "collecte des résultats", "push": "enregistrement des données (push)",
          "page_non_a_jour": "page publique non à jour", "envoi": "envoi de la notification",
          "workflow": "préparation du passage"}
CODE_PAGE, CODE_ENVOI = 2, 3


def _lire(chemin, defaut=None):
    try:
        with open(chemin, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return defaut


def _ecrire(chemin, donnees) -> None:
    os.makedirs(os.path.dirname(chemin) or ".", exist_ok=True)
    with open(chemin, "w", encoding="utf-8") as f:
        json.dump(donnees, f, ensure_ascii=False, separators=(",", ":"))   # même format que le collecteur


def _date(txt):
    try:
        return dt.date.fromisoformat(txt[:10]) if txt else None
    except ValueError:
        return None


def _recente(date_iso, today) -> bool:
    d = _date(date_iso)
    return d is not None and (today - d).days <= NOTIFY_DAYS


# --------------------------------------------------------------------------- mise en attente (appelée par la collecte)

def noter_etapes(race: dict, notified: set, attente: dict, today: dt.date) -> int:
    """Étapes pas encore vues d'une course : récentes -> `attente`, anciennes -> `notified` (rattrapage sans push)."""
    n = 0
    for st in race.get("stages") or []:
        cle = f"{race['id']}:{uci.ref_etape(st)}"
        if cle in notified or cle in attente:
            continue
        if _recente(st.get("date"), today) and not st.get("cancelled"):
            attente[cle] = {"race_id": race["id"], "date": st.get("date")}
            n += 1
        else:
            notified.add(cle)
    return n


def ignorer_nouvelles(deja: set, data_dir: str = DATA_DIR) -> None:
    """`--no-notify` : les étapes mises en attente par CE passage sont considérées comme notifiées (jamais envoyées)."""
    chemin = os.path.join(data_dir, "state.json")
    etat = _lire(chemin, {})
    nouvelles = set(etat.get("attente") or {}) - deja
    if not nouvelles:
        return
    etat["notified"] = sorted(set(etat.get("notified") or []) | nouvelles)
    etat["attente"] = {k: v for k, v in etat["attente"].items() if k not in nouvelles}
    _ecrire(chemin, etat)
    print(f"[NOTIF] --no-notify : {len(nouvelles)} étape(s) marquée(s) sans push")


def cles_en_attente(data_dir: str = DATA_DIR) -> set:
    return set((_lire(os.path.join(data_dir, "state.json"), {}) or {}).get("attente") or {})


# --------------------------------------------------------------------------- page publique

def base_page(dashboard_url: str) -> str:
    """URL de la page, sans requête ni fragment ni « index.html », terminée par « / »."""
    if not dashboard_url:
        return ""
    p = urllib.parse.urlsplit(dashboard_url)
    chemin = p.path[:-len("index.html")] if p.path.endswith("index.html") else p.path
    return urllib.parse.urlunsplit((p.scheme, p.netloc, chemin.rstrip("/") + "/", "", ""))


def lien_course(dashboard_url: str, race: dict, st: dict) -> str:
    base = base_page(dashboard_url)
    if not base:
        return ""
    etape = "/" + uci.ref_etape(st) if race.get("race_type") == "stage_race" else ""
    return f"{base}#course/{race['id']}{etape}"


def fetch_http(url):
    req = urllib.request.Request(url, headers={"Cache-Control": "no-cache", "Pragma": "no-cache",
                                               "User-Agent": "courses-cyclistes-publication"})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return json.loads(r.read().decode("utf-8"))
    except (urllib.error.URLError, OSError, ValueError) as e:
        print(f"[PUBLICATION] lecture de la page impossible : {e}")
        return None


def lire_origin(chemin: str, branche: str = None):
    """Fichier tel que publié sur origin/<branche> (après git fetch), ou None."""
    branche = branche or os.environ.get("GITHUB_REF_NAME") or "main"
    try:
        subprocess.run(["git", "fetch", "-q", "origin", branche], check=True, timeout=120)
        sortie = subprocess.run(["git", "show", f"origin/{branche}:{chemin}"], check=True, capture_output=True,
                                timeout=60).stdout
        return json.loads(sortie.decode("utf-8"))
    except (subprocess.SubprocessError, OSError, ValueError) as e:
        print(f"[PUBLICATION] lecture de origin/{branche}:{chemin} impossible : {e}")
        return None


def a_jour(publie, local, champ: str) -> bool:
    """`publie` au moins aussi récent que `local` d'après l'horodatage `champ` (ISO UTC), sinon identique."""
    if not isinstance(publie, dict) or not isinstance(local, dict):
        return False
    if local.get(champ):
        return str(publie.get(champ) or "") >= str(local[champ])
    return publie == local


# --------------------------------------------------------------------------- notification

def _entrees(attente: dict, data_dir: str, today: dt.date) -> tuple:
    """(à envoyer, périmées). À envoyer : [{cle, race, idx, notif}] ; illisible ou sans vainqueur : reste en attente."""
    a_envoyer, perimees = [], []
    for cle, info in attente.items():
        if not _recente(info.get("date"), today):
            perimees.append(cle)
            continue
        race = _lire(os.path.join(data_dir, "races", f"{info.get('race_id')}.json"))
        idx = next((i for i, st in enumerate((race or {}).get("stages") or [])
                    if f"{race['id']}:{uci.ref_etape(st)}" == cle), None)
        notif = agents_flash.build_notification([(race, idx)]) if idx is not None else {"send": False}
        if not notif.get("send"):
            print(f"[NOTIF] {cle} : résultat pas encore exploitable, reste en attente")
            continue
        a_envoyer.append({"cle": cle, "race": race, "idx": idx, "notif": notif, "date": info.get("date") or ""})
    a_envoyer.sort(key=lambda e: (e["date"], e["cle"]))
    return a_envoyer, perimees


def _messages(entrees: list, dashboard_url: str) -> list:
    """[(clés, payload)] : une notification par étape, ou une seule groupée au-delà de MAX_SEPAREES."""
    def lien(e):
        return lien_course(dashboard_url, e["race"], e["race"]["stages"][e["idx"]])

    def charge(titre, message, liens):
        p = {"title": titre, "message": message, "tags": ["bike", "trophy"]}
        liens = [(lbl, u) for lbl, u in liens if u]
        if liens:
            p["click"] = liens[0][1]
            p["actions"] = [{"action": "view", "label": lbl, "url": u, "clear": True} for lbl, u in liens[:3]]
        return p

    if len(entrees) <= MAX_SEPAREES:
        return [([e["cle"]], charge(e["notif"]["title"], e["notif"]["message"], [("Voir la course", lien(e))]))
                for e in entrees]
    groupe = agents_flash.build_notification([(e["race"], e["idx"]) for e in entrees])
    return [([e["cle"] for e in entrees],
             charge(groupe["title"], groupe["message"], [(e["race"]["name"][:30], lien(e)) for e in entrees]))]


def notifier(today: dt.date = None, data_dir: str = DATA_DIR, dashboard_url: str = None, topic: str = None,
             origin=None, fetch=None, sleep=time.sleep, horloge=time.monotonic, envoyer=None, deja=None,
             pas_s: int = PAS_S, delai_max_s: int = DELAI_MAX_S) -> int:
    """Vérifie la publication puis envoie les étapes en attente. 0 = rien à faire ou tout envoyé,
    CODE_PAGE = page non à jour, CODE_ENVOI = envoi ntfy en échec (les étapes restantes restent en attente)."""
    today = today or dt.date.today()
    dashboard_url = notify.DASHBOARD_URL if dashboard_url is None else dashboard_url
    topic = notify.NTFY_TOPIC if topic is None else topic
    origin = origin or lire_origin
    fetch = fetch or fetch_http
    envoyer = envoyer or (lambda p: notify.publier(p, topic=topic))
    chemin_etat = os.path.join(data_dir, "state.json")
    etat = _lire(chemin_etat, {})
    attente = dict(etat.get("attente") or {})
    if not attente:
        print("[INFO] Aucun nouveau résultat à notifier.")
        return 0

    def marquer(cles):
        etat["notified"] = sorted(set(etat.get("notified") or []) | set(cles))
        for c in cles:
            attente.pop(c, None)
        etat["attente"] = dict(attente)
        _ecrire(chemin_etat, etat)

    entrees, perimees = _entrees(attente, data_dir, today)
    if perimees:
        print(f"[NOTIF] rattrapage de plus de {NOTIFY_DAYS} jours, pas de push : {', '.join(sorted(perimees))}")
        marquer(perimees)
    if not entrees:
        return 0

    # Fichiers à retrouver en ligne : (chemin, champ d'horodatage)
    fichiers = {"index.json": "generated_at"}
    fichiers.update({f"races/{e['race']['id']}.json": "updated_at" for e in entrees})
    local = {f: _lire(os.path.join(data_dir, f)) for f in fichiers}
    for f, champ in fichiers.items():
        if not a_jour(origin(f"data/{f}"), local[f], champ):
            print(f"[ERREUR] origin ne contient pas encore data/{f} : pas de push.")
            return CODE_PAGE

    en_retard = []
    if not dashboard_url:
        if topic:
            print("[ERREUR] DASHBOARD_URL absent : impossible de vérifier la page publique, pas de push.")
            return CODE_PAGE
        print("[WARN] DASHBOARD_URL absent (simulation) : vérification de la page ignorée.")
    else:
        base, manquants, debut = base_page(dashboard_url), dict(fichiers), horloge()
        while True:
            for f, champ in list(manquants.items()):
                if a_jour(fetch(f"{base}data/{f}?t={int(time.time() * 1000)}"), local[f], champ):
                    del manquants[f]
            print(f"[PUBLICATION] page publique : {len(fichiers) - len(manquants)}/{len(fichiers)} fichier(s) à jour")
            if not manquants or horloge() - debut + pas_s > delai_max_s:
                break
            sleep(pas_s)
        if manquants:
            print(f"[ERREUR] page non à jour après {delai_max_s // 60} min : {', '.join(sorted(manquants))}")
            en_retard = [e for e in entrees if "index.json" in manquants or f"races/{e['race']['id']}.json" in manquants]
            entrees = [e for e in entrees if e not in en_retard]

    code = CODE_PAGE if en_retard else 0
    vus = (deja or (lambda: notify.deja_publies(topic)))()
    for cles, payload in _messages(entrees, dashboard_url) if entrees else []:
        if (payload["title"], payload.get("click") or "") in vus:
            print(f"[NOTIF] déjà publiée sur le topic : {payload['title']}")
        elif not envoyer(payload):
            code = CODE_ENVOI
            continue
        marquer(cles)
    return code


# --------------------------------------------------------------------------- alerte d'échec

def alerter(cause: str, url_run: str = "", today: dt.date = None, data_dir: str = DATA_DIR, topic: str = None,
            envoyer=None, deja=None) -> int:
    """Alerte ntfy d'échec, une seule par cause et par jour. Renvoie toujours 0 : une alerte ne doit pas échouer."""
    today = today or dt.date.today()
    topic = notify.NTFY_TOPIC if topic is None else topic
    envoyer = envoyer or (lambda p: notify.publier(p, topic=topic))
    chemin = os.path.join(data_dir, "etat_alertes.json")
    etat = _lire(chemin, {})
    libelle = CAUSES.get(cause, cause)
    titre = f"Échec de mise à jour du cyclisme ({today:%d/%m}) : {libelle}"
    vus = (deja or (lambda: notify.deja_publies(topic)))()
    if etat.get(cause) == today.isoformat() or any(t == titre for t, _ in vus):
        print(f"[ALERTE] cause « {cause} » déjà signalée aujourd'hui.")
        return 0
    payload = {"title": titre, "priority": 4, "tags": ["rotating_light"],
               "message": f"Étape en cause : {libelle}\nLien du passage : {url_run or '(inconnu)'}"}
    if url_run:
        payload["click"] = url_run
    if envoyer(payload):
        etat[cause] = today.isoformat()
        _ecrire(chemin, etat)
    return 0


def url_passage() -> str:
    e = os.environ
    if e.get("GITHUB_SERVER_URL") and e.get("GITHUB_REPOSITORY") and e.get("GITHUB_RUN_ID"):
        return f"{e['GITHUB_SERVER_URL']}/{e['GITHUB_REPOSITORY']}/actions/runs/{e['GITHUB_RUN_ID']}"
    return ""


def ecrire_cause(code: int) -> None:
    """Sortie d'étape GitHub `cause=` pour l'alerte."""
    sortie = os.environ.get("GITHUB_OUTPUT")
    cause = {CODE_PAGE: "page_non_a_jour", CODE_ENVOI: "envoi"}.get(code)
    if sortie and cause:
        with open(sortie, "a", encoding="utf-8") as f:
            f.write(f"cause={cause}\n")


# --------------------------------------------------------------------------- essais

def _tests() -> None:
    import tempfile
    today = dt.date(2027, 1, 20)
    url = "https://x.github.io/courses/index.html?a=1#b"
    assert base_page(url) == base_page("https://x.github.io/courses") == "https://x.github.io/courses/"
    assert base_page("") == ""

    def course(rid, date="2027-01-19", etapes=True):
        ref = {"id": "a", "name": "Jean Essai", "is_french": True}
        st = {"number": 1 if etapes else None, "name": "Étape 1" if etapes else None, "date": date}
        return {"id": rid, "name": "Course " + rid, "race_type": "stage_race" if etapes else "one_day",
                "updated_at": "2027-01-20T05:00:00Z", "stages": [st], "riders": {"a": ref}}

    assert lien_course(url, course("uci-1"), course("uci-1")["stages"][0]) == "https://x.github.io/courses/#course/uci-1/1"
    un = course("uci-2", etapes=False)
    assert lien_course(url, un, un["stages"][0]) == "https://x.github.io/courses/#course/uci-2"

    notified, attente = {"uci-9:1"}, {}
    assert noter_etapes(course("uci-1"), notified, attente, today) == 1 and list(attente) == ["uci-1:1"]
    assert noter_etapes(course("uci-1"), notified, attente, today) == 0            # pas deux fois
    assert noter_etapes(course("uci-3", date="2027-01-10"), notified, attente, today) == 0 and "uci-3:1" in notified

    vrai = agents_flash.build_notification
    agents_flash.build_notification = lambda items: {"send": bool(items), "message": "m",
                                                     "title": " + ".join(r["name"] for r, _ in items)}
    try:
        with tempfile.TemporaryDirectory() as d:
            courses = [course("uci-1"), course("uci-2", etapes=False)]
            for r in courses:
                _ecrire(os.path.join(d, "races", r["id"] + ".json"), r)
            _ecrire(os.path.join(d, "index.json"), {"generated_at": "2027-01-20T05:00:00Z"})
            etat0 = {"notified": [], "attente": {"uci-1:1": {"race_id": "uci-1", "date": "2027-01-19"},
                                                 "uci-2:F": {"race_id": "uci-2", "date": "2027-01-19"},
                                                 "uci-8:1": {"race_id": "uci-8", "date": "2027-01-01"}}}
            etat = os.path.join(d, "state.json")
            origin = lambda f: _lire(os.path.join(d, f[len("data/"):]))
            en_ligne = lambda u: origin("data/" + u.split("courses/data/")[1].split("?")[0])
            temps = [0.0]
            commun = dict(today=today, data_dir=d, dashboard_url=url, topic="t", origin=origin, deja=set,
                          sleep=lambda s: temps.__setitem__(0, temps[0] + s), horloge=lambda: temps[0])
            envois = []

            # page jamais à jour : rien n'est envoyé, rien n'est marqué (sauf le périmé), 10 min de sondage
            _ecrire(etat, etat0)
            assert notifier(fetch=lambda u: None, envoyer=lambda p: envois.append(p) or True, **commun) == CODE_PAGE
            assert not envois and temps[0] == 600 and _lire(etat)["notified"] == ["uci-8:1"]
            assert set(_lire(etat)["attente"]) == {"uci-1:1", "uci-2:F"}
            # origin en retard : aucun sondage
            assert notifier(fetch=en_ligne, envoyer=lambda p: True, **dict(commun, origin=lambda f: None)) == CODE_PAGE
            # échec d'envoi : rien n'est marqué ; passage suivant : UNE notification groupée, puis plus rien
            assert notifier(fetch=en_ligne, envoyer=lambda p: False, **commun) == CODE_ENVOI
            assert set(_lire(etat)["attente"]) == {"uci-1:1", "uci-2:F"} and "uci-1:1" not in _lire(etat)["notified"]
            assert notifier(fetch=en_ligne, envoyer=lambda p: envois.append(p) or True, **commun) == 0
            assert len(envois) == 1 and envois[0]["click"].endswith("#course/uci-1/1") and len(envois[0]["actions"]) == 2
            assert not _lire(etat)["attente"] and {"uci-1:1", "uci-2:F"} <= set(_lire(etat)["notified"])
            envois.clear()
            assert notifier(fetch=en_ligne, envoyer=lambda p: envois.append(p) or True, **commun) == 0 and not envois
            # état non republié : le topic évite le doublon (une seule étape : lien vers la course)
            _ecrire(etat, dict(etat0, attente={"uci-1:1": etat0["attente"]["uci-1:1"]}))
            vus = {("Course uci-1", "https://x.github.io/courses/#course/uci-1/1")}
            assert notifier(fetch=en_ligne, envoyer=lambda p: envois.append(p) or True,
                            **dict(commun, deja=lambda: vus)) == 0 and not envois
            assert not _lire(etat)["attente"]
            # --no-notify : seules les nouveautés du passage sont écartées
            _ecrire(etat, etat0)
            ignorer_nouvelles({"uci-1:1"}, d)
            assert set(_lire(etat)["attente"]) == {"uci-1:1"}
            # au-delà de MAX_SEPAREES : une notification groupée, au plus 3 boutons
            e = [{"cle": str(i), "race": course(f"uci-{i}"), "idx": 0, "notif": {}} for i in range(6)]
            msgs = _messages(e, url)
            assert len(msgs) == 1 and len(msgs[0][0]) == 6 and len(msgs[0][1]["actions"]) == 3

            # alerte : une par cause et par jour, mémorisée seulement si partie
            envois.clear()
            al = dict(today=today, data_dir=d, topic="t", deja=set)
            alerter("push", "https://run", envoyer=lambda p: False, **al)
            alerter("push", "https://run", envoyer=lambda p: envois.append(p) or True, **al)
            alerter("push", "https://run", envoyer=lambda p: envois.append(p) or True, **al)
            assert len(envois) == 1 and envois[0]["priority"] == 4 and envois[0]["click"] == "https://run"
            alerter("envoi", envoyer=lambda p: envois.append(p) or True, **al)
            alerter("push", envoyer=lambda p: envois.append(p) or True, **dict(al, today=today + dt.timedelta(1)))
            assert len(envois) == 3
    finally:
        agents_flash.build_notification = vrai
    _tests_collecte()
    print("[OK] publication.py : essais réussis")


def _tests_collecte() -> None:
    """`collector.run` met les étapes récentes en attente (jamais « notified »), sources remplacées par des doublures."""
    import tempfile
    from unittest import mock
    import collector
    today = dt.date(2027, 1, 20)
    comp = {"competition_id": 1, "name": "Course", "uci_class": "2.UWT", "start_date": "2027-01-19", "end_date": "2027-01-24"}
    course = {"id": "uci-1", "name": "Course", "category": "WT", "race_type": "stage_race", "status": "ongoing",
              "start_date": "2027-01-19", "stages": [{"number": 1, "date": "2027-01-19"}, {"number": 0, "date": "2027-01-10"}],
              "riders": {}}
    ici = os.getcwd()
    with tempfile.TemporaryDirectory() as d, \
            mock.patch.object(collector.lnc, "get_fdj_united_series", return_value=None), \
            mock.patch.object(collector.uci, "season_for", return_value=2027), \
            mock.patch.object(collector.uci, "get_season_id", return_value=1), \
            mock.patch.object(collector.uci, "list_competitions", return_value=[comp]), \
            mock.patch.object(collector.selection, "select", return_value=[(comp, "WT", "classe")]), \
            mock.patch.object(collector.cyclingnews, "fetch_items", return_value=[]), \
            mock.patch.object(collector.wikipedia_cal, "list_upcoming", return_value=[]), \
            mock.patch.object(collector, "collect_race", side_effect=lambda *a: dict(course)):
        os.chdir(d)
        try:
            collector.run(2027, today=today, only="course")
            etat = _lire("data/state.json")
            assert set(etat["attente"]) == {"uci-1:1"} and etat["notified"] == ["uci-1:0"]
            collector.run(2027, today=today, only="course")               # passage relancé : rien de plus
            assert _lire("data/state.json")["attente"] == etat["attente"]
            assert _lire("data/index.json")["notification"]["send"] is False
        finally:
            os.chdir(ici)


def main() -> int:
    p = argparse.ArgumentParser(description="Notification après publication et alerte d'échec")
    p.add_argument("--test", action="store_true")
    a = p.parse_args()
    if a.test:
        _tests()
    return 0


if __name__ == "__main__":
    sys.exit(main())
