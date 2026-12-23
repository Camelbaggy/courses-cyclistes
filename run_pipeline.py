#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Point d'entrée : collecte + résumés + écriture de data/.

La notification ntfy est une étape SÉPARÉE (`--notifier`), lancée après le commit et le push des données."""

import argparse
import datetime as dt
import sys

import collector
import evenements
import fil_coureurs
import netutil
import publication
import transferts_cq


def parse_saisons(txt: str) -> list:
    """« 2021-2025 », « 2023 », « 2021,2023 » ou un mélange (« 2016-2018,2021 ») -> [2025, 2024, ...] sans doublon."""
    annees = set()
    for morceau in txt.replace(" ", "").split(","):
        if not morceau:
            continue
        a, sep, b = morceau.partition("-")
        debut, fin = int(a), int(b) if sep else int(a)
        if fin < debut:
            debut, fin = fin, debut
        annees.update(range(debut, fin + 1))
    return sorted(annees, reverse=True)


def main() -> None:
    p = argparse.ArgumentParser(description="Dashboard des courses cyclistes : mise à jour des données")
    p.add_argument("--season", type=int, default=None, help="saison UCI (défaut : saison UCI en cours, déterminée par l'UCI)")
    p.add_argument("--today", default="", help="date de référence AAAA-MM-JJ (tests)")
    p.add_argument("--only", default="", help="ne traiter que les courses dont le nom contient ce texte")
    p.add_argument("--max-races", type=int, default=0, help="limite le nombre de courses traitées (tests)")
    p.add_argument("--save-raw", default="", help="dossier où sauvegarder les réponses brutes")
    p.add_argument("--budget-min", type=float, default=40,
                   help="durée max de collecte en minutes (0 = illimitée) ; la suite au passage suivant")
    p.add_argument("--budget-classements", type=float, default=8,
                   help="mode archives : minutes du --budget-min réservées à l'historique du classement UCI (la collecte des courses s'arrête avant)")
    p.add_argument("--archive", default="", metavar="SAISONS",
                   help="mode archives : saisons passées (« 2021-2025 », « 2023 », « 2021,2023 ») collectées dans "
                        "ARCHIVES_DIR (data/archives/ par défaut ; dépôt d'archives en production), sans notification ni Gemini ; --budget-min, --max-races et --only s'appliquent")
    p.add_argument("--wikidata", action="store_true",
                   help="alimente le cache Wikidata / Commons (ARCHIVES_DIR/entites/wikidata/ SEUL : n'écrit pas les entités ; --budget-min en minutes, "
                        "0 = illimité) ; workflow dédié du dépôt d'archives")
    p.add_argument("--historique", action="store_true",
                   help="alimente le cache de l'historique des épreuves (palmarès Wikidata : ARCHIVES_DIR/entites/historique/ SEUL ; séries de series_historiques.json ; "
                        "--budget-min en minutes, 0 = illimité) ; comme --wikidata, n'écrit pas les entités")
    p.add_argument("--entites", action="store_true",
                   help="reconstruit ARCHIVES_DIR/entites/ à la main (collector.write_entites, lit le cache Wikidata) ; normalement fait par le passage d'archives")
    p.add_argument("--no-notify", action="store_true", help="les nouveautés de ce passage ne seront jamais notifiées")
    p.add_argument("--notifier", action="store_true",
                   help="après commit et push : attend que la page publique soit à jour puis envoie les étapes en attente "
                        "(code 2 : page non à jour, 3 : envoi ntfy en échec)")
    p.add_argument("--alerte", default="", choices=[""] + sorted(publication.CAUSES), metavar="CAUSE",
                   help="alerte ntfy d'échec, une par cause et par jour : " + ", ".join(sorted(publication.CAUSES)))
    a = p.parse_args()
    today = dt.date.fromisoformat(a.today) if a.today else dt.date.today()
    if a.alerte:
        publication.alerter(a.alerte, publication.url_passage(), today=today)
        return
    if a.notifier:
        code = publication.notifier(today=today)
        publication.ecrire_cause(code)
        if code:
            sys.exit(code)
        return
    netutil.set_raw_dir(a.save_raw or None)
    if a.wikidata or a.historique or a.entites:
        if a.wikidata:
            import wikidata
            wikidata.run_wikidata(a.budget_min)   # cache seul : jamais write_entites (évite les conflits de commit avec archives.yml)
        if a.historique:
            import historique
            historique.run_historique(a.budget_min)   # idem : cache entites/historique/ seul
        if a.entites:
            collector.write_entites()
        return
    if a.archive:
        collector.run_archive(parse_saisons(a.archive), today=today, budget_min=a.budget_min,
                              max_races=a.max_races, only=a.only, budget_classements_min=a.budget_classements)
        return   # jamais de notification en mode archives
    deja = publication.cles_en_attente() if a.no_notify else set()
    collector.run(a.season, today=today, only=a.only, max_races=a.max_races,
                  budget_min=a.budget_min)
    if a.no_notify:
        publication.ignorer_nouvelles(deja)
    if not (a.only or a.today):                  # fil de la page Coureurs et transferts (CQ Ranking) : jamais bloquants
        try:
            fil_coureurs.ecrire(collector.DATA_DIR)
        except Exception as e:  # noqa: BLE001
            print(f"[WARN] fil_coureurs.json non mis à jour : {e!r}")
        try:
            transferts_cq.mettre_a_jour(collector.DATA_DIR, budget_min=5)
        except Exception as e:  # noqa: BLE001
            print(f"[WARN] transferts non mis à jour : {e!r}")
    try:                                         # alertes de l'appli (data/evenements.json) : jamais bloquant
        evenements.ecrire(muet=a.no_notify)
    except Exception as e:
        print(f"[WARN] evenements.json non mis à jour : {e!r}")


if __name__ == "__main__":
    main()
