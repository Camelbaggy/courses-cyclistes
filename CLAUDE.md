# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Projet

Dashboard mobile des courses cyclistes sur route, hommes élite, centré sur les coureurs français : collecte des
résultats officiels → résumés IA → `data/` (JSON) → page statique GitHub Pages → push ntfy après chaque étape ou
course. Contrat détaillé (schéma JSON, interfaces des modules, règles de sélection) : `docs/SPEC.md`. Recherches et
sondes sur les sources : `docs/recherche/`. Tout est en français : interface, logs, messages de commit, commentaires.

**Règle cardinale : zéro hallucination.** Classements, temps, écarts, dossards, nationalités, parcours viennent des
sources. Seules valeurs dérivées (écarts recalculés, meilleur Français, maillots, mouvements au général) : calculs
déterministes. Un champ absent reste `null` / vide. Les résumés ne décrivent un scénario (échappée, sprint, chute…)
que si un récit d'article le rapporte ; un contrôle déterministe l'impose (`agents_flash.check_numbers`).

## Mode d'emploi de cette documentation

Ce fichier est chargé au début de CHAQUE conversation : il ne contient que l'essentiel. Le détail (décisions du propriétaire, accords, règles,
pièges mesurés) est dans `docs/regles/`, un fichier par sujet.
- **Avant de modifier un sujet, lire EN ENTIER son fichier `docs/regles/`** (tableau ci-dessous). Ne pas tout charger « au cas où ».
- **Toute nouvelle règle, décision ou piège s'écrit dans le fichier du sujet**, jamais ici, sauf une règle valable partout (une ou deux
  lignes). Limite : moins de 200 lignes et 15 Ko. Nouveau sujet = nouveau fichier + une ligne du tableau.
- Un renvoi « `CLAUDE.md` § X » (code, docs, autres dépôts) désigne la section X, à chercher par `grep -rn "X" docs/regles/`.

| Avant de toucher à… | Lire |
|---|---|
| Commandes, essais réels sur branche `ccr-*`, `update.yml`, battement, veille, notification | `docs/regles/commandes.md` |
| Modules de collecte, `data/`, championnats, chrono par équipes, étapes annulées, classement de fin de saison, Gemini, `evenements.py` | `docs/regles/collecte.md` |
| Dépôt d'archives, rotation calendrier -> archives, formats de temps, éditions, carrières, alias | `docs/regles/archives.md` |
| `encyclopedie.py`, `wikidata.py`, `historique.py`, `uci_ranking.py`, `pays.py`, saison sportive | `docs/regles/encyclopedie.md` |
| UCI DataRide, ASO, DirectVélo, Cyclingnews RSS, Wikipédia, PCS / FirstCycling, `corrections_coureurs.json` | `docs/regles/sources.md` |
| the-sports, Museo, CQ Ranking, Mémoire du Cyclisme, Cyclingnews (archives), Clics, CyclingRanking | `docs/regles/sources_avant_2009.md` |
| Toute modification d'`index.html` : feuilles, retour, favoris, actualisation, routeur, pages, crédits | `docs/regles/interface.md` |
| Apparence et composants, fiches coureur, épreuve, édition, équipe, transferts | `docs/regles/design_fiches.md` |
| Maillots (`maillots/`, WorldDB, PCM Mod) | `docs/regles/maillots.md` |
| Schéma d'un fichier JSON, interface d'un module, règles de sélection | `docs/SPEC.md` |

Point de reprise (état, à vérifier) : `docs/AVANCEMENT.md`. Études des sources : `docs/recherche/`.

## Règles valables partout

- **Python** : bibliothèque standard seulement, compatible 3.11. **Page** : `index.html` seul, sans dépendance ni étape de build, thème sombre
  seul ; toute donnée insérée passe par `esc()` ; aucune couleur en dur (jetons CSS) ; mobile 390 px d'abord.
- **`data/` n'est écrit que par le pipeline** : ne jamais le committer à la main sur `main`. Les saisons passées et l'encyclopédie (`entites/`)
  sont dans `Camelbaggy/courses-cyclistes-archives`, dont les workflows prennent le code de `main` d'ici : fusionner ici avant de relancer là-bas.
- **Rien de deviné** : rapprochement de coureur, d'équipe ou de course sur preuve, UN seul candidat, sinon rien ; alias et corrections manuels
  seulement avec source et validation du propriétaire. Pays et drapeaux de l'époque, jamais convertis.
- **Source en panne = rien d'effacé** ; une panne réseau n'est jamais mémorisée comme une absence.
- **Accords de source** : respecter la politesse prévue (robots.txt, User-Agent honnête, pause) et le crédit ; jamais de contournement de
  protection ni d'API privée. PCS et FirstCycling : voie autorisée seulement, aucun HTML brut republié. Textures de maillots : jamais dans un
  dépôt public.
- **Règles d'écran (23/12/2026), prioritaires** : ni explication ni crédit sur les pages ; tous les crédits dans `htmlSources()` (seule exception :
  auteur et licence sous les photos et logos Commons). « Étape 2 : le même visage » prime aussi sur les descriptions plus anciennes.
- **Miroirs Python / JS à garder alignés** : `cleEdition` / `collector.cle_edition`, `categorieClasse` / `selection.categorie_classe`, `normIdx` /
  `netutil.normalize`, `slugEquipe` / `netutil.slugify`, `podiumTTT` / `uci.podium_ttt`, `nomAffiche` / `netutil.nom_affiche`,
  `DRAPEAUX_HIST` / `pays_historiques.json`.
- **Page** : tout nouveau cache va dans `ACTU_CACHES` ; tout `replaceState` repasse `history.state` ; menu, feuilles et gestes viennent du socle
  `../coupes-europe/commun/v1/` (dépôt `Camelbaggy/coupes-europe`), à modifier là-bas.

## Façon de travailler

- Claude peut fusionner lui-même ses PR une fois le travail vérifié (contrôles locaux, essais ou logs CI concluants), sans attendre de
  validation. Une PR fusionnée ne doit pas être réutilisée : repartir de `origin/main` et ouvrir une nouvelle PR.
- Déléguer à des agents Sonnet (outil Agent, `model: "sonnet"`) les tâches opérationnelles (lecture de logs, essais, contrôles), l'écriture de
  code et la rédaction de fichiers ; garder la conception et la vérification finale.

## Commandes essentielles

```bash
python tools/lancer_tests.py                          # TOUS les essais sans réseau + contrôle des workflows (avant chaque commit de code)
python run_pipeline.py --no-notify                    # saison en cours, sans notification
python run_pipeline.py --season 2026 --only Roubaix   # une course
python tools/inspect_data.py data                     # résumé lisible des données produites
python tools/apercu.py <dossier> --data tools/fixtures/data [--socle <coupes-europe>/commun/v1]   # captures et contrôles d'écran (Playwright)
python <module>.py --test                             # essais d'un module
```

`AI_BUDGET_SECONDS=0` ou pas de `GEMINI_API_KEY` = résumés déterministes. Les autres commandes : `docs/regles/commandes.md`.
