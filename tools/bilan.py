#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Bilan quotidien des collectes en UNE commande, sortie de quelques lignes (décision du propriétaire, 25/12/2026 : un minimum de tokens).

    python tools/bilan.py [--heures 25]     # lecture seule, `gh` requis ; code 0 = rien d'anormal, 1 = au moins une anomalie
    python tools/bilan.py --sans-echecs     # bilan.yml : les échecs de workflow sont déjà annoncés par le serveur (alertes de panne)
    python tools/bilan.py --test            # sans réseau

Quatre dépôts : échecs non repris par un passage réussi du même workflow, battement arrêté, passage en file depuis plus de 2 h ; soirées de coupe
et jours de championnat non terminés ; archives et sources ; serveur de notifications. Ce qui ne peut pas être lu est signalé, jamais supposé bon."""
import base64
import datetime as dt
import json
import os
import subprocess
import sys
import urllib.request

DEPOTS = ["courses-cyclistes", "courses-cyclistes-archives", "coupes-europe", "donnees-football"]
SOURCES = ["clics", "cqranking", "cyclingranking", "mdc", "museo", "thesports"]
SANTE = "https://football-notifs.omniscore.workers.dev/sante"
ECHECS = ("failure", "timed_out", "startup_failure")
date = lambda s: dt.datetime.fromisoformat(s.replace("Z", "+00:00"))


def gh(chemin):
    r = subprocess.run(["gh", "api", chemin], capture_output=True, text=True, timeout=60)
    if r.returncode:
        raise RuntimeError(f"{chemin.split('?')[0]} illisible")
    return json.loads(r.stdout)


def fichier(depot, chemin, ref="main"):
    d = gh(f"repos/camelbaggy/{depot}/contents/{chemin}?ref={ref}")
    return json.loads(base64.b64decode(d["content"]))


def passages(depot, depuis):
    out, page = [], 1
    while True:
        lot = gh(f"repos/camelbaggy/{depot}/actions/runs?branch=main&created=%3E%3D{depuis:%Y-%m-%dT%H:%M:%SZ}&per_page=100&page={page}")["workflow_runs"]
        out += lot
        if len(lot) < 100:
            return out
        page += 1


def analyser(depot, runs, maintenant, echecs=True):
    """(anomalies, nombre d'échecs repris)."""
    ano, repris = [], 0
    for r in runs:
        if r["path"].startswith(".github/workflows/bilan.yml"):   # son propre échec d'hier n'est pas une panne d'aujourd'hui
            continue
        if r["conclusion"] in ECHECS:
            if any(x["workflow_id"] == r["workflow_id"] and x["conclusion"] == "success" and x["created_at"] > r["created_at"] for x in runs):
                repris += 1
            elif echecs:
                ano.append(f"{depot} : échec non repris « {r['name']} » {r['created_at'][5:16]} (run {r['id']})")
        elif r["status"] in ("queued", "waiting", "pending", "requested") and maintenant - date(r["created_at"]) > dt.timedelta(hours=2):
            ano.append(f"{depot} : « {r['name']} » en file depuis plus de 2 h (run {r['id']})")
    if not any(r["path"].startswith(".github/workflows/battement.yml") and r["status"] != "completed" for r in runs):
        ano.append(f"{depot} : aucun battement en cours")
    return ano, repris


def etats(soirees, champ, second, cn, maintenant):
    """Soirées et jours restés incomplets : la veille n'est exigée qu'après 6 h UTC pour les coupes, l'avant-veille pour les championnats."""
    ano = []
    for n in (1, 2, 3):
        j = (maintenant - dt.timedelta(days=n)).date().isoformat()
        e = (soirees or {}).get(j)
        if e and e.get("statut") != "aucun_match" and not (e.get("statut") == "complet" and e.get("notifie")):
            ano.append(f"coupes d'Europe : soirée du {j} {e.get('statut')}, notifie={e.get('notifie')}")
        if n > 1:
            for nom, d in (("championnats", champ), ("secondaires", second), ("coupes nationales", cn)):
                e = (d or {}).get(j)
                if e and e.get("statut") == "partiel":
                    ano.append(f"{nom} : {j} encore partiel")
    return ano


def bilan(heures, echecs=True):
    maintenant = dt.datetime.now(dt.timezone.utc)
    ano, notes = [], []

    def essai(f, *a):
        try:
            return f(*a)
        except Exception as e:  # noqa: BLE001 : une lecture impossible est une anomalie, pas un arrêt
            ano.append(f"non vérifié : {str(e)[:120] or type(e).__name__}")
            return None

    total = repris = 0
    for d in DEPOTS:
        runs = essai(passages, d, maintenant - dt.timedelta(hours=heures))
        if runs is not None:
            a, r = analyser(d, runs, maintenant, echecs)
            ano += a
            total, repris = total + len(runs), repris + r
    notes.append(f"{total} passages, {repris} échec(s) repris seul(s)")
    foot = [essai(fichier, "coupes-europe", "etat_soirees.json")] + [essai(fichier, "donnees-football", f"etat_{x}.json")
                                                                      for x in ("championnats", "secondaires", "coupes_nationales")]
    ano += etats(*foot, maintenant)
    for s in SOURCES:
        e = essai(fichier, "courses-cyclistes-archives", f"data/archives/sources/{s}/etat.json", "sources")
        if e is not None and not e.get("termine"):
            ano.append(f"archives : source {s} non terminée")
    idx = essai(fichier, "courses-cyclistes-archives", "data/archives/index.json")
    if idx is not None:
        saisons = idx.get("seasons") or idx.get("saisons") or []
        inc = [str(s.get("season") or s.get("saison")) for s in saisons if not s.get("complete")]
        if inc or not saisons:
            ano.append("archives : saisons incomplètes " + (", ".join(inc) or "(liste vide)"))
        notes.append(f"{len(saisons)} saisons d'archives")

    def sante():
        with urllib.request.urlopen(urllib.request.Request(SANTE, headers={"User-Agent": "courses-cyclistes bilan"}), timeout=20) as r:
            return json.load(r)
    s = essai(sante)
    if s is not None:
        x = s.get("derniere_execution") or {}
        if not s.get("ok") or x.get("erreurs") or maintenant.timestamp() * 1000 - (x.get("t") or 0) > 900000:
            ano.append(f"serveur de notifications : {x.get('erreurs')} erreur(s), dernière exécution {x.get('t')}")
        dec = s.get("declencheur") or {}
        ko = [k for k, v in (dec.get("depots") or {}).items() if v.get("erreur") or v.get("etat") != "actif"]
        if not dec.get("configure") or ko:
            ano.append("surveillance des battements : " + (", ".join(ko) or "jeton absent"))
    print(("RIEN D'ANORMAL" if not ano else f"{len(ano)} ANOMALIE(S)") + " · " + " · ".join(notes))
    for a in ano[:15]:
        print("- " + a)
        if os.environ.get("GITHUB_ACTIONS"):
            print("::error::" + a)
    return 1 if ano else 0


def _test():
    m = dt.datetime(2026, 12, 25, 6, 15, tzinfo=dt.timezone.utc)
    r = lambda i, w, c, h, s="completed", p="x.yml": {"id": i, "workflow_id": w, "name": f"W{w}", "conclusion": c, "status": s,
                                                       "created_at": f"2026-12-25T{h:02d}:00:00Z", "path": ".github/workflows/" + p}
    bat = r(9, 9, None, 5, "in_progress", "battement.yml")
    assert analyser("d", [bat, r(1, 1, "failure", 1), r(2, 1, "success", 2)], m) == ([], 1)
    a, _ = analyser("d", [bat, r(1, 1, "success", 1), r(2, 1, "timed_out", 2), r(3, 2, "cancelled", 2)], m)
    assert len(a) == 1 and "run 2" in a[0]
    assert analyser("d", [bat, r(1, 1, "failure", 1)], m, False) == ([], 0)
    assert analyser("d", [bat, r(1, 5, "failure", 1, p="bilan.yml")], m) == ([], 0)
    assert "aucun battement" in analyser("d", [r(9, 9, "success", 5, p="battement.yml")], m)[0][0]
    assert "en file" in analyser("d", [bat, r(4, 3, None, 3, "queued")], m)[0][0]
    ok, ko = {"statut": "complet", "notifie": True}, {"statut": "partiel"}
    assert etats({"2026-12-24": ok, "2026-12-23": {"statut": "aucun_match"}}, {"2026-12-24": ko}, {}, None, m) == []
    assert len(etats({"2026-12-24": {"statut": "complet", "notifie": False}}, {"2026-12-23": ko}, {}, {}, m)) == 2
    print("[OK] bilan.py : tests locaux réussis")


if __name__ == "__main__":
    if "--test" in sys.argv:
        _test()
    else:
        sys.exit(bilan(int(sys.argv[sys.argv.index("--heures") + 1]) if "--heures" in sys.argv else 25, "--sans-echecs" not in sys.argv))
