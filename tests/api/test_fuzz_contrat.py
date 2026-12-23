"""Juge extérieur du contrat : Schemathesis génère des requêtes (valides et
invalides) À PARTIR DE LA SPEC OpenAPI et vérifie que l'API la respecte —
jamais de 500, codes de statut documentés, types de contenu et schémas de
réponse conformes, données invalides rejetées."""

from __future__ import annotations

import os

import pytest
import schemathesis
from schemathesis.checks import positive_data_acceptance
from hypothesis import HealthCheck, settings

os.environ.pop("OPTIDOC_API_KEY", None)

from app.api import application as api  # noqa: E402

schema = schemathesis.openapi.from_asgi("/openapi.json", api.app)


@schema.parametrize()
@settings(max_examples=int(os.environ.get("OPTIDOC_FUZZ_EXEMPLES", "25")), deadline=None,
          suppress_health_check=list(HealthCheck))
def test_api_respecte_son_contrat(case):
    # Exclu, et seulement lui : « une requête conforme au schéma doit être
    # acceptée » n'a pas de sens pour un service de fichiers — des octets
    # quelconques sont un `binary` valide mais pas un document traitable ; le
    # refus motivé (400/422 codé) est le comportement attendu, vérifié par les
    # autres contrôles (statut documenté, schéma problem+json).
    case.call_and_validate(excluded_checks=[positive_data_acceptance])


# --- au-delà du schéma : des fichiers abîmés jusqu'aux décodeurs ---------------
# Schemathesis respecte le schéma (`binary`) mais produit surtout des extensions
# refusées d'emblée (400). Ici, des octets corrompus aux extensions ACCEPTÉES
# traversent tout le chemin (worker confiné, pikepdf/Pillow/libheif) : la seule
# issue admise est un PDF + rapport conforme, ou un refus codé — jamais un 500.

import json  # noqa: E402

from fastapi.testclient import TestClient  # noqa: E402
from hypothesis import given  # noqa: E402
from hypothesis import strategies as st  # noqa: E402

from app.commun import contrat  # noqa: E402

_client = TestClient(api.app)


@pytest.fixture(scope="module")
def graines(scan_200dpi, image_jpeg, image_png_alpha):
    return {".pdf": scan_200dpi.read_bytes(), ".jpg": image_jpeg.read_bytes(),
            ".png": image_png_alpha.read_bytes()}


def _corrompre(octets: bytes, donnees) -> bytes:
    tampon = bytearray(octets)
    for _ in range(donnees.draw(st.integers(1, 12))):
        position = donnees.draw(st.integers(0, len(tampon) - 1))
        tampon[position] = donnees.draw(st.integers(0, 255))
    if donnees.draw(st.booleans()):  # troncature
        tampon = tampon[: donnees.draw(st.integers(0, len(tampon)))]
    return bytes(tampon)


@given(donnees=st.data())
@settings(max_examples=int(os.environ.get("OPTIDOC_FUZZ_EXEMPLES", "25")), deadline=None,
          suppress_health_check=list(HealthCheck))
def test_fichiers_corrompus_jamais_d_erreur_interne(graines, donnees):
    extension = donnees.draw(st.sampled_from(sorted(graines)))
    octets = _corrompre(graines[extension], donnees)
    profil = donnees.draw(st.sampled_from(["kyc", "archivage", "optimisation", "messagerie"]))
    reponse = _client.post("/v1/normaliser", params={"profil": profil},
                           files={"fichier": (f"f{extension}", octets)})
    if reponse.status_code == 200:
        contrat.RapportV1.model_validate(json.loads(reponse.headers["X-OptiDoc-Rapport"]))
    else:
        assert reponse.status_code in (413, 422), reponse.text
        contrat.Probleme.model_validate(reponse.json())
