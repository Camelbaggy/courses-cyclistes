"""Lance TOUS les essais sans réseau du dépôt, en parallèle (`.github/workflows/tests.yml`, utilisable en local).

    python tools/lancer_tests.py [--jobs 4] [--timeout 300] [--seulement motif] [--liste]

Découverte : chaque module Python (racine, `tools/`, `.github/scripts/`) dont le source traite `--test` est lancé avec
`--test` ; les essais qui se lancent sans option sont listés dans `EXPLICITES`. `riders.py` n'est jamais lancé sans
`--test` (il écrirait dans `data/`). Contrôle statique d'abord (compilation sans écrire de .pyc). Un essai en échec, ou
qui modifie le dépôt : code de sortie 1. Les captures Playwright (`tools/apercu.py`) ne sont pas lancées ici.
"""
import argparse
import glob
import os
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

RACINE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DOSSIERS = ["", "tools", os.path.join(".github", "scripts")]
EXPLICITES = [   # essais sans option
    ("uci.py", []), ("selection.py", []), ("wikipedia_cal.py", []), ("uci_ranking.py", []),
    (os.path.join("tools", "essais", "essai_ia.py"), []),     # résumés de repli (AI_BUDGET_SECONDS=0)
    (os.path.join("tools", "verifier_workflows.py"), []),
    (os.path.join("tools", "test_veille.sh"), []),            # bash, faux `gh`
]
EXCLUS = {"run_pipeline.py", os.path.join("tools", "lancer_tests.py")}


def decouvrir() -> list:
    cmds = []
    deja = {c[0] for c in EXPLICITES}
    for dossier in DOSSIERS:
        for f in sorted(glob.glob(os.path.join(RACINE, dossier, "*.py"))):
            nom = os.path.relpath(f, RACINE)
            if nom in EXCLUS or nom in deja:
                continue
            with open(f, encoding="utf-8") as fh:
                if re.search(r"""["']--test["']""", fh.read()):
                    cmds.append((nom, ["--test"]))
    return cmds + EXPLICITES


def etat_depot() -> str:
    r = subprocess.run(["git", "status", "--porcelain"], cwd=RACINE, capture_output=True, text=True)
    return r.stdout


def lancer(item):
    chemin, args = item
    cmd = ["bash" if chemin.endswith(".sh") else sys.executable, os.path.join(RACINE, chemin)] + args
    env = dict(os.environ, AI_BUDGET_SECONDS="0", PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1")
    t0 = time.time()
    try:
        r = subprocess.run(cmd, cwd=RACINE, env=env, capture_output=True, text=True, timeout=lancer.timeout)
        return chemin, args, r.returncode, time.time() - t0, (r.stdout + r.stderr)
    except subprocess.TimeoutExpired as e:
        return chemin, args, 124, time.time() - t0, f"délai de {lancer.timeout} s dépassé\n" + ((e.stdout or b"").decode("utf-8", "replace") if isinstance(e.stdout, bytes) else (e.stdout or ""))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--jobs", type=int, default=4)
    ap.add_argument("--timeout", type=int, default=300)
    ap.add_argument("--seulement", default="")
    ap.add_argument("--liste", action="store_true")
    a = ap.parse_args()
    lancer.timeout = a.timeout
    items = [i for i in decouvrir() if a.seulement in i[0]]
    if a.liste:
        for c, ar in items:
            print(c, *ar)
        return 0
    # 1. contrôle statique
    t0 = time.time()
    erreurs = []
    sources = [f for d in DOSSIERS + [os.path.join("tools", "*")] for f in glob.glob(os.path.join(RACINE, d, "*.py"))]
    for f in sorted(sources):
        try:   # équivalent de `py_compile` sans écrire de .pyc
            with open(f, encoding="utf-8") as fh:
                compile(fh.read(), f, "exec")
        except (SyntaxError, ValueError) as e:
            erreurs.append(f"{f} : {e}")
    print(f"[STATIQUE] py_compile : {len(erreurs)} erreur(s) ({time.time() - t0:.1f} s)")
    for e in erreurs:
        print(e)
    # 2. essais en parallèle (les plus lents d'abord : meilleure répartition)
    echecs = []
    avant = etat_depot()
    debut = time.time()
    with ThreadPoolExecutor(max_workers=a.jobs) as ex:
        for chemin, args, code, duree, sortie in ex.map(lancer, items):
            etat = "OK " if code == 0 else "ÉCHEC"
            print(f"[{etat}] {chemin} {' '.join(args)} ({duree:.1f} s)")
            if code != 0:
                echecs.append(chemin)
                print("\n".join("    " + ln for ln in sortie.strip().splitlines()[-25:]))
    if etat_depot() != avant:
        echecs.append("dépôt modifié")
        print("[ÉCHEC] les essais ont modifié le dépôt :\n" + etat_depot())
    print(f"[BILAN] {len(items)} essai(s), {len(echecs)} échec(s), {len(erreurs)} erreur(s) de compilation, {time.time() - debut:.0f} s")
    return 1 if echecs or erreurs else 0


if __name__ == "__main__":
    sys.exit(main())
