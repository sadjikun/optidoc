"""Intégration API : contrat des endpoints et cycle de vie stateless.

TestClient exécute les BackgroundTasks à la fin de chaque requête : la
purge des répertoires temporaires est donc observable ici.
"""

from __future__ import annotations

import io
import json
import tempfile
from pathlib import Path

import pikepdf
import pytest
from fastapi.testclient import TestClient

from app.api.application import app

client = TestClient(app)


def _dossiers_temporaires() -> set[str]:
    return {p.name for p in Path(tempfile.gettempdir()).glob("optidoc-req-*")}


def _rapport(reponse) -> dict:
    return json.loads(reponse.headers["x-optidoc-rapport"])


def test_sante():
    reponse = client.get("/sante")
    assert reponse.status_code == 200
    corps = reponse.json()
    assert corps["statut"] == "ok"
    assert corps["backend_images"] == "pikepdf"


def test_interface_servie():
    reponse = client.get("/")
    assert reponse.status_code == 200
    assert "text/html" in reponse.headers["content-type"]


def test_compresser_nominal_et_purge(scan_200dpi):
    avant = _dossiers_temporaires()
    reponse = client.post(
        "/compresser",
        files={"fichier": ("scan.pdf", scan_200dpi.read_bytes(), "application/pdf")},
    )
    assert reponse.status_code == 200
    rapport = _rapport(reponse)
    assert rapport["gain_pct"] > 5
    assert rapport["pages"] == 1
    # la sortie est un PDF valide
    with pikepdf.open(io.BytesIO(reponse.content)) as pdf:
        assert len(pdf.pages) == 1
    # stateless : aucun répertoire de requête ne survit à la réponse
    assert _dossiers_temporaires() == avant


def test_compresser_refuse_non_pdf():
    reponse = client.post(
        "/compresser", files={"fichier": ("photo.jpg", b"...", "image/jpeg")}
    )
    assert reponse.status_code == 400


def test_compresser_refuse_chiffre_et_purge(pdf_chiffre):
    avant = _dossiers_temporaires()
    reponse = client.post(
        "/compresser",
        files={"fichier": ("chiffre.pdf", pdf_chiffre.read_bytes(), "application/pdf")},
    )
    assert reponse.status_code == 422
    assert "chiffré" in reponse.json()["detail"]
    assert _dossiers_temporaires() == avant  # purge même en cas de refus


def test_compresser_crash_worker_ne_fuit_pas_et_purge(scan_200dpi, monkeypatch):
    """Crash natif du worker (segfault, code retour négatif → verdict « erreur ») :
    le service reste debout, le client reçoit un 500 avec une référence — jamais
    le stderr du worker. Purge stateless malgré l'échec."""
    def _crash(*_args, **_kwargs):
        return {"statut": "erreur", "detail": "code=-11 segfault détail interne /tmp/x fuite"}

    monkeypatch.setattr("app.worker.lanceur.executer_sous_processus", _crash)
    avant = _dossiers_temporaires()
    reponse = client.post(
        "/compresser",
        files={"fichier": ("scan.pdf", scan_200dpi.read_bytes(), "application/pdf")},
    )
    assert reponse.status_code == 500
    detail = reponse.json()["detail"]
    assert "référence" in detail
    assert "segfault" not in detail  # stderr du worker jamais renvoyé
    assert "/tmp/" not in detail
    assert _dossiers_temporaires() == avant


def test_compresser_timeout_worker_donne_422_et_purge(scan_200dpi, monkeypatch):
    """Verdict « timeout » (le parent a tué le groupe au délai) → 422 « interrompu »
    (fichier trop coûteux). Purge stateless."""
    def _timeout(*_args, **_kwargs):
        return {"statut": "timeout"}

    monkeypatch.setattr("app.worker.lanceur.executer_sous_processus", _timeout)
    avant = _dossiers_temporaires()
    reponse = client.post(
        "/compresser",
        files={"fichier": ("scan.pdf", scan_200dpi.read_bytes(), "application/pdf")},
    )
    assert reponse.status_code == 422
    assert "interrompu" in reponse.json()["detail"]
    assert _dossiers_temporaires() == avant


def test_executer_sous_processus_timeout_reel(scan_200dpi, tmp_path):
    """Exerce le VRAI chemin de kill : un délai minuscule force le timeout, le
    parent tue le groupe de processus (worker + descendants) et rend le
    verdict « timeout » — sans laisser de sortie ni lever d'exception."""
    from app.worker import lanceur

    sortie = tmp_path / "out.pdf"
    verdict = lanceur.executer_sous_processus(
        "compresser", scan_200dpi, sortie, False, None, timeout=0.001
    )
    assert verdict["statut"] == "timeout"
    assert not sortie.exists()  # le worker a été tué avant d'écrire


