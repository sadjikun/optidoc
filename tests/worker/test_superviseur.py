import threading
from unittest.mock import Mock

import pytest
from fastapi import HTTPException

from app.api import transport
from app.api.routes import exploitation
from app.worker import superviseur as worker_server


def test_worker_absent(monkeypatch):
    monkeypatch.setattr(transport, "_SOCKET", "/tmp/optidoc-inexistant.sock")
    with pytest.raises(HTTPException) as exc:
        exploitation.disponible()
    assert exc.value.status_code == 503


def test_saturation_et_liberation(monkeypatch):
    places = threading.BoundedSemaphore(1)
    monkeypatch.setattr(worker_server, "_places", places)
    conn = Mock()
    conn.__enter__ = Mock()
    conn.__exit__ = Mock(return_value=False)
    monkeypatch.setattr(worker_server.lanceur, "lire_ligne", lambda *_: b'{}')
    with places:
        worker_server._traiter_connexion(conn)
        conn.sendall.assert_called_once_with(b'{"statut":"sature"}\n')
    with pytest.raises(HTTPException) as exc:
        transport.verdict_vers_http({"statut": "sature"}, "t")
    assert exc.value.status_code == 503
    worker_server._traiter_connexion(conn)  # requête invalide
    assert places.acquire(False)
    places.release()
