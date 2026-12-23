"""Contrôle statique des workflows : YAML lisible et chaque bloc `run:` passe `bash -n` (les expressions ${{ … }}
sont remplacées par une valeur neutre). PyYAML n'est utilisé que par ce contrôle (installé par tests.yml).
Usage : python tools/verifier_workflows.py"""
import glob
import os
import re
import subprocess
import sys

try:
    import yaml
except ImportError:
    print("[INFO] PyYAML absent : contrôle des workflows ignoré")
    sys.exit(1 if os.environ.get("CI") else 0)   # en CI, un contrôle sauté est une erreur


def main() -> int:
    erreurs = 0
    fichiers = sorted(glob.glob(".github/workflows/*.yml"))
    for f in fichiers:
        try:
            with open(f, encoding="utf-8") as fh:
                doc = yaml.safe_load(fh)
        except yaml.YAMLError as e:
            erreurs += 1
            print(f"[ERREUR] {f} : YAML illisible : {e}")
            continue
        for nom_job, job in (doc.get("jobs") or {}).items():
            for i, etape in enumerate(job.get("steps") or []):
                if not etape.get("run"):
                    continue
                script = re.sub(r"\$\{\{.*?\}\}", "X", etape["run"])
                r = subprocess.run(["bash", "-n"], input=script, capture_output=True, text=True)
                if r.returncode:
                    erreurs += 1
                    print(f"[ERREUR] {f} / {nom_job} / étape {i} ({etape.get('name')}) :\n{r.stderr.strip()}")
    for f in sorted(glob.glob(".github/scripts/*.sh")):
        r = subprocess.run(["bash", "-n", f], capture_output=True, text=True)
        if r.returncode:
            erreurs += 1
            print(f"[ERREUR] {f} :\n{r.stderr.strip()}")
    print(f"[OK] {len(fichiers)} workflows et scripts vérifiés" if not erreurs else f"[ÉCHEC] {erreurs} erreur(s)")
    return 1 if erreurs or not fichiers else 0


if __name__ == "__main__":
    sys.exit(main())
