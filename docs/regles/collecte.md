# Modules, fichiers publiés, collecte de la saison

> Règles détaillées, sorties de `CLAUDE.md` (sommaire et règles prioritaires). Un renvoi « § X » ou « ci-dessus / ci-dessous » peut désigner un autre fichier de `docs/regles/`.

## Architecture

```
run_pipeline.py ── collector.py ─┬ uci.py        source principale : DataRide (résultats, classes, saisons)
                                 ├ selection.py  courses suivies (classe, FDJ, France, Français top 10)
                                 ├ lnc.py        FDJ United Series (ex-Coupe de France)
                                 ├ aso.py        enrichissement ASO (bonifs, équipes, parcours, récits)
                                 ├ directvelo.py récits des courses françaises (Crawl-delay 10 s)
                                 ├ cyclingnews.py récits (RSS, ~3 jours de profondeur)
                                 ├ cyclingnews_archives.py archives de résultats 1999-2008 (Wayback Machine) -> ARCHIVES_DIR/sources/cyclingnews/ (à écrire : étude faite, `docs/recherche/cyclingnews_archives_collecte.md`)
                                 ├ wikipedia_cal.py calendrier à venir (Wikipédia EN + FR « UCI ProSeries {année} »…, fusionnés) + LNC
                                 ├ encyclopedie.py entités de l'encyclopédie (coureurs, équipes-saisons, courses, saisons, pays, recherche) -> ARCHIVES_DIR/entites/
                                 ├ wikidata.py   Wikidata + Commons (QID coureurs, lignées d'équipes, images sous licence) -> ARCHIVES_DIR/entites/wikidata/ (cache)
                                 ├ historique.py palmarès (vainqueur + podium) de toute l'histoire des épreuves suivies, depuis Wikidata -> ARCHIVES_DIR/entites/historique/ (cache)
                                 ├ museo.py      Museo del Ciclismo : classements avant 2009 (courses suivies), fiches coureurs (naissance, équipes) -> ARCHIVES_DIR/sources/museo/ (étape 1)
                                 ├ cqranking.py  CQ Ranking : résultats UCI 1999-2008 (places à points) + fiches coureurs (naissance, ID UCI) -> ARCHIVES_DIR/sources/cqranking/ (étape 1)
                                 ├ cyclingranking.py CyclingRanking : séries de courses et calendriers annuels 1869-2008 (étoiles par édition, codes CdM / SPP / CDC, vainqueur) -> ARCHIVES_DIR/sources/cyclingranking/ (étape 1 : collecteur seul)
                                 ├ mdc.py        Mémoire du Cyclisme : palmarès et classements (courses françaises, disparues, amateurs) -> ARCHIVES_DIR/sources/mdc/ (étape 1 : collecteur seul)
                                 ├ clics.py      Clics sur le cyclisme : fiches de coureurs (naissance, équipe de chaque saison, résultats bruts) -> ARCHIVES_DIR/sources/clics/ (étape 1 : collecteur seul)
                                 ├ thesports.py  the-sports.org : classements complets avant 2009 (courses route hommes, étapes) -> ARCHIVES_DIR/sources/thesports/ (étape 1 : collecteur seul)
                                 ├ riders.py     fiches coureurs (palmarès de la saison, 3 meilleurs résultats par points UCI)
                                 ├ uci_ranking.py classement UCI (pages iframe publiques DataRide, une fois par jour ; moments et instantanés historiques, E1c)
                                 └ agents_flash.py dossier factuel → Gemini rédacteur → contrôleur, repli
                 └ publication.py (après commit / push : page vérifiée, puis notify.py -> ntfy ; alertes d'échec)
run_pipeline.py --archive 2011-2025 ── collector.run_archive (lancé depuis le dépôt d'archives : rotation calendrier -> archives, puis saisons passées -> ARCHIVES_DIR, voir ci-dessous)
netutil.py : HTTP poli commun (coupure d'un hôte après 2 adresses de suite en échec réseau / 5xx, sauf DataRide et collecteurs longs `SANS_COUPURE` ; pause par hôte, UA honnête, abandon d'un hôte sur 403/429/challenge (un 503 n'est un défi qu'avec « Just a moment » / challenge-platform : sinon erreur passagère retentée ; `hote_bloque(url)` permet aux collecteurs d'arrêter net un passage) ; option `attendre_429=True` : attend le `Retry-After` puis reprend, pour les limites par IP partagée de Wikimedia)
index.html : page unique (CSS + JS inline)
```

Fichiers publiés (`data/`, écrits uniquement par le pipeline ; schéma : `docs/SPEC.md` §4) : `seasons.json`
(`current`, `available`), `index-<année>.json` par saison (`index.json` = saison courante), `races/<id>.json`
(`uci-<CompetitionId>`, communs à toutes les saisons, champ `season`), `riders-<année>.json`, `ranking.json`,
`state.json` (interne). Tout fichier n'est réécrit que si son contenu change (hors horodatage) : pas de commit vide.

