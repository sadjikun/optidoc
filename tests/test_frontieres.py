"""Les frontières entre zones, vérifiées sur les modules réellement chargés.

L'API et le superviseur sont exposés ou permanents : ils ne doivent jamais lire
un fichier hostile. S'ils ne chargent aucun décodeur, ils ne le peuvent pas.
"""

import json
import subprocess
import sys
from pathlib import Path

import pytest

RACINE = Path(__file__).resolve().parent.parent
DECODEURS = {"pikepdf", "PIL", "pypdf", "pypdfium2", "img2pdf", "pillow_heif"}


def _charges(module: str) -> set[str]:
    """Modules chargés par un interpréteur neuf qui n'importe que `module`."""
    code = f"import json, sys, {module}; print(json.dumps(sorted(sys.modules)))"
    sortie = subprocess.run([sys.executable, "-c", code], cwd=RACINE,
                            capture_output=True, text=True, check=True)
    return set(json.loads(sortie.stdout))


@pytest.mark.parametrize("module", ["app.api.application", "app.worker.superviseur"])
def test_aucun_decodeur_hors_de_l_enfant(module):
    charges = _charges(module)
    assert not charges & DECODEURS
    assert not {m for m in charges if m.startswith("app.moteur")}


def test_l_enfant_ne_charge_ni_http_ni_decodeur_avant_le_confinement():
    charges = _charges("app.worker.enfant")
    assert not charges & (DECODEURS | {"fastapi", "starlette"})
    assert not {m for m in charges if m.startswith(("app.api", "app.moteur"))}


def test_le_moteur_pose_le_plafond_de_pixels():
    from PIL import Image

    import app.moteur  # noqa: F401
    from app.commun import limites

    assert Image.MAX_IMAGE_PIXELS == limites.LIMITE_PIXELS
