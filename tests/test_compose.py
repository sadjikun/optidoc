"""docker-compose.yml transmet les réglages, avec les mêmes défauts que le code."""

import re
from pathlib import Path

import pytest
import yaml

RACINE = Path(__file__).resolve().parents[1]
SERVICES = yaml.safe_load((RACINE / "docker-compose.yml").read_text())["services"]

LIMITES = {"OPTIDOC_TAILLE_MAX_MO", "OPTIDOC_MAX_PAGES", "OPTIDOC_MAX_PIXELS",
           "OPTIDOC_DELAI_WORKER_S", "OPTIDOC_CONCURRENCE_MAX"}
TRANSMISES = {
    "api": LIMITES | {"OPTIDOC_RECEPTION_MAX_MO", "OPTIDOC_ATTENTE_MAX_S", "OPTIDOC_ATTENTE_MAX_PIECES",
                      "OPTIDOC_TRANSFERT_MAX_S", "OPTIDOC_CLAMAV", "OPTIDOC_CLAMAV_DELAI_S", "OPTIDOC_API_KEY"},
    "worker": LIMITES | {"OPTIDOC_CPU_MAX_S", "OPTIDOC_SORTIE_MAX_MO", "OPTIDOC_MEMOIRE_MAX_MO",
                         "OPTIDOC_PIKEPDF_QUALITE"},
}
#: Seul défaut volontairement différent : compose borne la mémoire du conteneur.
PROPRES_A_COMPOSE = {"OPTIDOC_MEMOIRE_MAX_MO"}


def _defaut_du_code(nom: str) -> str:
    source = "\n".join(p.read_text() for p in (RACINE / "app").rglob("*.py"))
    trouve = re.search(rf'"{nom}",\s*"?([\d_]*)"?\)', source)
    assert trouve, f"{nom} n'est lu nulle part dans app/"
    return trouve[1].replace("_", "")


@pytest.mark.parametrize("service,nom", [(s, n) for s in TRANSMISES for n in sorted(TRANSMISES[s])])
def test_reglage_transmis(service, nom):
    """Un réglage documenté mais non transmis serait ignoré sans un mot."""
    valeur = SERVICES[service]["environment"].get(nom)
    assert valeur is not None, f"{nom} non transmis au service {service}"
    trouve = re.fullmatch(rf"\$\{{{nom}:-(\d*)\}}", valeur)
    assert trouve, f"{nom} n'est pas réglable : {valeur}"
    if nom not in PROPRES_A_COMPOSE:
        assert trouve[1] == _defaut_du_code(nom)
