# Dépôt d'archives, rotation, éditions et carrières

> Règles détaillées, sorties de `CLAUDE.md` (sommaire et règles prioritaires). Un renvoi « § X » ou « ci-dessus / ci-dessous » peut désigner un autre fichier de `docs/regles/`.

## Archives (extrait de § Architecture)

- **Archives** (dépôt dédié **Camelbaggy/courses-cyclistes-archives**, public, GitHub Pages sur main / racine,
  `https://camelbaggy.github.io/courses-cyclistes-archives/data/archives/` ; `docs/PLAN_ARCHIVES.md`, `docs/SPEC.md` §4.4).
  Les archives (saisons passées) ne sont plus dans ce dépôt (`data/archives/` n'existe plus ici, hors le jeu fictif
  `tools/fixtures/data/archives/`). Ce dépôt garde tout le **code** et la doc ; l'autre ne contient que des données
  générées (son CLAUDE.md le rappelle). `run_pipeline.py --archive SAISONS` (`collector.run_archive`) collecte les saisons
  passées de la plus récente à la plus ancienne, sans ASO, récits ni Gemini (résumés de repli), pas de notification, pause
  de 2 s sur DataRide. Fichiers compactés (`compact_race` : clés null supprimées, annexes limitées au top 30 sauf dernière
  étape) dans `ARCHIVES_DIR/<année>/` (`races/`, `index.json`, `riders.json`, `ranking.json`, `state.json`) ;
  `collector.ARCHIVES_DIR` = variable d'environnement `ARCHIVES_DIR`, sinon `data/archives/` du dossier courant (essais
  locaux). Les alias (`alias_courses.json`, `alias_coureurs.json`) se lisent à côté du code (`RACINE`), pas du cwd. Une
  saison `complete` n'est jamais recollectée en entier (aucune requête, sauf révision des temps ci-dessous).
  **Workflow `archives.yml` : dans le dépôt d'archives** (plus ici). Cron nocturne `23 0-5 * * *`, entrée `saisons`,
  variable `ARCHIVES_SAISONS`, défaut **2011-2025** (run_archive ignore les saisons complètes : T2 2016-2020 se termine, puis T3
  2011-2015 enchaîne ; une relance automatique sans saisons saisies repart du défaut), groupe `archives-data`, `cancel-in-progress: false`. Il checkout le dépôt d'archives dans
  `archives/` et ce dépôt (main) dans `code/`, puis lance
  `cd code && ARCHIVES_DIR=$GITHUB_WORKSPACE/archives/data/archives python run_pipeline.py --archive "$SAISONS" --budget-min 50`
  (le `data/` de `code/` n'est lu que pour la rotation ; le workflow prend le code de `main` : fusionner ici avant de relancer là-bas) et commit `data/` du dépôt d'archives (boucle de 5 essais
  `pull --rebase -X theirs` + `push`, attente aléatoire 5-20 s, échec explicite). **Auto-relance** : après le commit, si
  une saison demandée n'est pas `complete` (`archives/data/archives/<année>/state.json`, `parse_saisons` importé de
  `code/`), le workflow se relance (`gh workflow run`, `permissions: actions: write`) sauf entre 11 h et 23 h UTC PENDANT LA SAISON (créneau
  d'`update.yml` : limite la charge sur DataRide pendant les courses ; en intersaison, `collector.periode_de_courses` faux = aucune course du Calendrier
  en cours, finie ou à venir à 3 jours près, la journée est libre et la collecte enchaîne jour et nuit) et si le passage n'a rien changé (pas de boucle sans
  progrès) ; le cron n'est qu'une amorce (GitHub le saute souvent) ; **`veille.yml`** (dépôt d'archives, toutes les heures à :47) relance `archives.yml` si aucun passage n'a démarré
  depuis 20 h (entre 23 h et 11 h UTC seulement ; en intersaison à toute heure, et dès 1 h sans passage s'il reste des saisons incomplètes d'après l'index publié) et `wikidata.yml` si aucun depuis 8 jours, rien si un passage est en file ou en cours (si la veille elle-même est sautée trop souvent : tâche programmée côté Claude, option 2 validée par le propriétaire). Budget 50 min (timeout 60). **Recollecte ciblée** :
  `collector.archive_a_recollecter` rouvre une course
  archivée dont un classement `stage` / `gc` (étape route ou CLM individuel, ou final) a une ligne classée sans `time_s`,
  une seule fois (marque `_temps_v` = `TEMPS_VERSION`, 3 aujourd'hui ; l'incrémenter si `parse_duree` ou la lecture des
  statuts change). **Révision des saisons complètes** : `run_archive` parcourt en local les fiches d'une saison `complete`
  (`a_reviser_saison` : `_temps_v` < `TEMPS_VERSION` ET `archive_a_recollecter`) ; aucune requête s'il n'y en a pas ; sinon
  chaque fiche est recollectée (`comp_depuis_fiche`, même catégorie / raison / saison, marquée `_temps_v` même si des valeurs
  restent illisibles : pas de boucle), puis `index.json` réécrit ; `riders.json` / `ranking.json` inchangés, la saison reste
  `complete` ; budget et `--max-races` respectés ; log `[ARCHIVES] <année> : révision des temps, N course(s) recollectée(s)`.
  Une recollecte incomplète laisse la fiche telle quelle. La révision ne déclenche pas l'auto-relance (qui ne regarde que
  les saisons non complètes) : le cron nocturne la poursuit. Les courses du Calendrier (`data/races`) profitent des
  nouveaux formats par la recollecte normale (≤ 3 jours après la fin) ; l'historique de la saison courante n'est pas recollecté. **Formats de temps** (`uci.parse_duree`) : `H:MM:SS`, `MM:SS.cc`, `SS`,
  `04h54'18''` (apostrophes droites ou ’ ′, `"` ″ pour les secondes), `54'18''`, `18''`, `H M S` séparés par des
  espaces (`3 15  6`), `H.MM.SS` / `H,MM,SS` / `H;MM;SS` (un seul séparateur homogène, MM et SS sur 2 chiffres),
  `4h35'42` (sans marque finale), `6'01''620` (millièmes), guillemets / apostrophes parasites autour d'un `H:MM:SS`
  (`16:46:00"`, `'03:55:33`) ; minutes et secondes < 60 ; tout autre format (`4::37:02`, `0:44:53:984`, `4:57:265`…) reste `None` (compté, une ligne de synthèse par course). **Statuts dans ResultValue** : si `Irm` est vide et que `ResultValue` vaut
  (casse et espaces ignorés) un code de `IRM_STATUTS` (DNF, DNS, OTL, DSQ, LAP…), c'est le statut (ni temps ni illisible) ;
  `REC` / `REL` : rang conservé, pas de temps. **Push d'`update.yml`** : boucle de 5 essais `pull --rebase -X theirs` +
  `push`, attente aléatoire 5-20 s, échec explicite ; checkout complet (plus de sparse-checkout : ce dépôt n'a plus
  d'archives). Essai réseau : `[essai:archives_collecte]`. `selection.py` range `1.HC`/`2.HC`
  en Pro et les classes 2009-2010 (`1.CH`, `2.CH`, `CPE`, `AU1`, `MNM`) en WT (libellé `uci_class` inchangé).
- **Rotation calendrier -> archives** (scindée entre les deux dépôts) : une saison S quitte le Calendrier
  (`seasons.json.available`) quand S+1 est terminée, soit quand la date du jour dépasse de plus de 14 jours la fin de la
  dernière course (`end_date`, à défaut `start_date`, des courses et des `upcoming` de `data/index-<S+1>.json`) ; une
  course à venir future, un index de S+1 absent ou vide : pas de rotation (exemple : 2026 part ~2 semaines après la
  dernière course de 2027). Règle pure `collector.saisons_a_archiver`, utilisée par les deux côtés :
  (a) **dépôt d'archives** : `collector.migrer_saisons_anciennes` (début de `run_archive`, donc par archives.yml, qui lit le
  `data/` de `code/` en lecture seule) écrit l'archive de S (courses compactées, `index.json`, classement de fin de saison,
  `riders.json`, `state.json` complete) et **ne supprime plus rien** dans `data/` (une suppression faite là-bas ne serait
  jamais poussée) ; une saison déjà migrée est ignorée ensuite ; (b) **ce dépôt** : `write_season_indexes` (update.yml)
  ne liste plus S ni ne la réécrit, puis, s'il reste des fichiers de S, lit **une fois par passage** l'index public
  `collector.ARCHIVES_INDEX_URL` (`https://raw.githubusercontent.com/Camelbaggy/courses-cyclistes-archives/main/data/archives/index.json`,
  `charger_index_archives`, échec réseau = rien supprimé) et `collector.retirer_saisons_archivees` supprime
  `data/races/<id>.json`, `data/index-<S>.json`, `data/riders-<S>.json` seulement si S y figure avec `complete: true`
  (log `[ROTATION] saison S archivée dans courses-cyclistes-archives : fichiers retirés de data/`). Tests sans réseau
  (index injecté) dans `collector.py --test`. Une saison reste donc quelques passages dans `data/` après sa sortie du
  Calendrier, le temps que l'archive soit publiée.
