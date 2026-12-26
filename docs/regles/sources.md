# Sources actuelles : UCI, ASO, DirectVélo, Wikipédia, corrections

> Règles détaillées, sorties de `CLAUDE.md` (sommaire et règles prioritaires). Un renvoi « § X » ou « ci-dessus / ci-dessous » peut désigner un autre fichier de `docs/regles/`.

## Sources : règles et pièges vérifiés

- **Corrections de source documentées** : `corrections_coureurs.json` (racine, manuel) corrige des erreurs avérées de l'UCI (date de naissance,
  nationalité) pour l'affichage, `rider_id` inchangé (`uci.corriger_ref`, appliqué par `rider_ref`, `encyclopedie.construire`, `construire_carrieres`).
  Uniquement avec une source citée (Wikidata + 2e source indépendante) et validées par le propriétaire ; jamais devinées. Chaque entrée porte
  `valeur`, `uci` (valeur d'origine), `source`, `date`, `note` ; l'entité coureur expose `corrections` et la fiche l'affiche (« UCI : … · corrigé d'après … »).
  Les fiches de course d'archive déjà écrites gardent la valeur UCI. Schéma : `docs/SPEC.md` §4.5 ; vérification : `docs/recherche/encyclopedie_sources.md`.
- **ProCyclingStats et FirstCycling** : accord explicite obtenu par le propriétaire pour utiliser leurs données dans ce projet personnel. Crédit obligatoire à l'affichage (« ProCyclingStats » et « FirstCycling ») ; ne jamais republier les caches HTML bruts dans le dépôt public. Pages protégées par Cloudflare : accès uniquement par voie autorisée (export, clé d'API ou règle d'exception si fournie).
- **ASO et DirectVélo** : accord du propriétaire du projet. Respecter quand même robots.txt (ASO interdit `/api`,
  `/graphql`, `/*/ajax`) et le Crawl-delay de DirectVélo.
- **UCI DataRide** (`dataride.uci.org/iframe/...`) : `Competitions` exige les 3 filtres Kendo (RaceTypeId,
  CategoryId=22 hommes élite, SeasonId) sinon page HTML d'erreur en HTTP 200 ; ne liste que les courses **déjà
  courues** (pas de calendrier à venir) ; saison UCI = mi-octobre → mi-octobre (2026 = id 464, 2027 = 477).
  `ResultValue` hétérogène : « +0 »/« +00 »/« s.t. » = même temps que la ligne **précédente**. Pas d'identifiant
  coureur : `rider_id` = slug du nom + date de naissance. Pas de classement par équipes ni de villes d'étape.
  La dernière étape n'a souvent que « Stage Classification » : gc/points/… recopiés du classement final.
- Classement UCI : `RankingsDiscipline` + `ObjectRankings` (mêmes filtres Kendo obligatoires, 1000 lignes par page,
  date de naissance présente → rapprochement fiable avec `rider_id`). Recalculé le mardi par l'UCI.
- Le calendrier prévisionnel d'uci.org passe par une API privée (jeton Bearer dans la page) : **ne pas l'utiliser**.
  cyclingflash.com : challenge Cloudflare sur tout le site (même robots.txt) : écarté. Calendrier à venir =
  Wikipédia (crédit CC BY-SA en pied de page) ; les pages ProSeries / Europe Tour de la saison suivante n'existent
  souvent qu'à partir de l'hiver : le calendrier se remplit tout seul quand elles paraissent.
- Sites ASO : seule l'édition courante est servie (le Tour passe à l'année suivante dès l'automne) ;
  `aso.match_race` vérifie l'année.
- Cyclingnews RSS : texte intégral donné à l'IA uniquement, jamais republié (l'accord du 19/11/2026 ne le concerne pas : il vise les archives de résultats, ci-dessus).
