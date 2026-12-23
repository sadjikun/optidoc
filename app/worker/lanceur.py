"""Côté parent : lancer un processus enfant par fichier, et le tuer au délai.

Partagé par les DEUX transports : l'API en local (développement) et le
superviseur du conteneur worker (production). Rend toujours un verdict typé
(dict), jamais d'exception à travers la frontière ; l'API traduit en HTTP."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

#: Dossier contenant le package `app`, passé en `cwd` pour que `python -m
#: app.worker.enfant` résolve (Docker /srv/optidoc comme racine du repo en test).
_RACINE = Path(__file__).resolve().parents[2]


#: Un verdict fait quelques Ko. Un worker piraté ne doit pas pouvoir remplir la
#: mémoire de l'API avec une ligne sans fin.
_LIGNE_MAX_OCTETS = 4_000_000


def lire_ligne(sock, delai_s: float) -> bytes:
    """Lit une ligne (jusqu'au \\n) sur un socket — cadrage du protocole UDS.

    Le protocole = une requête/réponse = un objet JSON sur une ligne (json.dumps
    n'émet jamais de \\n littéral, il l'échappe). Partagé par le client (API) et
    le serveur (superviseur worker). `delai_s` borne la ligne entière, pas chaque
    morceau. Lève TimeoutError ou ValueError."""
    fin = time.monotonic() + delai_s
    tampon = bytearray()
    while b"\n" not in tampon[-4096:]:
        if len(tampon) > _LIGNE_MAX_OCTETS:
            raise ValueError("ligne trop longue")
        if (reste := fin - time.monotonic()) <= 0:
            raise TimeoutError("ligne incomplète")
        sock.settimeout(reste)
        morceau = sock.recv(4096)
        if not morceau:
            break
        tampon += morceau
    return bytes(tampon).split(b"\n", 1)[0]


def _tuer_groupe(proc: subprocess.Popen) -> None:
    """Tue le GROUPE de processus du worker, pas seulement son PID.

    Un binaire lancé par le worker (qpdf) survivrait à un SIGKILL du seul worker
    (signal non catchable → aucun cleanup) et resterait orphelin à consommer
    CPU/RAM/disque dans le conteneur — un déni de service local. Le
    worker étant chef de groupe (`start_new_session`), on foudroie tout l'arbre
    d'un coup, précisément (les jobs concurrents et le superviseur survivent)."""
    try:
        os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        proc.kill()  # repli : au moins le PID direct


def executer_sous_processus(
    operation: str, entree: Path, sortie: Path, pdfa: bool, taille_cible, timeout: float,
    desarmer: bool = False,
) -> dict:
    """Lance `python -m app.worker.enfant` dans son PROPRE GROUPE DE PROCESSUS et rend
    un verdict typé. Au timeout, tue le groupe entier (worker + qpdf).

    Ne lève jamais : renvoie {statut: ok|refus|plafond|timeout|erreur}. Les deux
    transports l'utilisent tel quel ; l'API mappe le statut vers un code HTTP."""
    resultat = entree.parent / "resultat.json"
    commande = [
        sys.executable, "-m", "app.worker.enfant",
        operation, str(entree), str(sortie), str(resultat),
    ]
    if pdfa:
        commande.append("--pdfa")
    if desarmer:
        commande.append("--desarmer")
    if taille_cible is not None:
        commande += ["--taille-cible", str(taille_cible)]

    # start_new_session=True → setsid dans l'enfant : il devient chef de groupe,
    # ses descendants (qpdf) héritent du groupe et tombent avec lui au killpg.
    environnement = os.environ.copy()
    environnement.pop("OPTIDOC_API_KEY", None)
    proc = subprocess.Popen(
        commande, cwd=_RACINE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        env=environnement,
        text=True, start_new_session=True,
    )
    try:
        _, stderr = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        _tuer_groupe(proc)
        try:
            proc.communicate(timeout=5)  # récupère l'enfant (évite le zombie)
        except subprocess.TimeoutExpired:
            pass
        return {"statut": "timeout"}

    if proc.returncode == 0 and resultat.exists():
        try:
            charge = json.loads(resultat.read_text(encoding="ascii"))
        except (ValueError, OSError):
            charge = {}
        if charge.get("statut") in ("ok", "refus", "plafond"):
            return charge

    # Ni ok, ni refus/plafond typé : crash natif, kill mémoire, ou résultat illisible.
    detail = (stderr or "").strip()[-500:]
    return {"statut": "erreur", "detail": f"code={proc.returncode} {detail}"}
