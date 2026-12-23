"""Toute pièce finit en un temps borné, et rend tout ce qu'elle a pris."""

from __future__ import annotations

import asyncio
import random
import socket
import threading
import time

import anyio
import pytest

from app.api import antivirus, metriques, middleware, traitement, transport
from app.api.application import app
from app.commun import limites
from app.worker import lanceur

PDF = b"%PDF-1.4 fictif"


async def _piece(*, morceaux=1, rythme=0.0, coupe_apres=None, lecture=0.0):
    """Une pièce envoyée à l'application complète. `lecture` : secondes par morceau lu,
    None = ne lit rien. Rend le statut reçu, et si la réponse est complète."""
    corps = (b'--X\r\nContent-Disposition: form-data; name="fichier"; filename="a.pdf"\r\n\r\n'
             + PDF + b"\r\n--X--\r\n")
    pas = -(-len(corps) // morceaux)
    suite = [corps[i:i + pas] for i in range(0, len(corps), pas)]
    envoyes, recu = 0, []

    async def receive():
        nonlocal envoyes
        if envoyes == coupe_apres:
            return {"type": "http.disconnect"}
        if envoyes == len(suite):
            await anyio.sleep_forever()
        await anyio.sleep(rythme)
        envoyes += 1
        return {"type": "http.request", "body": suite[envoyes - 1], "more_body": envoyes < len(suite)}

    async def send(message):
        if message["type"] == "http.response.body":
            await (anyio.sleep_forever() if lecture is None else anyio.sleep(lecture))
        recu.append(message)

    entetes = [(b"content-type", b"multipart/form-data; boundary=X"), (b"host", b"x")]
    await app({"type": "http", "method": "POST", "path": "/v1/normaliser", "headers": entetes,
               "query_string": b"profil=optimisation", "http_version": "1.1", "scheme": "http",
               "root_path": "", "client": ("127.0.0.1", 1), "server": ("x", 80)}, receive, send)
    complet = bool(recu) and recu[-1]["type"] == "http.response.body" and not recu[-1].get("more_body")
    return (recu[0]["status"] if recu else None), complet


@pytest.fixture
def service(monkeypatch, tmp_path):
    """L'API entière, des délais courts, et un traitement simulé réglable."""
    etat = {"duree": 0.0, "verdict": "ok", "en_cours": 0, "pire": 0, "octets": 300_000}
    verrou = threading.Lock()

    def executer(operation, entree, sortie, *_):
        with verrou:
            etat["en_cours"] += 1
            etat["pire"] = max(etat["pire"], etat["en_cours"])
        try:
            time.sleep(etat["duree"])
            sort = etat["verdict"]() if callable(etat["verdict"]) else etat["verdict"]
            if sort == "exception":
                raise OSError("worker tombé (simulé)")
            sortie.write_bytes(b"x" * etat["octets"])
            return {"statut": sort, "rapport": {
                "fichier": "a.pdf", "pages": 1, "taille_avant": 1, "taille_apres": 1, "gain_pct": 0,
                "duree_s": 0, "action": "", "avertissements": [], "transformations": [],
                "controles": {}, "desarmement": None}}
        finally:
            with verrou:
                etat["en_cours"] -= 1

    monkeypatch.setattr(transport, "executer", executer)
    monkeypatch.setattr(transport, "RACINE_SPOOL", str(tmp_path))
    monkeypatch.setattr(traitement, "_SEMAPHORE", asyncio.Semaphore(2))
    monkeypatch.setattr(middleware, "_DELAI_SILENCE_S", 0.2)
    monkeypatch.setattr(middleware, "_DELAI_VIDANGE_S", 0.1)
    monkeypatch.setattr(limites, "TRANSFERT_MAX_S", 0.5)
    monkeypatch.setattr(limites, "ATTENTE_MAX_S", 0.3)
    yield etat
    assert not list(tmp_path.iterdir()), "un dossier de requête a survécu"
    for nom in ("active", "attente", "reception"):
        assert metriques.compteurs[nom] == 0, nom


def _ensemble(*pieces):
    async def scenario():
        resultats = [None] * len(pieces)

        async def une(i, options):
            resultats[i] = await _piece(**options)

        debut = time.monotonic()
        async with anyio.create_task_group() as groupe:
            for i, options in enumerate(pieces):
                groupe.start_soon(une, i, options)
        return resultats, time.monotonic() - debut
    return anyio.run(scenario)


def test_attente_bornee_en_temps(service):
    service["duree"] = 0.8
    resultats, duree = _ensemble(*[{}] * 5)
    assert sorted(s for s, _ in resultats) == [200, 200, 503, 503, 503]
    assert duree < 2  # sans borne : trois tours de 0,8 s


def test_attente_bornee_en_nombre(service, monkeypatch):
    monkeypatch.setattr(limites, "ATTENTE_MAX_PIECES", 3)
    service["duree"] = 0.1
    resultats, _ = _ensemble(*[{}] * 12)
    statuts = [s for s, _ in resultats]
    assert statuts.count(200) == 5 and statuts.count(503) == 7  # 2 en cours, 3 en attente
    assert service["pire"] == 2


def test_envoi_au_compte_gouttes(service):
    """Jamais silencieux assez longtemps, mais sans fin : c'est la durée totale qui arrête."""
    resultats, duree = _ensemble({"morceaux": 60, "rythme": 0.1})
    assert resultats[0][0] == 408 and duree < 1.5


@pytest.mark.parametrize("lecture", [None, 0.15])
def test_reponse_non_lue_ou_trop_lente(service, lecture):
    """Muet, ou au compte-gouttes : la réponse est coupée, le fichier effacé."""
    interrompues = metriques.compteurs["interrupted"]
    resultats, duree = _ensemble({"lecture": lecture})
    assert resultats == [(200, False)] and duree < 1.5
    assert metriques.compteurs["interrupted"] == interrompues + 1


@pytest.mark.parametrize("graine", range(12))
def test_scenarios_melanges_rendent_tout(service, monkeypatch, graine):
    """Envois lents ou coupés, lecteurs muets, worker en panne, tous ensemble.
    Ce que la pièce a pris est rendu : vérifié à la sortie de `service`."""
    hasard = random.Random(graine)
    monkeypatch.setattr(limites, "ATTENTE_MAX_PIECES", hasard.choice((1, 3, 100)))
    monkeypatch.setattr(limites, "RECEPTION_MAX_OCTETS", hasard.choice((300, 900_000_000)))
    service["duree"] = hasard.choice((0, 0.05, 0.2))
    service["verdict"] = lambda: hasard.choice(
        ("ok", "ok", "ok", "refus", "timeout", "erreur", "sature", "exception"))
    pieces = [{"morceaux": hasard.choice((1, 4, 20)), "rythme": hasard.choice((0, 0, 0.02, 0.1, 0.4)),
               "coupe_apres": hasard.choice((None, None, None, 0, 1, 3)),
               "lecture": hasard.choice((0, 0, 0, 0.15, None))} for _ in range(20)]
    resultats, duree = _ensemble(*pieces)
    # envoi 0,5 + vidange 0,1 + attente 0,3 + traitement 0,2 + réponse 0,5 et de la marge
    assert duree < 3
    assert service["pire"] <= 2
    assert {s for s, _ in resultats} <= {None, 200, 400, 408, 413, 422, 500, 503}


def _bavard(sock, morceau, pause, stop):
    try:
        while not stop.is_set():
            sock.sendall(morceau)
            time.sleep(pause)
    except OSError:
        pass


@pytest.mark.parametrize("morceau,pause,erreur", [
    (b"x", 0.05, TimeoutError),            # un octet à la fois : chaque lecture réussit
    (b"x" * 65536, 0, ValueError),         # une ligne sans fin
])
def test_worker_bavard_ne_retient_pas_l_api(monkeypatch, morceau, pause, erreur):
    monkeypatch.setattr(lanceur, "_LIGNE_MAX_OCTETS", 1_000_000)
    ici, la_bas = socket.socketpair()
    stop = threading.Event()
    fil = threading.Thread(target=_bavard, args=(la_bas, morceau, pause, stop))
    fil.start()
    debut = time.monotonic()
    try:
        with ici, pytest.raises(erreur):
            lanceur.lire_ligne(ici, 0.4 if erreur is TimeoutError else 10)
    finally:
        stop.set()
        fil.join()
        la_bas.close()
    assert time.monotonic() - debut < 5


def test_antivirus_au_compte_gouttes(monkeypatch, tmp_path):
    """clamd répond un octet à la fois : le délai vaut pour toute la réponse."""
    fichier = tmp_path / "a"
    fichier.write_bytes(b"x")
    stop = threading.Event()
    with socket.create_server(("127.0.0.1", 0)) as serveur:
        def clamd():
            conn, _ = serveur.accept()
            with conn:
                _bavard(conn, b"s", 0.05, stop)

        fil = threading.Thread(target=clamd)
        fil.start()
        monkeypatch.setattr(antivirus, "CLAMAV", f"127.0.0.1:{serveur.getsockname()[1]}")
        monkeypatch.setattr(antivirus, "DELAI_S", 0.4)
        debut = time.monotonic()
        try:
            with pytest.raises(antivirus.AntivirusIndisponible):
                antivirus.scanner(fichier)
        finally:
            stop.set()
            fil.join()
    assert time.monotonic() - debut < 3
