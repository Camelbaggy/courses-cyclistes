# Encyclopédie : entités, Wikidata, classements UCI, historique, pays disparus

> Règles détaillées, sorties de `CLAUDE.md` (sommaire et règles prioritaires). Un renvoi « § X » ou « ci-dessus / ci-dessous » peut désigner un autre fichier de `docs/regles/`.

## Encyclopédie (extrait de § Architecture)

- **Saison sportive de l'encyclopédie = ANNÉE CIVILE de la date de la course** (décision du propriétaire, 18/11/2026), pas la saison UCI (mi-octobre : DataRide range
  Giro di Lombardia 16/10/2010 dans l'archive 2011 ; 0 à 10 courses par saison, ~50 au total ; aussi au Calendrier : `data/index-2027.json` contient des courses d'octobre 2026).
  `collector.annee_course(race, défaut)` (année de `start_date`, à défaut `end_date` ; sans date ou à plus d'un an du dossier : saison du dossier) est la règle unique,
  utilisée par `encyclopedie.lister_sources` (dates lues dans `<année>/index.json` et `data/index-<année>.json`, sans ouvrir les fiches ; `entrantes` / `sortantes` par saison,
  `rapport["courses_reportees"]`), `construire_editions` (`editions.json`) et `construire_carrieres` (`_reports_saison` / `_appliquer_reports` : stats et résultats des seules
  courses reportées retirés du dossier d'origine et ajoutés à l'année de la date). Le STOCKAGE ne change pas (dossiers d'archive par saison UCI, `data/`, collecte, rotation).
  `riders.json`, `ranking.json` (rang UCI de fin de saison, `code_uci` des équipes) et `state.json` restent associés à la saison UCI de leur dossier : le rang d'une saison sportive
  est celui du dossier du même numéro ; une saison sans dossier (seulement des courses reportées, ex. 2009 = courses d'octobre-novembre 2009 de l'archive 2010) n'a ni rang ni
  `riders.json`. Un index de Calendrier dont toutes les courses datent d'une autre année ne crée pas de saison (jeu fictif : plus de saison 2027 dans `entites/`). La cohérence avec
  `riders.json` (statistiques par saison UCI) n'est pas contrôlée pour les saisons touchées par un report (`coherence["saisons_reportees"]`). Courses réelles 2010-2011 : 10 courses
  déplacées de 2011 vers 2010 (Lombardia, Chrono des Nations, Japan Cup, Tour of Hainan…), 10 de 2010 vers 2009. `index.html` : `saisonCourse(c)` = même règle (année de la date si
  `c.season` à ±1) pour fil d'Ariane, navigation d'éditions, participants / équipes-saisons / maillots et contexte `ctxPage` des liens coureur ; `noterChemin` ne mémorise qu'un indice
  (`archIndices` : année de la date, puis +1) car le dossier d'une édition reportée n'est pas son année ; la page Courses reste découpée par fichiers (saison UCI).
- **Encyclopédie, socle de données (E1a, `encyclopedie.py`, `docs/PLAN_ENCYCLOPEDIE.md`)** : `collector.write_archives_index`
  (donc chaque passage d'archives.yml, qui a les archives ET le `data/` du dépôt principal) appelle `write_entites` ->
  `encyclopedie.construire(ARCHIVES_DIR, DATA_DIR)` (échec journalisé, jamais bloquant). Lit TOUTES les saisons (archives +
  Calendrier), course par course (~120 Mo de mémoire, ~8 s pour 2019-2027), applique `alias_coureurs.json` / `alias_courses.json` et
  écrit `ARCHIVES_DIR/entites/` (`_dump_if_changed`, ordre déterministe, fichiers devenus inutiles supprimés) :
  `coureurs/<lettre>.json`, `equipes/<année>.json` + `equipes/index.json`, `courses/<lettre>.json`, `saisons/<année>.json`,
  `pays.json`, `recherche/<lettre>.json`, `index.json` (schéma : `docs/SPEC.md` §4.5). Points à préserver : statistiques par saison
  recalculées avec `riders._agreger` course par course (mêmes définitions que `riders.json`, qui peut être en retard sur les fiches après
  une révision des temps : `rapport["coherence"]`) ; équipe-saison = `<slug du libellé>-<année>` (casse / accents / ponctuation fusionnés) ;
  sélection nationale = libellé égal au nom d'un pays (`PAYS_NOMS`) ET tous ses coureurs de la saison de ce pays (`_est_nationale`) ;
  équipe principale d'un coureur = équipe de marque aux plus nombreux jours de course ; grands tours = clés d'édition EXACTES
  (`GRANDS_TOURS`, `CLASSES_GRAND_TOUR`), jamais de motif flou ; `code_uci` d'une équipe-saison = `TeamCode` unique des coureurs classés de la saison au même libellé (slug), plusieurs codes : absent + anomalie `code_uci_multiple`. Tests :
  `python encyclopedie.py --test` ; génération manuelle : `python encyclopedie.py <archives_dir> <data_dir> [--sortie DIR]` (jamais dans un
  dépôt de données hors workflow). Le jeu fictif `tools/fixtures/data/archives/entites/` est produit par `generer_archives.py`.
- **Encyclopédie, Wikidata (E1b, `wikidata.py`)** : `uci_ranking._normaliser` conserve `team_code` ; `run_archive` relit UNE FOIS le classement de fin
  de chaque saison `complete` dont `ranking.json` n'a aucune clé `team_code` (`collector.relire_classement`, ranking.json seul réécrit, riders.json
  intact, `team_code_relu` dans state.json, log `[ARCHIVES] <année> : classement relu (codes d'équipe)`, budget respecté).
  `python run_pipeline.py --wikidata --budget-min N` (workflow DÉDIÉ du dépôt d'archives, ~300 min au premier remplissage puis hebdomadaire) lance
  `wikidata.run_wikidata` : équipes (≤ 50 % du budget), lignées, puis coureurs du plus notable au moins notable ; n'écrit QUE
  `ARCHIVES_DIR/entites/wikidata/` (`coureurs`, `equipes`, `lignees`, `images`, `libelles` .json, cache écrit tous les 200 coureurs et à chaque lot
  d'équipes : un timeout ne perd rien, reprise immédiate) et n'appelle PAS `write_entites` (`--entites` le fait à la main ; sinon c'est le passage
  nocturne d'archives.yml qui reconstruit `entites/` en lisant le cache). 1 requête/s par hôte (wikidata.org, commons.wikimedia.org), 1 recherche par
  coureur + `wbgetentities` / Commons par lots de 50, pas de `maxlag`, abandon de l'hôte sur 403/429 (`HoteAbandonne`, cache conservé). Règles de
  rapprochement (strictes, voir la docstring) : coureur = UN SEUL candidat vérifié (date de naissance P569 à précision jour ÉGALE + nom concordant (`nom_concorde`, règle v2 = `REGLE_COUREURS` 2 : translittération ß/ø/æ/ł… avant normalisation, jetons inclus dans un sens ou dans l'autre, le plus petit ≥ 2 jetons, jamais un simple ajout Jr / Sr / II… ; les entrées `null` de règle plus ancienne sont re-tentées aussitôt, `besoin_coureur`)
  + occupation cycliste P106 = Q2309784 ou sous-classe P279), sans date de naissance jamais rapproché ; équipe-saison = code P1998 daté contenant la
  saison + nom P1448 daté ou élément saison de l'année concordant + un seul parent ; sinon `null` (re-tenté après 60 jours ; correspondances
  re-vérifiées après 180 jours) ou `alias_equipes.json` (manuel, `{"id équipe-saison": "QID"}` ; 85 entrées validées par le propriétaire le 18/11/2026 : 45 équipes 2012-2014 sans code UCI (classement WorldTour de ces saisons limité aux WorldTeams) rattachées par continuité d'effectif avec la saison voisine (≥ 5 coureurs et ≥ 50 % communs), Cofidis 2012-2026 (code COF non daté dans Wikidata), Groupama-FDJ (WorldTeam GFC et continentale CGF sous le même libellé UCI 2019-2026), Movistar 2015-2016, équipes 2026 dont Wikidata n'a pas encore le code). **Changement de nom en cours de saison** : une équipe-saison sans lignée dont la sœur `_soeur_renommee` (même saison, même effectif : critère `renommee`) en a une la reprend (`encyclopedie._heriter_lignees_renommees`, `lignee_par: "renommee"`, ex. Bora-Hansgrohe -> Red Bull-Bora 2024). Coureurs : `alias_coureurs_wikidata.json` (manuel, `{rider_id: {qid, source, date, note}}`) seulement pour une erreur AVÉRÉE de Wikidata (ex. Cepeda : naissance décalée d'un jour, UCI + 2e source), validée par le propriétaire ; `appliquer_alias_coureurs` exige encore occupation cycliste + nom concordant, `preuve: "alias"`, la naissance Wikidata reste en cache. Image : licence Commons lisible obligatoire. **Identifiants externes** (`docs/recherche/wikidata_identifiants_externes.md`, `IDS_EXTERNES`) : `ids` (CQ P1541, the-sports P4391, MDC P4516, UCI P11020, PCS, FirstCycling, Cycling Archives, CycleBase ; jamais P2709) est extrait des claims déjà lus dans `coureurs.json` ET `historique/coureurs.json`, reprise `REGLE_IDS` (`regle_ids`, relecture des seules claims, rattachement intact) ; `run_ids_inverse` (après les coureurs, même budget) cherche les ids CQ / the-sports de `sources/` absents de tout `ids` (`ids_inverse.json`, `statut` ok / a_verifier / ambigu : seul `ok` est exploitable, `a_verifier` jamais sans validation humaine ; `encyclopedie.py` ne les lit pas encore). Essai réel : `[essai:wikidata_ids_integration]`.
  **Précisions du 1er passage réel** : le cache coureurs garde `naissance` (P569, AAAA-MM-JJ ; les anciennes entrées sans ce champ restent valides) ;
  équipes : filtre des classes P31 féminines (women / féminin / femmes), puis désambiguïsation « développement / réserve / U23 / continental »
  seulement si exactement un parent de premier niveau (WorldTeam / ProTeam) reste, sinon `ambigu` ; `preuve` = `code+nom` (+ `detail` lisible) ou
  `code+periode` (plus faible : UN SEUL parent porte le code sur une période à borne explicite, nom non concordant ; jamais utilisée si plusieurs
  parents `code+nom` restent) ; `regle` = `REGLE_EQUIPES` (3) dans chaque entrée : TOUTE entrée (rattachée ou `null`) sans `regle` ou de version plus ancienne est
  re-vérifiée au passage suivant, sans attendre 180 / 60 jours (`besoin_equipe` ; incrémenter `REGLE_EQUIPES` quand les règles changent ; v3 : filtre des classes
  féminines appliqué aux 634 entrées du 1er passage, ex. Cofidis -> « Cofidis Women Team » à tort ; un parent féminin n'est jamais retenu, même seul candidat) ; journal `[WIKIDATA] en cours : X/Y coureurs, Z requêtes, T min`
  toutes les 5 min + synthèse avec requêtes/min ; licences sans lien (« Public domain ») conservées (`licence` sans `licence_url`).
  `encyclopedie.construire` lit le cache (champ `wikidata` des coureurs, `lignee` des équipes-saisons, `equipes/lignees.json`, entrées de recherche
  `t: "l"`). Jeu fictif : `tools/fixtures/generer_archives.py` (`entites/wikidata/`). Non testé en réel : voir PLAN_ENCYCLOPEDIE (E1b).
- **Encyclopédie, historique du classement UCI (E1c, `uci_ranking` + `collector.collecter_classements`)** : `run_archive` appelle, APRÈS la collecte
  des courses et avec le budget restant (pas avec `--only`), `collecter_classements(saisons demandées + saisons du Calendrier `data/seasons.json`)`, de
  la plus récente à la plus ancienne. Par saison : `uci_ranking.contexte_classement` (World Ranking, à défaut « WorldTour Ranking » groupe 3 : saisons
  anciennes), `list_moments` (`GetRankingMoments`, entrée « Most Recent » Id 0 ignorée, moments postérieurs à aujourd'hui écartés), puis
  `choisir_instantanes` (fonction PURE : dernier moment de chaque mois civil FINI + premier moment STRICTEMENT postérieur à la fin de chaque course
  WorldTour, `selection.categorie_classe == "WT"` ; dimanche -> mardi suivant, mardi -> mardi d'après ; raisons « fin de mois » / « après <course> »).
  Liste des courses : `<année>/index.json` d'archive COMPLET, sinon `data/index-<année>.json`, sinon DataRide. Stockage
  `ARCHIVES_DIR/entites/classements/<année>/<AAAA-MM-JJ>.json` = `{date, nom, moment_id, raisons, lignes: [[rang, rider_id, points, team_code]]}` (500 premières
  lignes + tous les FRA au-delà ; `rider_id` = `uci_ranking.rider_key`, null sans date de naissance) + `index.json` `[{date, raisons, fichier}]` (liste des
  fichiers présents ; seul lui suit les raisons si elles changent) + `etat.json` `{complet: true}` (saison close depuis > 7 j, liste des courses d'archive
  ou DataRide, ou > 30 j via le Calendrier, tout écrit : plus AUCUNE requête). **Réserve de budget** : `run_archive(..., budget_classements_min=8)` (`--budget-classements`, défaut 8) arrête la collecte des courses à `budget - 8 min` et laisse ce temps à `collecter_classements`, appelé même quand des courses restent à collecter (sans effet si budget 0 ou <= réserve ; rien à faire = rien ne change). **Un instantané écrit n'est jamais relu ni réécrit** (instantanés récents
  d'abord, budget vérifié avant chaque lecture, reprise au passage suivant). Journal `[CLASSEMENT] <année> : N instantanés écrits, M restants`. Une saison
  en cours coûte ~3 requêtes de cadrage + 4 par nouvel instantané ; le premier remplissage (~1 600 requêtes, ~12 Mo) s'étale sur plusieurs passages nocturnes
  (l'auto-relance d'archives.yml ne regarde que les saisons non `complete` : le cron nocturne termine l'historique). `encyclopedie.construire` lit ces
  fichiers (jamais ne les écrit) : champ `historique_uci` `[[date, rang]]` trié des coureurs (alias appliqués saison par saison) et `instantanes_uci` des
  `saisons/<année>.json`. Essai réseau : `[essai:classement_historique]` (forme exacte de `GetRankingMoments` à confirmer au premier passage réel).
- **Encyclopédie, historique des épreuves (`historique.py`, `series_historiques.json`)** : palmarès (vainqueur + podium) de toute l'histoire des séries suivies, depuis
  Wikidata seul. `series_historiques.json` (racine, versionné) `{clé d'édition: {"qid" (série), "preuve"}}` : une série n'y entre qu'avec la PREUVE (au moins 2 éditions
  2019-2025 dont le vainqueur Wikidata = notre vainqueur, par le cache `wikidata/coureurs.json` ou nom + P569 jour exacts) ; refus listés dans
  `series_historiques_refusees.json` ; `python historique.py --proposer <archives>` étend aux épreuves suivies (même preuve, deux candidates prouvées = « ambigu »).
  `run_pipeline.py --historique --budget-min N` (workflow du dépôt d'archives à ajouter à `wikidata.yml` : `git add data/archives/entites/historique/` en plus de `wikidata/`)
  n'écrit QUE `ARCHIVES_DIR/entites/historique/` (`editions/<lettre>.json`, `coureurs.json`, `pays.json`, `non_personnes.json`, `etat.json`), série par série, reprenable ;
  re-vérification après 180 jours ; HTTP 429 : attente du `Retry-After` puis reprise (`netutil.fetch_*(attendre_429=True)`, hôte jamais abandonné pour un 429), 403 : abandon.
  Règles (docs/recherche/historique_avant_2009.md §9) : P1346 + P2501 ; P1346 sans P2501 = vainqueur ; P1346 vers une équipe ignoré ; statuts `ok` / `non_attribue` (Q66666778) /
  `conflit` (plusieurs rang 1 ou P1346 ≠ P2321) / `inconnu`, JAMAIS tranchés (les deux valeurs gardées dans `detail`) ; championnat de France = élément P527 « course en ligne
  masculine » unique. `encyclopedie.construire` lit ce cache : `courses/*.json` gagne `historique`, `historique_info`, `records_historique` (années ABSENTES de nos éditions UCI
  seulement ; records UCI inchangés dans `records`), `coureurs/*.json` gagne `palmares_historique` (+ `_source: "wikidata"`), `coureurs_historiques/<NN>.json` (NN = 2 derniers chiffres du
  QID, entités légères `wd-<QID>`), recherche `t: "c", id: "wd-Q…"`. Schéma : `docs/SPEC.md` §4.5.
- **Pays disparus et codes pays des sources avant 2009** (`pays.py`, `pays_historiques.json`, décision du propriétaire du 18/11/2026) : codes ET drapeaux DE L'ÉPOQUE (URS, GDR, FRG, TCH, YUG, SCG, EUN, AHO, ZAI, BOH, VSO ; codes CIO / UCI d'époque ; EUN plutôt que CEI / CIS : seul code CIO attesté pour 1992), jamais convertis vers un pays actuel (`successeurs` = information seulement). Le fichier porte `pays` (nom français, période, successeurs, fichier Wikimedia Commons du drapeau, domaine public, vérifié par l'API Commons le 18/11/2026 ; `a_verifier` sinon), `codes_actuels_supplementaires` (codes CIO / UCI de pays existants absents de `netutil.FLAG_CODES` : IRI, INA, LBA, LAT, TTO…) et `sources.<source>.conversions` (code brut du site -> code canonique ; `identite` : un code brut déjà valide est accepté tel quel, sauf Mémoire du Cyclisme). `pays.pays_normalise(code_brut, source, annee=None)` : la conversion ne dépend que du code brut (RFA = FRG, ALL / GER = GER : la source a déjà choisi), seule exception documentée `jusqu_a` (TCH / Tch après 1992 : Tchèques étiquetés TCH par Museo et MDC, convertis en CZE par `apres`, décision du propriétaire du 18/11/2026) ; code inconnu = None, jamais deviné, compté par le collecteur. Les codes bruts restent dans les données (`pays_site`, `nat_site`) : `pays.pays_ligne(source, ligne, annee)` refait la normalisation à la lecture, sans réécrire les données. `pays.drapeau(code)` rend le code flagcdn (« fr ») ou `h-urs` (pays disparu) ; `index.html` `flag()` affiche `h-xxx` par `DRAPEAUX_HIST` (copie du JSON, vérifiée par `python pays.py --test`) avec `Special:FilePath/<fichier>?width=40` et le nom d'époque en info-bulle (échec de chargement : classe `noimg`, comme flagcdn) ; crédit : drapeaux dans le domaine public, aucun crédit requis. Intégration dans `encyclopedie.py` (nationalité des coureurs d'avant 2009) : à faire, hors de cette étape.