- **Éditions et carrières** (`write_archives_index`, donc chaque passage d'archives.yml, `_dump_if_changed`) :
  `editions.json` (dans `ARCHIVES_DIR` ; éditions d'une même course, clé = `collector.cle_edition(nom, pays)` : minuscules, sans accents ni
  ponctuation ni année / numéro d'édition, + `|PAYS` ; rapprochement EXACT, jamais flou) et `carrieres/<lettre>.json`
  + `carrieres/index.json` (saisons d'un coureur, par `rider_id` exact). Alias MANUELS à la racine de CE dépôt (code) : `alias_courses.json`
  (`{"clé": "clé canonique"}`, changements de nom de course) et `alias_coureurs.json` (`{"rider_id": "rider_id canonique"}`), `{}` au
  départ, jamais devinés (une modification se publie au passage d'archives.yml suivant). **Doublons avérés présents la même saison** : par défaut la
  règle de contradiction ignore l'alias (protège d'une fusion de deux personnes) ; la clé `_fusion_meme_saison` d'`alias_coureurs.json` (liste de
  rider_id SOURCES, qui doivent aussi figurer en alias ; `charger_alias` l'ignore, fichier rétro-compatible) l'autorise explicitement
  (`collector.charger_fusions` / `fusions_valides`) : les deux identifiants sont réunis (stats, palmarès, équipes ; `encyclopedie._fusionner_ids`,
  `collector._fusionner_fiches` pour les carrières), sauf dans une course où les deux figurent (`[WARN]`, pas de double comptage). Canonique = id le plus complet
  (nom le plus long / le plus de saisons) ; à n'utiliser qu'après vérification (même date de naissance, mêmes mots du nom, saisons cohérentes). `cleEdition` (index.html) DOIT rester alignée avec `cle_edition` ; tests dans `collector.py --test`.
