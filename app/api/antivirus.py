"""Scan antivirus des fichiers entrants via clamd (protocole INSTREAM).

Activé par OPTIDOC_CLAMAV="hote:port" (vide → désactivé). Posture fail-closed :
si l'antivirus est configuré mais injoignable, le fichier est REFUSÉ : un
upload non scanné ne doit jamais passer par défaut.
"""

from __future__ import annotations

from pathlib import Path
import os
import socket
import time

CLAMAV = os.environ.get("OPTIDOC_CLAMAV", "")
DELAI_S = int(os.environ.get("OPTIDOC_CLAMAV_DELAI_S", "30"))
_TAILLE_BLOC = 64 * 1024


class VirusDetecte(Exception):
    """Le fichier contient une signature connue."""


class AntivirusIndisponible(Exception):
    """clamd injoignable ou réponse inattendue (fail-closed)."""


def actif() -> bool:
    return bool(CLAMAV)


def _adresse() -> tuple[str, int]:
    """Décompose OPTIDOC_CLAMAV en (hôte, port) — config invalide = indisponible (fail-closed)."""
    hote, separateur, port = CLAMAV.rpartition(":")
    if not separateur:
        return CLAMAV, 3310
    try:
        return hote, int(port)
    except ValueError as erreur:
        raise AntivirusIndisponible(
            f"configuration OPTIDOC_CLAMAV invalide : {CLAMAV!r}"
        ) from erreur


def _borner(sock: socket.socket, fin: float) -> None:
    """Le délai vaut pour toute l'étape : par échange, il repartirait à zéro à
    chaque octet d'un clamd très lent."""
    if (reste := fin - time.monotonic()) <= 0:
        raise TimeoutError("délai dépassé")
    sock.settimeout(reste)


def _lire_reponse(sock: socket.socket, delai_s: float) -> str:
    """Lit jusqu'à la fin du message clamd (terminé par NUL, ou fermeture du socket).

    Un seul recv() peut rendre un message partiel (TCP ne garantit aucune
    frontière) : on boucle jusqu'au terminateur.
    """
    fin = time.monotonic() + delai_s
    morceaux = b""
    while b"\0" not in morceaux and len(morceaux) < 4096:
        _borner(sock, fin)
        bloc = sock.recv(4096)
        if not bloc:
            break
        morceaux += bloc
    return morceaux.decode(errors="replace").strip("\0\r\n ")


def ping() -> bool:
    """Sonde clamd (PING → PONG) — pour un /sante qui dit la vérité."""
    if not CLAMAV:
        return False
    try:
        hote, port = _adresse()
        with socket.create_connection((hote, port), timeout=5) as sock:
            sock.settimeout(5)
            sock.sendall(b"zPING\0")
            return _lire_reponse(sock, 5) == "PONG"
    except (OSError, OverflowError, AntivirusIndisponible):
        return False


def scanner(chemin: Path) -> None:
    """Lève VirusDetecte ou AntivirusIndisponible ; retour silencieux si sain."""
    if not CLAMAV:
        return
    hote, port = _adresse()
    fin = time.monotonic() + DELAI_S
    try:
        with socket.create_connection((hote, port), timeout=DELAI_S) as sock:
            _borner(sock, fin)
            sock.sendall(b"zINSTREAM\0")
            try:
                with chemin.open("rb") as fichier:
                    while bloc := fichier.read(_TAILLE_BLOC):
                        _borner(sock, fin)
                        sock.sendall(len(bloc).to_bytes(4, "big"))
                        sock.sendall(bloc)
                sock.sendall((0).to_bytes(4, "big"))
            except (BrokenPipeError, ConnectionResetError) as erreur:
                # clamd coupe la connexion quand le flux dépasse son StreamMaxLength :
                # aligner cette limite clamd sur OPTIDOC_TAILLE_MAX_MO au déploiement
                raise AntivirusIndisponible(
                    "clamd a interrompu le flux (fichier au-delà de StreamMaxLength ? "
                    "aligner la config clamd sur la limite d'upload)"
                ) from erreur
            reponse = _lire_reponse(sock, DELAI_S)
    except AntivirusIndisponible:
        raise
    except (OSError, OverflowError) as erreur:
        raise AntivirusIndisponible(str(erreur)) from erreur

    if reponse.endswith("FOUND"):
        raise VirusDetecte(reponse)
    if reponse != "stream: OK":
        raise AntivirusIndisponible(f"réponse clamd inattendue : {reponse!r}")
