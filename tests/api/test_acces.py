from fastapi.testclient import TestClient

from app.api.application import app


def test_metriques():
    client = TestClient(app)
    def refus():
        ligne = next(l for l in client.get("/metrics").text.splitlines() if 'status="4xx"' in l)
        return int(ligne.split()[-1])
    avant = refus()
    assert client.post("/convertir", files={"fichier": ("prive.txt", b"x")}).status_code == 400
    assert refus() == avant + 1
    texte = client.get("/metrics").text
    assert "optidoc_active 0" in texte and "prive" not in texte


def test_cle(monkeypatch):
    monkeypatch.setenv("OPTIDOC_API_KEY", "test-local")
    client = TestClient(app)
    for route in ("/compresser", "/convertir", "/v1/normaliser"):
        assert client.post(route).status_code == 401
    assert client.get("/health/live").status_code == 200
    assert client.get("/sante", headers={"X-API-Key": "incorrecte"}).status_code == 401
    assert client.get("/sante", headers={"X-API-Key": "test-local"}).status_code == 200