def test_transport_uds_bout_en_bout(scan_200dpi, tmp_path, monkeypatch):
    """Transport UDS (production) : un superviseur écoute sur un socket Unix,
    l'API délègue par socket au lieu d'un sous-processus local. Round-trip
    complet sur la même machine (mêmes chemins absolus) — valide le protocole
    sans conteneurs."""
    import os as _os
    import threading
    import time as _time

    from app.worker import superviseur as worker_server

    # chemin COURT (les sockets AF_UNIX plafonnent ~104 car ; le tmp_path pytest
    # est trop profond). En prod le socket est /spool/worker.sock, court.
    chemin = f"/tmp/optidoc-uds-{_os.getpid()}.sock"
    threading.Thread(target=worker_server.servir, args=(chemin,), daemon=True).start()
    try:
        for _ in range(100):
            if _os.path.exists(chemin):
                break
            _time.sleep(0.02)
        monkeypatch.setattr("app.api.transport._SOCKET", chemin)

        reponse = client.post(
            "/compresser",
            files={"fichier": ("scan.pdf", scan_200dpi.read_bytes(), "application/pdf")},
        )
        assert reponse.status_code == 200
        assert reponse.content.startswith(b"%PDF")
        assert json.loads(reponse.headers["x-optidoc-rapport"])["pages"] == 1
    finally:
        _os.path.exists(chemin) and _os.unlink(chemin)


def test_compresser_cible_et_avertissements(scan_200dpi):
    reponse = client.post(
        "/compresser?taille_cible_mo=0.01",
        files={"fichier": ("scan.pdf", scan_200dpi.read_bytes(), "application/pdf")},
    )
    assert reponse.status_code == 200
    assert any("inatteignable" in a for a in _rapport(reponse)["avertissements"])


def test_compresser_pdfa(scan_200dpi):
    reponse = client.post(
        "/compresser?pdfa=true",
        files={"fichier": ("scan.pdf", scan_200dpi.read_bytes(), "application/pdf")},
    )
    assert reponse.status_code == 200
    assert "conformisation PDF/A-2b" in _rapport(reponse)["action"]


def test_convertir_nominal(image_jpeg):
    reponse = client.post(
        "/convertir", files={"fichier": ("photo.jpg", image_jpeg.read_bytes(), "image/jpeg")}
    )
    assert reponse.status_code == 200
    assert _rapport(reponse)["action"] == "conversion jpg → PDF (A4)"
    assert reponse.content.startswith(b"%PDF")


def test_convertir_pdfa(image_jpeg):
    reponse = client.post(
        "/convertir?pdfa=true",
        files={"fichier": ("photo.jpg", image_jpeg.read_bytes(), "image/jpeg")},
    )
    assert reponse.status_code == 200
    assert "PDF/A-1b" in _rapport(reponse)["action"]


def test_convertir_refuse_format_inconnu():
    reponse = client.post(
        "/convertir", files={"fichier": ("cv.docx", b"...", "application/octet-stream")}
    )
    assert reponse.status_code == 400


# --------------------------------------------------- limites d'ingestion


def test_compresser_refuse_trop_gros_et_purge(scan_200dpi, monkeypatch):
    """Plafond de taille : upload au-dessus de la borne → 413, sans parser,
    et la purge stateless a lieu malgré le refus."""
    monkeypatch.setattr("app.commun.limites.TAILLE_MAX_OCTETS", 1_000)  # 1 ko
    avant = _dossiers_temporaires()
    reponse = client.post(
        "/compresser",
        files={"fichier": ("scan.pdf", scan_200dpi.read_bytes(), "application/pdf")},
    )
    assert reponse.status_code == 413
    assert "volumineux" in reponse.json()["detail"]
    assert _dossiers_temporaires() == avant


def test_convertir_refuse_image_demesuree(image_jpeg, monkeypatch):
    """Bombe de décompression : image dont les pixels dépassent le plafond → 413,
    refusée à l'en-tête avant tout décodage. Le contrôle tourne dans le worker :
    on règle la limite par l'env, héritée par le sous-processus."""
    monkeypatch.setenv("OPTIDOC_MAX_PIXELS", "100")  # 100 pixels
    reponse = client.post(
        "/convertir",
        files={"fichier": ("photo.jpg", image_jpeg.read_bytes(), "image/jpeg")},
    )
    assert reponse.status_code == 413
    assert "volumineuse" in reponse.json()["detail"]


