"""Combien d'envois l'API accepte à la fois, et ce qu'elle exige du worker."""

from __future__ import annotations

import anyio
import pytest
from fastapi.testclient import TestClient

from app.api import metriques, middleware, transport
from app.api.application import app
from app.commun import limites

client = TestClient(app)


async def _appeler(morceaux, annonce=None, pendant=None, rythme=None):
    """Joue une requête ASGI ; `None` dans `morceaux` = silence sans fin."""
    recu, suite = [], list(morceaux)

    async def receive():
        if not suite:
            return {"type": "http.disconnect"}
        if rythme is not None:
            await anyio.sleep(rythme)
        corps = suite.pop(0)
        if corps is None:
            await anyio.sleep_forever()
        return {"type": "http.request", "body": corps, "more_body": bool(suite)}

    async def send(message):
        recu.append(message)

    async def interne(scope, receive, send):
        while (await receive()).get("more_body"):
            pass
        if pendant:
            await pendant()
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    from starlette.middleware.exceptions import ExceptionMiddleware
    from app.api.reponses import _erreur_http
    from starlette.exceptions import HTTPException

    pile = middleware.PlafondEnvoi(ExceptionMiddleware(interne, handlers={HTTPException: _erreur_http}))
    entetes = [(b"content-length", str(annonce).encode())] if annonce is not None else []
    await pile({"type": "http", "method": "POST", "path": "/", "headers": entetes}, receive, send)
    return recu[0]["status"], dict(recu[0]["headers"])


@pytest.fixture
def budget(monkeypatch):
    monkeypatch.setattr(limites, "TAILLE_MAX_OCTETS", 1000)
    monkeypatch.setattr(middleware, "_MARGE_ENVOI", 0)
    monkeypatch.setattr(limites, "RECEPTION_MAX_OCTETS", 1500)
    assert metriques.compteurs["reception"] == 0
    yield
    assert metriques.compteurs["reception"] == 0  # rien ne reste réservé


def test_budget_de_reception(budget):
    async def scenario():
        statuts = {}

        async def pendant_le_premier():
            assert metriques.compteurs["reception"] == 1000
            statuts["annonce"] = await _appeler([b"x" * 600], annonce=600)
            statuts["sans_annonce"] = await _appeler([b"x" * 300, b"x" * 300])
            statuts["petit"] = await _appeler([b"x" * 400], annonce=400)

        statuts["premier"] = await _appeler([b"x" * 1000], annonce=1000, pendant=pendant_le_premier)
        statuts["apres"] = await _appeler([b"x" * 600], annonce=600)
        return statuts

    statuts = anyio.run(scenario)
    for refuse in ("annonce", "sans_annonce"):
        code, entetes = statuts[refuse]
        assert code == 503 and entetes[b"retry-after"] == b"5"
    assert [statuts[k][0] for k in ("petit", "premier", "apres")] == [200] * 3


def test_annonces_sans_octets_ne_bloquent_personne(budget, monkeypatch):
    """Dix connexions annoncent le maximum et se taisent : les autres passent,
    et les muettes finissent par rendre leur place."""
    monkeypatch.setattr(middleware, "_DELAI_SILENCE_S", 0.3)
    monkeypatch.setattr(middleware, "_DELAI_VIDANGE_S", 0.1)

    async def scenario():
        muettes = []

        async def muette():
            muettes.append((await _appeler([b"x", None], annonce=1000))[0])

        async with anyio.create_task_group() as groupe:
            for _ in range(10):
                groupe.start_soon(muette)
            await anyio.sleep(0.05)
            assert (await _appeler([b"x" * 900], annonce=900))[0] == 200
        return muettes

    assert anyio.run(scenario) == [408] * 10


def test_envois_simultanes_seul_le_surplus_est_refuse(budget):
    """Quatre envois partis ensemble, place pour un et demi : un refus rend sa
    place aussitôt, sans attendre la fin de l'envoi, et les autres continuent."""
    async def scenario():
        statuts = []

        async def envoi():
            statuts.append((await _appeler([b"x" * 100] * 10, annonce=1000, rythme=0.01))[0])

        async with anyio.create_task_group() as groupe:
            for _ in range(4):
                groupe.start_soon(envoi)
        return statuts

    statuts = anyio.run(scenario)
    assert 200 in statuts and 503 in statuts and set(statuts) == {200, 503}


def test_isolation_exigee_par_l_api(scan_200dpi, monkeypatch):
    """Le worker annonce « aucune » : pas prêt, et surtout rien n'est traité."""
    monkeypatch.setattr(transport, "_SOCKET", None)
    monkeypatch.delenv("OPTIDOC_LANDLOCK", raising=False)
    assert client.get("/health/ready").status_code == 200
    monkeypatch.setenv("OPTIDOC_ISOLATION_EXIGEE", "1")
    monkeypatch.setattr(transport.lanceur, "executer_sous_processus",
                        lambda *a: pytest.fail("document traité sans isolation"))
    assert client.get("/health/ready").status_code == 503
    reponse = client.post("/v1/normaliser", files={"fichier": ("a.pdf", scan_200dpi.read_bytes())})
    assert reponse.status_code == 503
    assert reponse.json()["code"] == "SERVICE_INDISPONIBLE"
