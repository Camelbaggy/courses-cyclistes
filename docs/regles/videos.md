# Résumés vidéo officiels des courses (`videos_courses.py`)

Demande du propriétaire (30/12/2026) : résumé vidéo officiel sur les fiches de course et d'étape. Même principe que le football (`docs/regles/videos.md` de coupes-europe).

## Décisions du propriétaire (30/12/2026)
- Langue : français, puis anglais, puis les autres. Sources : chaînes de télévision, organisateurs, diffuseurs tiers officiels.
- Vidéos à diffusion mondiale ou réservées à la France ; une vidéo connue comme bloquée en France n'est jamais affichée.
- **Ne jamais chercher seulement le mot « résumé »** : Eurosport raconte la course dans ses titres sans l'écrire.
- Eurosport France d'abord (Giro, Vuelta, Tour de France) ; France TV Sport fait souvent doublon.

## Chaînes (liste fermée, `CHAINES`, dans l'ordre de préférence)
Eurosport France, France TV Sport, RTBF Sport, Tour de France (ASO) en français ; TNT Sports Cycling, Giro d'Italia (RCS), FloBikes en anglais. Une chaîne ne s'ajoute que si elle est officielle
(droits de diffusion ou organisateur). `souple` = ses titres n'annoncent pas toujours un résumé (Eurosport, France TV Sport, RCS).

## Reconnaissance (`associer`, sans réseau)
1. Écartées : femmes, cyclo-cross, espoirs, chrono par équipes, parcours, réactions, analyses, citations entre guillemets, rétrospectives, best of, shorts, « Flamme Rouge / Last Km » d'ASO ; durée hors de 2 min 30 à 30 min.
2. Course nommée (nom ou `ALIAS`) et courue de 0 à 2 jours avant la publication ; année du titre égale à celle de la publication ; le nom le plus long l'emporte, une seule course possible. « Giro » seul n'est jamais « Giro d'Abruzzo » (`SEUL`).
3. Étape : son numéro (« 14e étape », « Stage 7 », « dernière étape », « prologue ») ; deux numéros = rien. Sans numéro : la seule étape du jour de publication, à défaut celle de la veille. Publiée avant midi UTC un jour d'étape : le vainqueur cité décide, la veille d'abord (Eurosport publie parfois le lendemain matin : Algarve, AlUla) ; aucun vainqueur cité = rien. Publiée l'après-midi du lendemain : `recaler` (vainqueur de la veille cité, rien d'autre de la chaîne pour la veille).
   Chaîne qui numérote ses étapes : sans numéro ni vainqueur du jour, c'est un bilan de semaine ou de course, donc rien.
- Championnat en ligne : sans « résumé » ni « course en ligne », une chaîne `souple` est acceptée si le titre cite le vainqueur (signalé par le propriétaire, Grégoire 2026).
4. Annonce (résumé, temps forts, highlights, derniers kilomètres, dans le titre ou la description) ; chaîne `souple` sans annonce : durée d'au moins 5 min, ou vainqueur cité si la durée est inconnue (pas de clé).
5. Choix (`rang`) : résumé avant derniers kilomètres, langue, lisible dans la page, ordre des chaînes, durée.

## Pièges mesurés (30/12/2026)
- La chaîne du Tour refuse la lecture hors de YouTube pour 20 des 21 étapes de 2026 : lien « Ouvrir dans YouTube » (4e champ à 0). D'où RTBF avant ASO.
- TNT Sports traduit ses titres selon la langue demandée : les deux langues sont reconnues.
- Les vidéos réservées à la France sont invisibles depuis nos serveurs (l'API, elle, les voit) : ne pas conclure à une absence sans la clé.
- Premier passage avec la clé (30/12/2026) : 308 vidéos sur 106 courses, Tour 21/21, Giro 21/21, Vuelta 20/20. Contrôle utile : titres sans numéro qui ne citent pas le vainqueur de leur étape.
- Règle de reconnaissance modifiée = augmenter `REGLES` : les liens de la saison sont rejugés au passage suivant (avec la clé).
- Le flux RSS ne donne que les 15 dernières vidéos : sans la clé, aucune reprise des courses passées.

## Clé, fichiers, passage
- Secret facultatif `YOUTUBE_API_KEY` de CE dépôt (YouTube Data API v3 : `playlistItems` et `videos` = 1 unité, `search` jamais). Premier passage avec la clé : toute la saison est relue une fois
  (`saison_lue` de `videos-etat.json`). Jamais dans un fichier, une adresse affichée ou un journal. Données YouTube relues avant 30 jours.
- `update.yml`, étape « Résumés vidéo officiels » entre la collecte et la publication, jamais bloquante ; aucune requête s'il n'y a pas eu de course depuis 10 jours.
- `data/videos-<saison>.json` (SPEC §4.11), lu par `chargerVideos` / `htmlVideo` d'`index.html` après l'affichage de la fiche. Lecteur `youtube-nocookie.com` chargé au toucher seulement ; retour après absence ignoré tant qu'il est ouvert.
- Essais : `python videos_courses.py --test` (titres réels) et contrôles « vidéo » de `tools/apercu.py`.
