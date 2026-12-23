"""Filtre seccomp du décodeur : les appels système dont il n'a jamais besoin.

Vient en plus du profil par défaut de Docker et de Landlock. Landlock borne les
FICHIERS ; il ne dit rien des sockets. Un décodeur compromis pouvait donc encore
joindre `/spool/worker.sock` et parler au superviseur. Ici, il ne peut plus créer
de socket, ni inspecter un autre processus, ni atteindre les parties du noyau
les plus attaquées (io_uring, bpf, userfaultfd, espaces de noms, clés…).

Liste d'interdits, et non liste blanche : une liste blanche refuserait un fichier
légitime au premier appel oublié (nouvelle version de libheif, autre
architecture). La liste blanche générale reste celle de Docker.

Le filtre est irréversible et hérité par qpdf. Il exige `no_new_privs`, posé par
`isolation.confiner`. Numéros relevés dans les en-têtes du noyau
(`asm/unistd_64.h` et `asm-generic/unistd.h`).
"""

from __future__ import annotations

import ctypes as c
import errno
import platform
import struct

#: nom -> (numéro x86_64, numéro aarch64) ; None = n'existe pas sur l'architecture.
INTERDITS: dict[str, tuple[int | None, int]] = {
    # Parler à quelqu'un : réseau, superviseur, canaux partagés entre documents.
    "socket": (41, 198), "socketpair": (53, 199),
    "shmget": (29, 194), "semget": (64, 190), "msgget": (68, 186), "mq_open": (240, 180),
    # Lire ou piloter un autre processus.
    "ptrace": (101, 117), "process_vm_readv": (310, 270), "process_vm_writev": (311, 271),
    "pidfd_open": (434, 434), "pidfd_getfd": (438, 438), "pidfd_send_signal": (424, 424),
    # Exécuter un programme qui n'existe dans aucun fichier.
    "memfd_create": (319, 279),
    # Surfaces du noyau sans usage ici. io_uring contournerait ce filtre.
    "io_uring_setup": (425, 425), "io_uring_enter": (426, 426), "io_uring_register": (427, 427),
    "bpf": (321, 280), "userfaultfd": (323, 282), "perf_event_open": (298, 241),
    "add_key": (248, 217), "request_key": (249, 218), "keyctl": (250, 219),
    "personality": (135, 92),
    # Espaces de noms, montages, modules : refusés aussi sans capacité, sauf
    # noyau permissif sur les espaces de noms utilisateur.
    "unshare": (272, 97), "setns": (308, 268), "mount": (165, 40), "umount2": (166, 39),
    "pivot_root": (155, 41), "chroot": (161, 51), "open_tree": (428, 428),
    "move_mount": (429, 429), "fsopen": (430, 430), "fsconfig": (431, 431),
    "fsmount": (432, 432), "fspick": (433, 433), "mount_setattr": (442, 442),
    "init_module": (175, 105), "finit_module": (313, 273), "delete_module": (176, 106),
    "kexec_load": (246, 104), "kexec_file_load": (320, 294),
    "name_to_handle_at": (303, 264), "open_by_handle_at": (304, 265),
    "mknod": (133, None), "mknodat": (259, 33),
}

#: machine -> (identifiant AUDIT_ARCH, colonne de la table, numéro de clone)
_ARCHITECTURES = {"x86_64": (0xC000003E, 0, 56), "aarch64": (0xC00000B7, 1, 220)}
_CLONE3 = 435
#: CLONE_NEWNS, NEWCGROUP, NEWUTS, NEWIPC, NEWUSER, NEWPID, NEWNET.
_ESPACES_DE_NOMS = 0x00020000 | 0x02000000 | 0x04000000 | 0x08000000 | 0x10000000 | 0x20000000 | 0x40000000

_LIRE, _EGAL, _AU_MOINS, _CONTIENT, _RENDRE = 0x20, 0x15, 0x35, 0x45, 0x06
_AUTORISER, _TUER, _ERREUR = 0x7FFF0000, 0x80000000, 0x00050000


def programme(machine: str) -> bytes:
    """Programme BPF classique (`struct sock_filter[]`) pour cette architecture."""
    arch, colonne, clone = _ARCHITECTURES[machine]
    refus = _ERREUR | errno.EPERM
    lignes = [
        (_LIRE, 0, 0, 4), (_EGAL, 1, 0, arch), (_RENDRE, 0, 0, _TUER),  # autre ABI (32 bits)
        (_LIRE, 0, 0, 0),
    ]
    if machine == "x86_64":  # ABI x32 : mêmes appels sous d'autres numéros
        lignes += [(_AU_MOINS, 0, 1, 0x40000000), (_RENDRE, 0, 0, refus)]
    for numeros in INTERDITS.values():
        if numeros[colonne] is not None:
            lignes += [(_EGAL, 0, 1, numeros[colonne]), (_RENDRE, 0, 0, refus)]
    # clone3 passe ses options par pointeur, illisible d'ici : « inconnu », et la
    # bibliothèque C se rabat sur clone, dont on contrôle les options.
    lignes += [(_EGAL, 0, 1, _CLONE3), (_RENDRE, 0, 0, _ERREUR | 38)]  # ENOSYS sous Linux
    lignes += [(_EGAL, 0, 3, clone), (_LIRE, 0, 0, 16),
               (_CONTIENT, 0, 1, _ESPACES_DE_NOMS), (_RENDRE, 0, 0, refus)]
    lignes.append((_RENDRE, 0, 0, _AUTORISER))
    return b"".join(struct.pack("=HBBI", *ligne) for ligne in lignes)


def appliquer() -> None:
    """Pose le filtre sur le processus courant. Lève OSError s'il est refusé."""
    code = programme(platform.machine())

    class Programme(c.Structure):
        _fields_ = [("taille", c.c_ushort), ("filtre", c.c_char_p)]

    libc = c.CDLL(None, use_errno=True)
    # PR_SET_SECCOMP, SECCOMP_MODE_FILTER
    if libc.prctl(22, c.c_ulong(2), c.byref(Programme(len(code) // 8, code)), 0, 0) != 0:
        raise OSError(c.get_errno(), "seccomp indisponible")
