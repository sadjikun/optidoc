"""Compteurs Prometheus du processus courant, sans nom de fichier."""

from __future__ import annotations

from collections import Counter
from threading import Lock

compteurs = Counter()
verrou = Lock()


def exposition() -> str:
    with verrou:
        valeurs = compteurs.copy()
    texte = [
        "# TYPE optidoc_active gauge",
        f"optidoc_active {valeurs['active']}",
        "# TYPE optidoc_reception_bytes gauge",
        f"optidoc_reception_bytes {valeurs['reception']}",
        "# TYPE optidoc_duration_seconds_total counter",
        f"optidoc_duration_seconds_total {valeurs['seconds']}",
        "# TYPE optidoc_requests_total counter",
    ]
    for statut in ("2xx", "4xx", "5xx", "interrupted"):
        texte.append(f'optidoc_requests_total{{status="{statut}"}} {valeurs[statut]}')
    return "\n".join(texte) + "\n"
