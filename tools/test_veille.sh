#!/usr/bin/env bash
# Essais sans réseau de veille_update.sh (faux gh) et de publier.sh (dépôt distant local).
set -u
RACINE=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
mkdir -p "$T/bin" "$T/data"
cat > "$T/bin/gh" <<'GH'
#!/usr/bin/env bash
case "$1 $2" in
  "run list") case "$*" in *createdAt*) echo "${DERNIER:-}" ;; *) echo "${EN_COURS:-0}" ;; esac ;;
  "workflow run") echo "$3" >> "$JOURNAL" ;;
esac
GH
chmod +x "$T/bin/gh"
cat > "$T/data/index-2027.json" <<'J'
{"upcoming":[{"name":"Tour Down Under","country":"AUS","start_date":"2027-01-19","end_date":"2027-01-24"},
             {"name":"Marseillaise","country":"FRA","start_date":"2027-01-31","end_date":"2027-01-31"}],"races":[]}
J
echecs=0
# cas <attendu: oui|non> <jour> <heure> <âge du dernier passage en min> [passages en cours]
cas() {
  local maintenant dernier obtenu=non
  maintenant=$(date -u -d "$2 $3:00:00" +%s)
  dernier=$(date -u -d "@$((maintenant - $4 * 60))" +%Y-%m-%dT%H:%M:%SZ)
  : > "$T/journal"
  PATH="$T/bin:$PATH" JOURNAL="$T/journal" REPO=x/y DATA_DIR="$T/data" JOUR="$2" HEURE_UTC="$3" MAINTENANT="$maintenant" \
    DERNIER="$dernier" EN_COURS="${5:-0}" bash "$RACINE/.github/scripts/veille_update.sh" > "$T/sortie" 2>&1
  grep -q '^update.yml$' "$T/journal" && obtenu=oui
  if [ "$obtenu" != "$1" ]; then echo "[ECHEC] $2 $3 h, âge $4 min : attendu $1, obtenu $obtenu"; cat "$T/sortie"; echecs=1; fi
}
cas oui 2027-01-19 04 61     # course lointaine : dès 4 h, toutes les heures
cas non 2027-01-19 04 59
cas oui 2027-01-24 12 61
cas non 2027-01-19 03 600    # avant 4 h : rien
cas non 2027-01-31 04 600    # course en France seulement : rien à 4 h
cas non 2027-01-25 10 600    # course lointaine finie
cas non 2027-01-31 07 100    # règle ordinaire du matin : 3 h
cas oui 2027-01-31 07 181
cas non 2027-01-31 13 49     # après-midi inchangé
cas oui 2027-01-31 13 51
cas non 2027-01-19 05 600 1  # un passage est en cours

# publier.sh : commit, push après avance de la branche distante, puis rien à publier
export GIT_AUTHOR_NAME=t GIT_AUTHOR_EMAIL=t@t GIT_COMMITTER_NAME=t GIT_COMMITTER_EMAIL=t@t
git init -q --bare -b main "$T/origine"
git clone -q "$T/origine" "$T/a" 2>/dev/null
( cd "$T/a" && mkdir data && echo '{}' > data/state.json && git add data && git commit -qm init && git push -q origin HEAD:main )
git clone -q "$T/origine" "$T/b"
( cd "$T/b" && echo x > autre && git add autre && git commit -qm autre && git push -q )
publier() { ( cd "$T/a" && GITHUB_REF_NAME=main PAUSE_PUSH_S=0 bash "$RACINE/.github/scripts/publier.sh" "$@" ) > "$T/sortie" 2>&1; }
echo '{"notified":["a"]}' > "$T/a/data/state.json"
publier && git -C "$T/origine" show main:data/state.json | grep -q '"a"' && git -C "$T/origine" show main:autre >/dev/null \
  || { echo "[ECHEC] publier.sh : push après avance de la branche"; cat "$T/sortie"; echecs=1; }
publier --etat-seul && grep -q "Aucun changement" "$T/sortie" || { echo "[ECHEC] publier.sh : rien à publier"; cat "$T/sortie"; echecs=1; }
git -C "$T/a" remote set-url origin "$T/absent"; echo '{}' > "$T/a/data/state.json"
publier && { echo "[ECHEC] publier.sh : un push impossible doit échouer"; echecs=1; }
[ "$echecs" = 0 ] && echo "[OK] test_veille.sh : essais réussis"
exit $echecs
