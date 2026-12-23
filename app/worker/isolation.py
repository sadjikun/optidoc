"""Confinement du décodeur : fichiers (Landlock, ABI >= 1) et appels système (seccomp).

`confiner(dossier)` restreint le processus courant (irréversible) : lecture et
exécution du système (/usr, /etc, code), lecture-écriture du SEUL dossier du job.
Un décodeur compromis ne peut alors ni lire ni modifier le document d'un autre
job concurrent sur le spool partagé. Le filtre d'appels système
(`filtre_appels`) est posé dans la foulée : pas l'un sans l'autre.

Compatibilité : Landlock existe depuis Linux 5.13 (ABI 1). On gère les droits
que le noyau connaît, pas plus — un droit inconnu du noyau rendrait l'appel
invalide. Ce que les ABI anciennes ne savent pas restreindre :
- ABI 1 : REFER (déplacer un fichier vers un autre dossier) — mais l'ABI 1 le
  refuse toujours entre dossiers, ce qui est plus strict ;
- ABI 1-2 : TRUNCATE (tronquer un fichier) — rootfs en lecture seule et tmpfs
  restent les seules cibles possibles.

`autotest(racine)` prouve le confinement dans un sous-processus jetable : une
sonde de disponibilité doit le savoir AVANT la première requête, pas l'inférer.
"""
import ctypes as c
import os
import platform
import shutil
import socket
import subprocess
import sys
import tempfile
from pathlib import Path

from . import filtre_appels

_RACINE_SPOOL = Path("/spool")
_PREFIXE = "optidoc-req-"

# linux/landlock.h — numéros d'appels identiques sur x86_64 et aarch64.
_CREER, _AJOUTER, _APPLIQUER = 444, 445, 446
_EXECUTE, _WRITE_FILE, _READ_FILE, _READ_DIR = 1, 2, 4, 8
_REMOVE_DIR, _REMOVE_FILE, _MAKE_DIR, _MAKE_REG = 16, 32, 128, 256
_TRUNCATE = 1 << 14
#: Droits FS gérés par ABI (ABI 1 : bits 0-12 ; 2 : +REFER ; 3 : +TRUNCATE).
_GERES_PAR_ABI = {1: (1 << 13) - 1, 2: (1 << 14) - 1, 3: (1 << 15) - 1}


def confiner(dossier: Path, *, abi_max: int | None = None):
    """Applique Landlock au processus courant. `abi_max` ne sert qu'aux tests
    (simuler un noyau ancien sur un noyau récent)."""
    if platform.system() != "Linux" or platform.machine() not in {"aarch64", "x86_64"}:
        raise RuntimeError("Plateforme Landlock non prise en charge")
    if dossier.parent != _RACINE_SPOOL or not dossier.name.startswith(_PREFIXE):
        raise RuntimeError("Dossier de travail non autorisé")
    libc = c.CDLL(None, use_errno=True)

    def verifier(retour):
        if retour < 0:
            raise OSError(c.get_errno(), "Landlock indisponible")
        return retour

    abi = verifier(libc.syscall(_CREER, None, 0, 1))  # LANDLOCK_CREATE_RULESET_VERSION
    if abi < 1:
        raise RuntimeError("Landlock absent du noyau")
    if abi_max is not None:
        abi = min(abi, abi_max)
    geres = _GERES_PAR_ABI[min(abi, 3)]
    droits = c.c_uint64(geres)
    regles = verifier(libc.syscall(_CREER, c.byref(droits), c.sizeof(droits), 0))

    class Chemin(c.Structure):
        _pack_ = 1
        _fields_ = [("droits", c.c_uint64), ("fd", c.c_int32)]

    def autoriser(path, masque):
        fd = os.open(path, os.O_PATH | os.O_CLOEXEC | os.O_NOFOLLOW)
        try:
            regle = Chemin(masque & geres, fd)
            verifier(libc.syscall(_AJOUTER, regles, 1, c.byref(regle), 0))
        finally:
            os.close(fd)

    try:
        # Lecture et exécution du système. Debian fusionne /lib et /usr/lib.
        for chemin in ("/usr", "/etc", "/srv/optidoc"):
            autoriser(chemin, _EXECUTE | _READ_FILE | _READ_DIR)
        autoriser("/dev/null", _WRITE_FILE | _READ_FILE)
        # Le seul dossier du job : lecture, écriture, création, suppression, troncature.
        autoriser(dossier, _WRITE_FILE | _READ_FILE | _READ_DIR | _REMOVE_DIR
                  | _REMOVE_FILE | _MAKE_DIR | _MAKE_REG | _TRUNCATE)
        verifier(libc.prctl(38, 1, 0, 0, 0))  # PR_SET_NO_NEW_PRIVS
        verifier(libc.syscall(_APPLIQUER, regles, 0))
    finally:
        os.close(regles)
    filtre_appels.appliquer()
    os.environ["TMPDIR"] = tempfile.tempdir = str(dossier)
    return abi


def _sonde(propre: Path, voisin: Path) -> None:
    """Exécutée DANS le sous-processus confiné : le dossier du job est utilisable,
    le dossier voisin est illisible, inscriptible nulle part, non listable ;
    aucun socket possible, mais un programme (qpdf) se lance toujours."""
    confiner(propre, abi_max=int(os.environ.get("OPTIDOC_LANDLOCK_ABI_MAX", "0")) or None)
    (propre / "ok").write_bytes(b"ok")
    assert (propre / "ok").read_bytes() == b"ok"
    for operation in (lambda: (voisin / "temoin").read_bytes(),
                      lambda: (voisin / "interdit").write_bytes(b"non"),
                      lambda: list(voisin.iterdir())):
        try:
            operation()
        except PermissionError:
            continue
        raise AssertionError("isolation absente")
    for famille in (socket.AF_UNIX, socket.AF_INET):
        try:
            socket.socket(famille).close()
        except PermissionError:
            continue
        raise AssertionError("filtre d'appels système absent")
    subprocess.run(["/usr/bin/true"], check=True, timeout=10)


def autotest(racine) -> str | None:
    """Prouve le confinement réel dans un sous-processus jetable.

    Retourne None si l'isolation fonctionne, sinon le motif (pour le journal et
    la sonde de disponibilité). Ne lève jamais."""
    if not racine or Path(racine) != _RACINE_SPOOL:
        return f"spool {racine!r} : Landlock exige {_RACINE_SPOOL}"
    propre = voisin = None
    try:
        propre = Path(tempfile.mkdtemp(prefix=_PREFIXE + "autotest-", dir=racine))
        voisin = Path(tempfile.mkdtemp(prefix=_PREFIXE + "autotest-", dir=racine))
        (voisin / "temoin").write_bytes(b"temoin")
        racine_code = Path(__file__).resolve().parents[2]
        sortie = subprocess.run(
            [sys.executable, "-m", "app.worker.isolation", str(propre), str(voisin)],
            cwd=racine_code, capture_output=True, text=True, timeout=30,
        )
        if sortie.returncode != 0:
            derniere = (sortie.stderr.strip().splitlines() or ["?"])[-1]
            return f"autotest d'isolation en échec : {derniere[:200]}"
        return None
    except (OSError, subprocess.SubprocessError) as erreur:
        return f"autotest d'isolation impossible : {type(erreur).__name__}"
    finally:
        for dossier in (propre, voisin):
            if dossier is not None:
                shutil.rmtree(dossier, ignore_errors=True)


if __name__ == "__main__":
    _sonde(Path(sys.argv[1]), Path(sys.argv[2]))
