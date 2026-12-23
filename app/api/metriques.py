"""Compteurs Prometheus du processus courant, sans nom de fichier."""

from __future__ import annotations

from collections import Counter
from contextlib import contextmanager
from threading import Lock

compteurs = Counter()
verrou = Lock()


@contextmanager
def suivre(nom: str):
    """Compte une pièce présente à cette étape, le temps du bloc."""
    with verrou:
        compteurs[nom] += 1
    try:
        yield
    finally:
        with verrou:
            compteurs[nom] -= 1


def exposition(dossiers: int | None = None) -> str:
    with verrou:
        valeurs = compteurs.copy()
    texte = [
        "# TYPE optidoc_active gauge",
        f"optidoc_active {valeurs['active']}",
        "# TYPE optidoc_waiting gauge",
        f"optidoc_waiting {valeurs['attente']}",
        "# TYPE optidoc_reception_bytes gauge",
        f"optidoc_reception_bytes {valeurs['reception']}",
        "# TYPE optidoc_duration_seconds_total counter",
        f"optidoc_duration_seconds_total {valeurs['seconds']}",
        "# TYPE optidoc_requests_total counter",
    ]
    if dossiers is not None:
        texte[2:2] = ["# TYPE optidoc_request_directories gauge",
                      f"optidoc_request_directories {dossiers}"]
    for statut in ("2xx", "4xx", "5xx", "interrupted"):
        texte.append(f'optidoc_requests_total{{status="{statut}"}} {valeurs[statut]}')
    return "\n".join(texte) + "\n"
