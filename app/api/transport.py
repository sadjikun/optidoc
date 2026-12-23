"""Dialogue avec le worker : par socket Unix (production) ou en local (développement).

Seul endroit de l'API qui sait où tourne le traitement."""

from __future__ import annotations

import functools
import json
import logging
import os
import socket

from ..commun import limites
from ..commun.erreurs import ERREURS
from ..worker import isolation, lanceur
from .reponses import ErreurApi

journal_erreur = logging.getLogger("optidoc.erreur")

#: Transport vers le worker. Si `OPTIDOC_WORKER_SOCKET` est défini (production), le
#: parsing part vers le conteneur worker `--network=none` par socket Unix ;
#: sinon (dev/test, mono-conteneur) il tourne en sous-processus local. Le même
#: `lanceur.executer_sous_processus` (groupe de processus) fait le travail des deux
#: côtés — seule la LOCALISATION change.
_SOCKET = os.environ.get("OPTIDOC_WORKER_SOCKET") or None

#: Racine des dossiers de requête. En production : volume partagé avec le worker
#: (`OPTIDOC_SPOOL=/spool`), pour que les chemins absolus des fichiers soient vus
#: à l'identique des deux conteneurs ; sinon le temporaire système habituel.
RACINE_SPOOL = os.environ.get("OPTIDOC_SPOOL") or None


def _dispatch_local(operation, entree, sortie, pdfa, taille_cible, desarmer) -> dict:
    return lanceur.executer_sous_processus(
        operation, entree, sortie, pdfa, taille_cible, limites.DELAI_WORKER_S, desarmer
    )


def _dispatch_uds(operation, entree, sortie, pdfa, taille_cible, desarmer) -> dict:
    """Délègue au conteneur worker par socket Unix (le fichier transite par le
    volume partagé). Bloquant : appelé dans un thread."""
    requete = {
        "operation": operation, "entree": str(entree), "sortie": str(sortie),
        "pdfa": pdfa, "taille_cible": taille_cible, "desarmer": desarmer,
    }
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        # marge au-delà du délai worker : le superviseur borne déjà le traitement,
        # ce timeout ne protège que d'un superviseur muet
        delai = limites.DELAI_WORKER_S + 30
        sock.settimeout(delai)
        sock.connect(_SOCKET)
        sock.sendall((json.dumps(requete, ensure_ascii=True) + "\n").encode("ascii"))
        brut = lanceur.lire_ligne(sock, delai)
    if not brut:
        return {"statut": "erreur", "detail": "worker: réponse vide"}
    return json.loads(brut)


def executer(operation, entree, sortie, pdfa, taille_cible, desarmer) -> dict:
    """Fait traiter le fichier et rend le verdict du worker. Bloquant."""
    if _isolation_exigee():
        try:
            sonder()
        except (OSError, ValueError) as erreur:
            return {"statut": "indisponible", "detail": str(erreur)}
    dispatch = _dispatch_uds if _SOCKET else _dispatch_local
    return dispatch(operation, entree, sortie, pdfa, taille_cible, desarmer)


def verdict_vers_http(verdict: dict, requete_id: str) -> dict:
    """Traduit le verdict du worker (dict) en rapport ou en HTTPException.

    Un seul endroit de mapping, partagé par les deux transports (sous-processus
    local et UDS). Le détail d'un échec reste côté serveur — le client n'a qu'une
    référence de corrélation, jamais l'exception brute ni de PII."""
    statut = verdict.get("statut")
    if statut == "sature":
        raise ErreurApi("CAPACITE_ATTEINTE", headers={"Retry-After": "2"})
    if statut == "indisponible":
        journal_erreur.error("requete=%s non traitée : %s", requete_id, verdict.get("detail"))
        raise ErreurApi("SERVICE_INDISPONIBLE", "Traitement indisponible")
    if statut == "ok":
        return verdict["rapport"]
    if statut == "refus":  # message = le nôtre (format, chiffré, illisible, pages…)
        code = verdict.get("code")
        if code not in ERREURS or ERREURS[code][0] != 422:
            code = "DOCUMENT_REFUSE"
        raise ErreurApi(code, verdict.get("message") or None)
    if statut == "plafond":
        raise ErreurApi("LIMITE_DEPASSEE", verdict.get("message") or None)
    if statut == "timeout":
        raise ErreurApi(
            "DELAI_DEPASSE",
            "traitement interrompu : délai maximum dépassé "
            "(fichier trop complexe ou pathologique)",
        )
    journal_erreur.error("requete=%s worker en échec : %s", requete_id, verdict.get("detail", "?"))
    raise ErreurApi("ERREUR_INTERNE", f"Échec du traitement (référence {requete_id}).")


@functools.lru_cache(maxsize=1)
def _isolation_locale() -> str | None:
    """Autotest Landlock du transport local, une fois par processus (la
    capacité du noyau ne change pas en cours de vie)."""
    return isolation.autotest(RACINE_SPOOL)


def _isolation_exigee() -> bool:
    """L'API pose sa propre exigence, sans se fier au réglage du worker : une
    erreur d'installation ne doit pas désactiver l'isolation en silence. Ne
    protège pas d'un worker compromis, qui pourrait mentir."""
    return os.environ.get("OPTIDOC_ISOLATION_EXIGEE") == "1"


def sonder() -> str:
    """Isolation effective du worker (« landlock » ou « aucune »).

    Lève OSError ou ValueError s'il ne peut pas traiter : injoignable, ou
    isolation exigée mais non prouvée."""
    isolation_active = _isolation_annoncee()
    if _isolation_exigee() and isolation_active != "landlock":
        raise ValueError("isolation exigée par l'API, absente côté worker")
    return isolation_active


def _isolation_annoncee() -> str:
    if _SOCKET:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(2)
            sock.connect(_SOCKET)
            sock.sendall(b'{"operation":"ping"}\n')
            reponse = json.loads(lanceur.lire_ligne(sock, 2))
        if reponse.get("statut") != "pong":
            raise ValueError("réponse inattendue du worker")
        return reponse.get("isolation", "aucune")
    landlock = os.environ.get("OPTIDOC_LANDLOCK") == "1"
    if landlock and _isolation_locale() is not None:
        raise ValueError("isolation exigée mais non prouvée")
    return "landlock" if landlock else "aucune"
