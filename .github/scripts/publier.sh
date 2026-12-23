#!/usr/bin/env bash
# Publie les fichiers générés sur la branche courante, avec push robuste.
# Usage : publier.sh [--etat-seul | --alertes]
#   (sans option) data/                  résultats d'un passage
#   --etat-seul   data/state.json        étapes marquées notifiées
#   --alertes     data/etat_alertes.json alertes d'échec déjà envoyées
# Échec du push après 5 essais : sortie en erreur (aucune notification de résultats).
set -u
git config user.name "github-actions[bot]"
git config user.email "41898282+github-actions[bot]@users.noreply.github.com"
branche=${GITHUB_REF_NAME:-$(git rev-parse --abbrev-ref HEAD)}
case "${1:-}" in
  --etat-seul) chemin=data/state.json; message="chore: étapes notifiées" ;;
  --alertes)   chemin=data/etat_alertes.json; message="chore: alerte d'échec envoyée" ;;
  *)           chemin=data; message="chore: mise à jour automatique des résultats" ;;
esac
[ -e "$chemin" ] && git add "$chemin"
if git diff --cached --quiet; then
  if [ -z "$(git log "origin/${branche}..HEAD" --oneline 2>/dev/null)" ]; then echo "Aucun changement à publier"; exit 0; fi
else
  git commit -q -m "$message" || exit 1
fi
# La branche avance (autres passages, commits manuels) : rebase (nos fichiers générés l'emportent) puis nouvel essai.
for essai in 1 2 3 4 5; do
  if git pull -q --rebase --autostash -X theirs origin "$branche" && git push -q origin "HEAD:${branche}"; then exit 0; fi
  echo "push refusé (essai ${essai}/5)"
  git rebase --abort 2>/dev/null || true
  sleep $(( ${PAUSE_PUSH_S:-$(( 5 + RANDOM % 16 ))} ))
done
echo "::error::échec du push après 5 essais"
exit 1
