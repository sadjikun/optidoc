"""Filtre d'appels système du décodeur."""

import platform
import struct
import subprocess
import sys

import pytest

from app.worker import enfant, filtre_appels


def _executer(programme: bytes, arch: int, appel: int, argument: int = 0) -> int:
    """Petit interpréteur BPF : juge le programme sans noyau Linux."""
    memoire = {0: appel, 4: arch, 16: argument}
    lignes = list(struct.iter_unpack("=HBBI", programme))
    registre = position = 0
    while True:
        code, oui, non, valeur = lignes[position]
        position += 1
        if code == 0x20:
            registre = memoire[valeur]
        elif code == 0x06:
            return valeur
        else:
            vrai = {0x15: registre == valeur, 0x35: registre >= valeur, 0x45: bool(registre & valeur)}[code]
            position += oui if vrai else non


AUTORISE, EPERM, ENOSYS, TUE = 0x7FFF0000, 0x00050001, 0x00050026, 0x80000000


@pytest.mark.parametrize("machine,arch,colonne,clone,ecrire,executer", [
    ("x86_64", 0xC000003E, 0, 56, 1, 59), ("aarch64", 0xC00000B7, 1, 220, 64, 221)])
def test_programme(machine, arch, colonne, clone, ecrire, executer):
    programme = filtre_appels.programme(machine)
    for nom, numeros in filtre_appels.INTERDITS.items():
        if numeros[colonne] is not None:
            assert _executer(programme, arch, numeros[colonne]) == EPERM, nom
    for appel in (ecrire, executer):  # qpdf doit pouvoir être lancé
        assert _executer(programme, arch, appel) == AUTORISE
    assert _executer(programme, arch, clone, 0x01200011) == AUTORISE   # fork
    assert _executer(programme, arch, clone, 0x10000011) == EPERM      # CLONE_NEWUSER
    assert _executer(programme, arch, 435) == ENOSYS                   # clone3 -> repli sur clone
    assert _executer(programme, 0x40000003, 1) == TUE                  # ABI 32 bits


@pytest.mark.skipif(platform.system() != "Linux", reason="seccomp : Linux seulement")
def test_noyau_applique_le_filtre():
    code = (
        "import ctypes, socket, subprocess, threading\n"
        "from app.worker import filtre_appels\n"
        "ctypes.CDLL(None).prctl(38, 1, 0, 0, 0)\n"
        "filtre_appels.appliquer()\n"
        "t = threading.Thread(target=lambda: None); t.start(); t.join()\n"
        "subprocess.run(['/usr/bin/true'], check=True)\n"
        "try:\n    socket.socket(socket.AF_UNIX)\n"
        "except PermissionError:\n    print('refuse')\n")
    sortie = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=30)
    assert sortie.stdout.strip() == "refuse", sortie.stderr


def test_memoire_epuisee_est_un_plafond(monkeypatch, tmp_path):
    """Un document qui se déploie au-delà de RLIMIT_AS : 413, pas une erreur interne."""
    import json

    def deborde(*_):
        raise MemoryError

    monkeypatch.delenv("OPTIDOC_LANDLOCK", raising=False)
    monkeypatch.setattr(enfant, "_appliquer_confinement", lambda: None)
    monkeypatch.setattr(enfant, "_traiter", deborde)
    resultat = tmp_path / "r.json"
    assert enfant.main(["compresser", "e.pdf", "s.pdf", str(resultat)]) == 0
    assert json.loads(resultat.read_text())["statut"] == "plafond"
