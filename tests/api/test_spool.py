import asyncio
import os

import pytest
from app.commun import spool
from app.api.middleware import EntetesSurete


def test_reprise(tmp_path):
    actif, fd = spool.creer(tmp_path)
    ancien, perdu = spool.creer(tmp_path)
    os.close(perdu)
    spool.recuperer(tmp_path)
    assert actif.exists() and not ancien.exists()
    spool.purger(actif, fd)


def test_transfert_interrompu(tmp_path):
    async def interrompre(scope, receive, send):
        scope["optidoc.job"] = spool.creer(tmp_path)
        raise asyncio.CancelledError()

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(EntetesSurete(interrompre)(
            {"type": "http", "path": "/compresser", "method": "POST", "headers": []}, None, None))
    assert not list(tmp_path.iterdir())