- **Championnats et JO, une course par épreuve hommes élite** (`uci.get_courses`, `collector.collecter_championnat`, classes CC / CM / WC / OG / JO / CN) : DataRide réunit dans une compétition toutes les
  épreuves ; seules les « Men Elite » (`CategoryCode`, à défaut `RaceName` explicite) sont gardées, jamais femmes / espoirs / juniors / relais mixte. Course en ligne = `uci-<cid>`, contre-la-montre =
  `uci-<cid>-clm` (compétition consacrée au seul chrono : `uci-<cid>`). Noms français stables (« Championnats du monde · contre-la-montre ») avec `source_name` pour les récits ; clés d'édition internationales
  réunies par `alias_courses.json` sous un suffixe d'organisme (`|UCI`, `|CIO`, `|UEC`, `|CAC`, `|ACC`, `|OCC`, `|PAM`) : **tout nouveau pays hôte demande deux lignes d'alias**. Reprise unique
  (`_champ_v` < `CHAMP_VERSION`) dans `run_archive`, saisons complètes comprises, et dans `run()`.
- **Contre-la-montre par équipes : la victoire est à l'ÉQUIPE** (`uci.podium_ttt` / `vainqueur_ttt`) : lignes de l'équipe = la ligne classée et les suivantes sans rang au MÊME temps ; libellé unique, sinon pas de vainqueur (jamais deviné).
  `winner` = `{name, equipe: true}` sans identifiant (nationalité seulement pour « France »). Aucun coureur n'en tire victoire, podium ni top 10 (`riders.py`, `riders.REGLE`) ; la victoire compte pour l'équipe-saison (`encyclopedie.py`).
  Fiches déjà écrites corrigées localement par `corriger_dossier`.
- **Étapes annulées et corrections** (`uci.corriger_fiche`) : les faux coureurs « Race / Stage Cancelled » sont retirés (étape `cancelled: true`), et `corrections_etapes.json` (manuel, source obligatoire) donne
  les prologues numérotés « Stage 1 » et les contre-la-montre typés « road » ; appliqué aussi aux fiches déjà écrites, sans réseau.
- **Classement de fin de saison du Calendrier** (`data/ranking-<S>.json`) : `data/ranking.json` porte la saison UCI du jour (2027 dès mi-octobre 2026) ; sans autre fichier, la saison S terminée mais encore au Calendrier perdrait ses `code_uci` d'équipe (donc lignée, logo, pays Wikidata). `collector.classements_fin_calendrier` (appelée par `write_season_indexes`, jamais bloquante, lecture injectable pour les tests) écrit `ranking-<S>.json` (`uci_ranking.get_ranking(season_year=S)`, même source que les archives) pour toute saison du Calendrier dont la saison UCI est terminée (`uci.season_bounds`) et qui n'est pas celle de `ranking.json` ; fichier immuable une fois écrit avec des `team_code` (plus aucune requête) ; `encyclopedie.lister_sources` le préfère à `ranking.json` (champ `season` égal) ; `lire_classement_fin_saison` (archivage) le réutilise sans requête ; `retirer_saisons_archivees` le supprime à la rotation. `write_riders_files` (appelée APRÈS `classements_fin_calendrier`) l'utilise pour le rang UCI de `riders-<S>.json` à la place du classement du jour (saison suivante), y compris pour une saison passée déjà écrite avec un autre classement (recalculée une fois : la date du classement est notée dans `riders-<S>.json.ranking`).
- **Source facultative en panne = rien d'effacé** : LNC injoignable ou illisible = bloc `fdj_united_series` précédent gardé avec sa date (`collector.fdj_conserve`) ; courses à venir d'une source en panne ou muette (LNC, Wikipédia EN / FR) reprises du passage précédent (`wikipedia_cal.garder_precedentes`, à venir seulement, sans doublon) ; classement UCI absent ou tronqué (< 80 % des lignes) = précédent gardé.
- **Calendrier par jour** (`jours-<année>.json`, année civile ; `data/` et `<année>/jours.json` des archives ; `collector.construire_jours`, schéma `docs/SPEC.md` §4.6).
- `data/races/<id>.json` sont conservés d'un passage à l'autre ; seules les courses nouvelles, en cours, terminées
  depuis ≤ 3 jours ou incomplètes sont recollectées. `data/state.json` : étapes déjà notifiées (`<race_id>:<n|F>`),
  décisions « Français dans le top 10 » des .1/.2 étrangères (mémorisées, sondées une seule fois).
- Budget de temps (`--budget-min`, 40 min par défaut) : au-delà, la collecte s'arrête proprement (courses les plus
  récentes traitées d'abord) et reprend au passage suivant. Le premier rattrapage d'une saison prend ~3 passages.
- Saison : bornes officielles UCI (`uci.season_bounds` / `season_for`). Intersaison (nouvelle saison commencée sans
  course WT / Pro / FDJ courue, novembre-janvier) : la saison précédente reste `current`, la nouvelle est aussi
  collectée et proposée dans le Calendrier. Courses à venir réparties par saison. Aucune action au changement d'année.
- Gemini seulement pour les étapes des 3 derniers jours ET (`agents_flash.merite_ia`, décision 6A) les courses WorldTour ou avec un Français dans le top 10 de l'étape / du général final ; repli déterministe pour l'historique. Pas de push pour
  un rattrapage (nouveautés de plus de 2 jours).
