"""Une mesure dans un processus à part.

Si pdfium plante ou se bloque sur un fichier tordu, on perd la mesure, pas le
document. Le processus hérite du confinement (Landlock, seccomp, rlimits)."""

from __future__ import annotations

import multiprocessing
from collections.abc import Callable


def _envoyer(tuyau, mesure: Callable, arguments: tuple) -> None:
    tuyau.send(mesure(*arguments))


def executer(mesure: Callable, arguments: tuple, delai_s: float):
    """Le résultat de `mesure`, ou None si elle n'a pas abouti à temps."""
    contexte = multiprocessing.get_context("fork")
    lecture, ecriture = contexte.Pipe(duplex=False)
    processus = contexte.Process(target=_envoyer, args=(ecriture, mesure, arguments), daemon=True)
    try:
        processus.start()
        ecriture.close()  # sinon la mort de l'enfant ne fermerait pas le tuyau
        return lecture.recv() if lecture.poll(delai_s) else None
    except (EOFError, OSError):
        return None
    finally:
        if processus.pid:
            processus.kill()
            processus.join()
        lecture.close()
