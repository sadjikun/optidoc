"""La page /docs : utilisable sans internet, sous notre CSP, et sans ouvrir le contrat."""

import re

from fastapi.testclient import TestClient

from app.api.application import app

client = TestClient(app)


def test_docs_ne_charge_rien_de_l_exterieur():
    """La page de FastAPI allait chercher ses scripts sur un CDN : bloquée par
    notre CSP, elle restait blanche. Tout ce qu'elle charge est servi ici."""
    page = client.get("/docs")
    assert page.status_code == 200
    assert "default-src 'self'" in page.headers["content-security-policy"]
    ressources = re.findall(r'<(?:script|link)[^>]*(?:src|href)="([^"]+)"', page.text)
    locales = [r for r in ressources if not r.startswith("data:")]
    assert len(locales) == 2
    for ressource in locales:
        assert ressource.startswith("/") and not ressource.startswith("//")
        reponse = client.get(ressource)
        assert reponse.status_code == 200
        # nosniff : un type faux ferait refuser le fichier par le navigateur
        assert reponse.headers["content-type"].startswith(
            "text/javascript" if ressource.endswith(".js") else "text/css")


def test_docs_avec_cle_ne_donne_pas_le_contrat(monkeypatch):
    monkeypatch.setenv("OPTIDOC_API_KEY", "test-local")
    for chemin in ("/docs", "/docs/swagger-ui-bundle.js", "/docs/swagger-ui.css"):
        assert client.get(chemin).status_code == 200
    assert client.get("/openapi.json").status_code == 401
    assert client.get("/openapi.json", headers={"X-API-Key": "test-local"}).status_code == 200
