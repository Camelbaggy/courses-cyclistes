# Commandes, essais, workflows, battement, notification

> Règles détaillées, sorties de `CLAUDE.md` (sommaire et règles prioritaires). Un renvoi « § X » ou « ci-dessus / ci-dessous » peut désigner un autre fichier de `docs/regles/`.

## Commandes

Python 3 bibliothèque standard uniquement ; la CI tourne en **Python 3.11** (pas de syntaxe 3.12+).

```bash
python run_pipeline.py --no-notify                    # saison en cours, sans push
python run_pipeline.py --notifier                     # après commit + push : page publique vérifiée puis push ntfy (--alerte CAUSE : alerte d'échec)
python tools/lancer_tests.py                          # TOUS les essais sans réseau + contrôle des workflows (CI : tests.yml)
python run_pipeline.py --season 2026 --only Roubaix   # une course
python tools/inspect_data.py data                     # résumé lisible des données produites
python uci.py && python selection.py && python wikipedia_cal.py && python agents_flash.py --test && python riders.py --test   # tests locaux (assert)
python evenements.py --test                             # data/evenements.json : alertes de l'appli (docs/SPEC.md §4.7)
AI_BUDGET_SECONDS=0 python tools/essais/essai_ia.py   # dossier, repli, notification sur tools/fixtures_ia
python tools/apercu.py <dossier> [--data tools/fixtures/data] [--sombre]   # captures 390 px (Playwright), dossier obligatoire
ARCHIVES_DIR=/tmp/arch python run_pipeline.py --archive 2023 --max-races 5  # mode archives (sans ARCHIVES_DIR : data/archives/, à supprimer ensuite)
python collector.py --test                            # tests locaux de compact_race (sans réseau)
python encyclopedie.py --test                         # tests locaux des fichiers entites/ (sans réseau)
python wikidata.py --test                             # tests locaux Wikidata / Commons (réponses simulées)
python historique.py --test                           # tests locaux de l'historique (palmarès Wikidata, réponses simulées)
python thesports.py --test                            # tests locaux de la collecte the-sports.org (pages réelles enregistrées, sans réseau)
python fil_coureurs.py --test                        # data/fil_coureurs.json (page Coureurs ; SPEC §4.8), recalculé à chaque passage
python transferts_cq.py --test                       # transferts et niveaux d'équipe par saison (CQ Ranking, SPEC §4.9) ; réel : --data <copie> ; --niveaux chaque nouvelle saison
python aso.py --test                                 # parcours ASO des courses à venir (data/parcours/, SPEC §4.10) et horaires
python clics.py --test                       # tests locaux de la collecte Clics sur le cyclisme (pages réelles enregistrées, sans réseau ; collecte : `--sortie <dossier> --budget-min N`, `--max-requetes N` borne un essai)
python thesports.py --sortie <dossier> --avant 2009 --courses paris-roubaix --budget-min 30   # collecte the-sports.org : éditions puis fiches coureurs (réseau, 2,2 s / page, reprenable ; --max-requetes N borne un essai)
python run_pipeline.py --historique --budget-min 300  # cache entites/historique/ SEUL (ARCHIVES_DIR) ; séries de series_historiques.json
python historique.py --verifier-series docs/recherche/historique_series_candidats.json <ARCHIVES_DIR> --sortie <dossier>   # preuve des séries (réseau)
python run_pipeline.py --wikidata --budget-min 300    # cache Wikidata (ARCHIVES_DIR/entites/wikidata/ SEUL) ; --entites reconstruit entites/ à la main
python -m py_compile *.py tools/*/*.py                # contrôle statique
python tools/pcmmod.py --saisons 2011-2027          # table des maillots PCM Mod -> maillots/pcmmod/ (réseau, 1 page / 2 s, accord des administrateurs)
python tools/maillots.py "<Maillots cyclistes>" <entites/equipes/2025.json> --courses <entites/courses/index.json>   # maillots WorldDB -> maillots/ (Pillow, outil manuel)
```

`AI_BUDGET_SECONDS=0` ou pas de `GEMINI_API_KEY` : résumés de repli déterministes. Attention : `python riders.py`
sans `--test` écrit un fichier dans `data/` (à supprimer, `data/` n'est écrit que par le pipeline).

### Tester sur de vraies données

Le conteneur de développement n'a pas accès aux sources ; GitHub Actions oui. Sur une branche `ccr-*` :
- commit contenant `[essai:<nom>]` → `tools/essais/essai_<nom>.py` (workflow `essais.yml`, sans commit) ;
- commit contenant `[pipeline]` → pipeline complet, données **committées sur la branche**
  (`pipeline_branche.yml` ; options `[avec-ia]`, `[saison:2026]`, `[max:N]`) ; puis `git pull` et
  `tools/inspect_data.py` / `tools/apercu.py --data data` en local.
Pour tester le collecteur complet sans committer de données : `[essai:collecte]` (travaille sur une copie de `data/`).
Lire les logs avec les outils GitHub MCP. `update.yml` (horaire, 13 h–22 h UTC + 6 h 41) commit `data/` sur `main` (`veille_update.yml`, horaire à :52, le relance si aucun passage n'a démarré depuis 50 min entre 13 h et 23 h UTC, depuis 60 min entre 4 h et 13 h UTC les jours de course en Océanie / Asie / Moyen-Orient (`.github/scripts/course_lointaine.py`, mémoire `data/calendrier_lointain.json`), sinon depuis 3 h entre 7 h et 9 h UTC ; rien si un passage est en file ou en cours) :
une branche de travail se retrouve vite derrière `main` ; ne pas committer `data/` à la main sur `main`. Une PR
fusionnée ne doit pas être réutilisée : repartir de `origin/main` et ouvrir une nouvelle PR.
**Battement** : GitHub saute la plupart des crons (mais jamais les `workflow_dispatch`), donc `battement.yml` (dispatch seul, job de ~330 min qui se relance lui-même, groupe `battement`) exécute toutes les 10 min `.github/scripts/veille_update.sh` (règles de relance d'`update.yml`) ; `veille_update.yml` (cron) n'est plus que le secours (même script) et relance `battement.yml` s'il n'est ni en file ni en cours. Tests : `bash tools/test_veille.sh` (faux `gh`, surcharges `HEURE_UTC` / `MAINTENANT` / `JOUR` / `DATA_DIR`, et `publier.sh` sur un dépôt distant local).
**Notification** (`publication.py`, `--test`) : `update.yml` = collecte -> `.github/scripts/publier.sh` (commit + push, 5 essais) -> `run_pipeline.py --notifier` (la page publique sert `data/index.json` et les fiches à jour : sondage 20 s, 10 min au plus ; puis ntfy, UNE notification par passage : lien `#course/<id>/<étape>` ; plusieurs étapes = notification groupée ; étape `notified` seulement après envoi réussi, sinon elle reste dans `state.json.attente` et est retentée ; plus de 2 jours = pas de push ; anti-doublon relu sur le topic) -> `publier.sh --etat-seul`. Tout échec (jamais une annulation) : alerte ntfy unique par cause et par jour (`data/etat_alertes.json`).
Claude peut fusionner lui-même ses PR (outils GitHub MCP) une fois le travail vérifié (contrôles locaux, essais
ou logs CI concluants), sans attendre de validation.
Déléguer à des agents Sonnet (outil Agent, `model: "sonnet"`) les tâches opérationnelles (lecture de logs, essais,
contrôles), l'écriture de code et la rédaction de fichiers ; garder la conception et la vérification finale.
