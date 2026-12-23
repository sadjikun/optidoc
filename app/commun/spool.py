"""Dossiers de requêtes POSIX. Un verrou par dossier protège les autres API."""
import fcntl
import logging
import os
import shutil
import tempfile
from pathlib import Path


def _verrouiller(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BaseException:
        os.close(fd)
        raise
    return fd


def purger(path, fd):
    try:
        shutil.rmtree(path)
    except FileNotFoundError:
        pass
    except OSError:
        logging.getLogger("optidoc.purge").error("Purge incomplète")
    finally:
        os.close(fd)


def creer(racine):
    path = Path(tempfile.mkdtemp(prefix="optidoc-req-", dir=racine))
    return path, _verrouiller(path)


def compter(racine):
    """Dossiers de requête présents. None sans volume dédié : /tmp est partagé."""
    return sum(1 for _ in Path(racine).glob("optidoc-req-*")) if racine else None


def recuperer(racine):
    # Seulement le volume dédié, jamais le /tmp général.
    if not racine:
        return
    for path in Path(racine).glob("optidoc-req-*"):
        if path.is_symlink() or not path.is_dir():
            continue
        try:
            fd = _verrouiller(path)
        except (BlockingIOError, FileNotFoundError):
            continue
        purger(path, fd)
