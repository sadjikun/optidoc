"""Superviseur du conteneur worker confiné.

Tourne dans le conteneur `optidoc-worker` lancé **`--network=none`** (aucune
interface réseau : un RCE dans un décodeur ne peut ni exfiltrer ni pivoter).
Écoute sur un **socket Unix** posé sur un volume partagé avec l'API —
AF_UNIX vit dans le namespace *filesystem*, pas *réseau*, donc il coexiste avec
`--network=none` (contrairement à du TCP).

Le superviseur est **mince et ne parse rien lui-même** : pour chaque requête, il
délègue à un enfant `python -m app.worker.enfant` lancé dans son propre **groupe de
processus** (via `lanceur.executer_sous_processus`), tué net au délai — qpdf
compris. Un fichier pathologique tue son seul job, pas le conteneur ni
les jobs concurrents.

Protocole (une ligne JSON par sens) :
  requête  → {"operation","entree","sortie","pdfa","taille_cible","desarmer"}
  réponse  ← verdict {"statut": ok|refus|plafond|timeout|erreur, …}
Les fichiers transitent par le volume partagé (chemins absolus vus à l'identique
des deux côtés).
"""

from __future__ import annotations

import json
import os
import socket
import sys
import threading
from pathlib import Path

from ..commun import limites
from . import isolation, lanceur

#: Isolation effectivement prouvée au démarrage (rapportée par le ping, donc
#: par /health/ready de l'API) — jamais simplement supposée depuis la config.
_ISOLATION = "aucune"


_places = threading.BoundedSemaphore(limites.CONCURRENCE_MAX)


def _traiter_connexion(conn: socket.socket) -> None:
    """Une connexion = une requête/réponse. N'échoue jamais vers l'API sans
    verdict : toute erreur inattendue devient un statut « erreur »."""
    with conn:
        try:
            brut = lanceur.lire_ligne(conn, 5)
            if not brut:
                return
            conn.settimeout(5)
            requete = json.loads(brut)
            if requete.get("operation") == "ping":
                conn.sendall((json.dumps({"statut": "pong", "isolation": _ISOLATION}) + "\n").encode())
                return
            if not _places.acquire(blocking=False):
                conn.sendall(b'{"statut":"sature"}\n')
                return
            try:
                verdict = _executer(requete)
            finally:
                _places.release()
        except Exception as erreur:
            verdict = {"statut": "erreur", "detail": type(erreur).__name__}
        try:
            conn.sendall((json.dumps(verdict, ensure_ascii=True) + "\n").encode("ascii"))
        except OSError:
            pass


def _executer(requete):
    entree = Path(requete["entree"])
    sortie = Path(requete["sortie"])
    if os.environ.get("OPTIDOC_LANDLOCK") == "1":
        if (entree.parent.parent != Path("/spool") or entree.parent.is_symlink()
                or not entree.parent.name.startswith("optidoc-req-")
                or entree.stem != "entree" or entree.is_symlink()
                or sortie != entree.parent / "sortie.pdf"):
            raise ValueError("Travail invalide")
    return lanceur.executer_sous_processus(
        requete["operation"], entree, sortie, bool(requete.get("pdfa", False)),
        requete.get("taille_cible"), limites.DELAI_WORKER_S,
        bool(requete.get("desarmer", False)),
    )


def servir(chemin_socket: str) -> None:
    """Les connexions en attente restent dans la file bornée du socket."""
    if os.path.exists(chemin_socket):
        os.unlink(chemin_socket)
    serveur = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    serveur.bind(chemin_socket)
    os.chmod(chemin_socket, 0o600)  # seul l'utilisateur du service y accède
    serveur.listen(max(8, limites.CONCURRENCE_MAX * 2))
    connexions = threading.BoundedSemaphore(limites.CONCURRENCE_MAX + 4)

    def traiter(conn):
        try:
            _traiter_connexion(conn)
        finally:
            connexions.release()

    while True:
        connexions.acquire()
        conn, _ = serveur.accept()
        threading.Thread(target=traiter, args=(conn,), daemon=True).start()


def main() -> int:
    chemin = os.environ.get("OPTIDOC_WORKER_SOCKET")
    if not chemin:
        print("OPTIDOC_WORKER_SOCKET requis (chemin du socket Unix partagé)", file=sys.stderr)
        return 2
    global _ISOLATION
    if os.environ.get("OPTIDOC_LANDLOCK") == "1":
        # Fail-fast : sans Landlock fonctionnel, chaque job échouerait (le worker
        # refuse de parser non confiné). Mieux vaut ne pas démarrer — le socket
        # n'apparaît pas, le healthcheck compose échoue, l'API ne démarre pas —
        # que se déclarer prêt et rendre des 500 à chaque requête.
        motif = isolation.autotest("/spool")
        if motif:
            print(f"OPTIDOC_LANDLOCK=1 mais {motif} — arrêt (noyau Linux >= 5.13 "
                  "avec Landlock activé requis, ou désactiver explicitement)", file=sys.stderr)
            return 3
        _ISOLATION = "landlock"
    servir(chemin)
    return 0


if __name__ == "__main__":
    sys.exit(main())