def test_compresser_refuse_trop_de_pages(monkeypatch):
    """Plafond de pages : un PDF au-delà de la borne est refusé (422) — protège
    les boucles par page d'une pagination pathologique."""
    from pypdf import PdfWriter

    monkeypatch.setenv("OPTIDOC_MAX_PAGES", "2")  # contrôle exécuté dans le worker
    ecrivain = PdfWriter()
    for _ in range(3):
        ecrivain.add_blank_page(width=200, height=200)
    tampon = io.BytesIO()
    ecrivain.write(tampon)
    reponse = client.post(
        "/compresser",
        files={"fichier": ("multi.pdf", tampon.getvalue(), "application/pdf")},
    )
    assert reponse.status_code == 422
    assert "pages" in reponse.json()["detail"]


# ----------------------------------------------------- hygiène HTTP


def test_entetes_surete_sur_api():
    """Toute réponse porte nosniff (anti-MIME-sniffing / polyglotte)."""
    reponse = client.get("/sante")
    assert reponse.headers["x-content-type-options"] == "nosniff"
    assert reponse.headers["x-frame-options"] == "DENY"


def test_csp_sur_ui():
    """La page UI porte une CSP restrictive ; les réponses API n'en portent pas
    (inutile) mais gardent nosniff."""
    reponse = client.get("/")
    assert reponse.status_code == 200
    assert "default-src 'self'" in reponse.headers["content-security-policy"]
    assert reponse.headers["x-content-type-options"] == "nosniff"


def test_pdf_livre_en_attachment_et_nosniff(scan_200dpi):
    """Le PDF produit est livré en pièce jointe et non reniflable."""
    reponse = client.post(
        "/compresser",
        files={"fichier": ("scan.pdf", scan_200dpi.read_bytes(), "application/pdf")},
    )
    assert reponse.status_code == 200
    assert "attachment" in reponse.headers["content-disposition"]
    assert reponse.headers["x-content-type-options"] == "nosniff"


# ------------------------------------------- envoi trop gros


def _corps_multipart(taille: int, bloc: int = 100_000):
    yield (b'--sep\r\nContent-Disposition: form-data; name="fichier"; filename="a.pdf"\r\n'
           b"Content-Type: application/pdf\r\n\r\n%PDF-1.4\n")
    for _ in range(taille // bloc):
        yield b"0" * bloc
    yield b"\r\n--sep--\r\n"


@pytest.mark.parametrize("taille_annoncee", [True, False])
def test_envoi_trop_gros_coupe_pendant_la_reception(monkeypatch, taille_annoncee):
    """Le refus arrive avant que tout soit écrit dans /tmp, avec le bon code."""
    from starlette.formparsers import MultiPartParser

    monkeypatch.setattr("app.commun.limites.TAILLE_MAX_OCTETS", 1_000_000)
    recus = []
    d_origine = MultiPartParser.on_part_data
    monkeypatch.setattr(MultiPartParser, "on_part_data",
                        lambda self, data, debut, fin: (recus.append(fin - debut),
                                                        d_origine(self, data, debut, fin))[1])
    entetes = {"Content-Type": "multipart/form-data; boundary=sep"}
    corps = _corps_multipart(20_000_000)
    if taille_annoncee:
        corps = b"".join(corps)
    reponse = client.post("/v1/normaliser", content=corps, headers=entetes)
    assert reponse.status_code == 413
    assert reponse.json()["code"] == "LIMITE_DEPASSEE"
    assert reponse.headers["x-content-type-options"] == "nosniff"
    assert sum(recus) <= (0 if taille_annoncee else 1_200_000)


def test_reception_saturee_n_accuse_pas_le_fichier(monkeypatch):
    """/tmp plein pendant la réception : 503 à réessayer, pas un 400 « format »."""
    import errno

    from starlette.datastructures import UploadFile

    async def plein(self, data):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(UploadFile, "write", plein)
    reponse = client.post("/v1/normaliser", files={"fichier": ("a.pdf", b"%PDF-1.4\n")})
    assert reponse.status_code == 503, reponse.text
    assert reponse.json()["code"] == "CAPACITE_ATTEINTE"
    assert reponse.headers["retry-after"]


def test_taille_cible_demesuree_n_est_pas_une_erreur_interne(scan_200dpi):
    """Trouvé par le fuzz : 1e308 Mo, en octets, déborde en infini."""
    reponse = client.post("/compresser", params={"taille_cible_mo": 1e308},
                          files={"fichier": ("a.pdf", scan_200dpi.read_bytes())})
    assert reponse.status_code == 200
