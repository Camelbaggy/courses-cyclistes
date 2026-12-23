#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Envoi de notifications ntfy.sh, avec la publication JSON de ntfy (POST sur la racine du serveur) : les accents et
apostrophes du titre passent sans souci, contrairement aux en-têtes HTTP.

Quoi envoyer et quand : voir `publication.py` (envoi seulement après publication vérifiée de la page).
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request

NTFY_TOPIC = os.environ.get("NTFY_TOPIC", "").strip()
NTFY_SERVER = os.environ.get("NTFY_SERVER", "https://ntfy.sh").rstrip("/")
DASHBOARD_URL = os.environ.get("DASHBOARD_URL", "").strip()


def publier(payload: dict, topic: str = None, serveur: str = None) -> bool:
    """Publie `payload` (sans `topic`). True si le push est parti (ou simulé : pas de NTFY_TOPIC), False en échec."""
    topic = NTFY_TOPIC if topic is None else topic
    payload = dict(payload, topic=topic)
    if not topic:
        print("[INFO] NTFY_TOPIC non défini. Simulation du push :")
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return True
    req = urllib.request.Request(serveur or NTFY_SERVER, data=json.dumps(payload).encode("utf-8"),
                                 headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            print(f"[OK] Push ntfy envoyé (HTTP {resp.status}).")
            return True
    except (urllib.error.URLError, OSError) as e:
        print(f"[ERREUR] Échec de l'envoi ntfy : {e}")
        return False


def deja_publies(topic: str = None, serveur: str = None) -> set:
    """{(titre, lien)} des messages des 12 dernières heures sur le topic (anti-doublon si l'état n'a pas pu être republié).
    Lecture impossible ou pas de topic : ensemble vide (on envoie)."""
    topic = NTFY_TOPIC if topic is None else topic
    if not topic:
        return set()
    try:
        with urllib.request.urlopen(f"{serveur or NTFY_SERVER}/{topic}/json?poll=1&since=12h", timeout=15) as resp:
            lignes = resp.read().decode("utf-8").splitlines()
        messages = [json.loads(ligne) for ligne in lignes if ligne.strip()]
        return {(m.get("title"), m.get("click") or "") for m in messages if m.get("event") == "message"}
    except (urllib.error.URLError, OSError, ValueError) as e:
        print(f"[WARN] lecture du topic ntfy impossible : {e}")
        return set()
