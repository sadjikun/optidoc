import json

import pytest
from fastapi.testclient import TestClient
from app.api.application import app


@pytest.mark.parametrize("profil", ["kyc", "archivage", "optimisation", "messagerie"])
@pytest.mark.parametrize("source", ["scan_200dpi", "image_jpeg"])
def test_normaliser(profil, source, request):
    fichier = request.getfixturevalue(source)
    res = TestClient(app).post("/v1/normaliser", params={"profil": profil},
                               files={"fichier": (fichier.name, fichier.read_bytes())})
    assert res.status_code == 200
    rapport = json.loads(res.headers["X-OptiDoc-Rapport"])
    assert rapport["profil"] == profil
    assert rapport["decision"] == ("REVIEW_REQUIRED" if profil == "archivage" else "PROCESSED")
    assert bool(rapport["desarmement"]) == (profil in {"kyc", "archivage"})
    assert rapport["taille_apres"] == len(res.content)
    assert res.content.startswith(b"%PDF")


def test_kyc_signe(pdf_signe):
    res = TestClient(app).post("/v1/normaliser", files={"fichier": ("test.pdf", pdf_signe.read_bytes())})
    assert res.content == pdf_signe.read_bytes()
    assert json.loads(res.headers["X-OptiDoc-Rapport"])["decision"] == "REVIEW_REQUIRED"
