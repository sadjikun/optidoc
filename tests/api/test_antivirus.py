from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from app.api import antivirus, transport
from app.api import application as api


@pytest.mark.parametrize("verdict,status", [(b"stream: Test FOUND", 422), (b"NOT OK", 503),
                                            (b"stream: OK", 200)])
def test_scan_avant_traitement(monkeypatch, scan_200dpi, verdict, status):
    mock = MagicMock()
    sock = mock.return_value.__enter__.return_value
    sock.recv.side_effect = [verdict[:3], verdict[3:] + bytes(1)]
    monkeypatch.setattr(antivirus, "CLAMAV", "localhost:3310")
    monkeypatch.setattr(antivirus.socket, "create_connection", mock)
    if status != 200:
        monkeypatch.setattr(transport, "_dispatch_local", lambda *args: pytest.fail("dispatch interdit"))
    r = TestClient(api.app).post("/v1/normaliser", files={"fichier": ("a.pdf", scan_200dpi.read_bytes())})
    assert r.status_code == status
    blocs = [appel.args[0] for appel in sock.sendall.call_args_list]
    assert blocs[-1] == bytes(4)
    assert b"".join(blocs[2:-1:2]) == scan_200dpi.read_bytes()
