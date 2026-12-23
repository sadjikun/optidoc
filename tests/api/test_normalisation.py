"""Normalisation de bout en bout : image optimisée, PDF réparé, sonde de
disponibilité fiable sous Landlock, navigation /GoTo conservée."""

import io
import json
import random
import re

import pikepdf
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.api import application as api, transport
from app.api.decision import motifs_revue
from app.moteur import desarmement
from app.worker import isolation
from app.worker import superviseur as worker_server

client = TestClient(api.app)


def _rapport(reponse) -> dict:
    return json.loads(reponse.headers["X-OptiDoc-Rapport"])


def _photo_lourde() -> bytes:
    """Photo « smartphone » synthétique : 3000×4000 px, JPEG q95, bruit doux."""
    rng = random.Random(7)
    petite = Image.frombytes("RGB", (300, 400), rng.randbytes(300 * 400 * 3))
    image = petite.resize((3000, 4000), Image.BICUBIC)
    tampon = io.BytesIO()
    image.save(tampon, "JPEG", quality=95)
    return tampon.getvalue()


def _xref_cassee(source, cible) -> bytes:
    """PDF dont `startxref` pointe dans le vide : illisible en strict,
    récupérable par reconstruction de la table des références."""
    with pikepdf.open(source) as pdf:
        pdf.save(cible, object_stream_mode=pikepdf.ObjectStreamMode.disable)
    octets = re.sub(rb"startxref\s+\d+", b"startxref\n999999", cible.read_bytes())
    cible.write_bytes(octets)
    with pytest.raises(pikepdf.PdfError):
        pikepdf.open(cible, attempt_recovery=False)
    return octets


# --- 1. une image ressort OPTIMISÉE, pas seulement enveloppée -----------------

@pytest.mark.parametrize("profil", ["kyc", "optimisation", "messagerie"])
def test_image_convertie_puis_optimisee(profil):
    photo = _photo_lourde()
    reponse = client.post("/v1/normaliser", params={"profil": profil},
                          files={"fichier": ("photo.jpg", photo)})
    assert reponse.status_code == 200
    rapport = _rapport(reponse)
    assert "conversion" in rapport["action"] and ", puis " in rapport["action"]
    assert rapport["taille_avant"] == len(photo)
    assert len(reponse.content) < len(photo) / 2  # avant correction : 100 %
    assert rapport["decision"] == "PROCESSED", rapport["motifs"]


def test_convertir_reste_le_geste_fidele(image_jpeg):
    """/convertir n'est pas touché : enveloppe sans ré-encodage."""
    reponse = client.post("/convertir", files={"fichier": ("a.jpg", image_jpeg.read_bytes())})
    assert reponse.status_code == 200
    assert ", puis " not in _rapport(reponse)["action"]


# --- décision : des motifs constatés, pas une constante -----------------------

def test_motifs_de_revue():
    """Codes stables (le contrat), libellés lisibles à côté."""
    def codes(*args):
        return [m["code"] for m in motifs_revue(*args)]

    ok = {"pagination": "PASSED", "rendu": "IDENTICAL", "contenu": "IDENTICAL"}
    intact = {"identique_original": True}
    assert codes({**intact, "controles": ok, "taille_apres": 1}, False, False, None) == []
    assert codes({"controles": {}}, False, False, None) == [
        "CONTROLE_NON_EFFECTUE", "RENDU_NON_VERIFIE", "CONTENU_NON_VERIFIE"]
    assert motifs_revue({**intact, "controles": ok, "taille_apres": 11_000_000}, False, False, 10) == [
        {"code": "TAILLE_AU_DELA_CIBLE", "libelle": "taille au-delà de la cible de 10 Mo"}]
    assert codes({**intact, "controles": {**ok, "pdfa": "NOT_APPLIED"}}, True, False, None) == ["PDFA_NON_APPLIQUE"]
    assert codes({**intact, "controles": {**ok, "pdfa": "DECLARED"}}, True, False, None) == ["PDFA_NON_CERTIFIE"]
    signe = {**intact, "document_signe": True, "controles": ok, "desarmement": {
        "applique": False, "verdict": "SKIPPED_SIGNED", "restant": []}}
    assert codes(signe, False, True, None) == ["DOCUMENT_SIGNE_NON_DESARME"]
    assert codes({**intact, "controles": {**ok, "structure": "RECOVERABLE_SIGNED"}}, False, False, None) == [
        "STRUCTURE_ABIMEE_SIGNE"]


def test_archivage_distingue_pdfa_applique_et_refuse(scan_200dpi, pdf_avec_polices):
    scan = _rapport(client.post("/v1/normaliser", params={"profil": "archivage"},
                                files={"fichier": ("s.pdf", scan_200dpi.read_bytes())}))
    polices = _rapport(client.post("/v1/normaliser", params={"profil": "archivage"},
                                   files={"fichier": ("p.pdf", pdf_avec_polices.read_bytes())}))
    assert scan["controles"]["pdfa"] == "DECLARED"
    assert polices["controles"]["pdfa"] == "NOT_APPLIED"
    assert scan["motifs"] != polices["motifs"]  # la décision porte une information


# --- 2. PDF abîmé mais récupérable : réparé, pas refusé -----------------------

def test_pdf_recuperable_repare(pdf_page_blanche, tmp_path):
    casse = _xref_cassee(pdf_page_blanche, tmp_path / "casse.pdf")
    reponse = client.post("/compresser", files={"fichier": ("casse.pdf", casse)})
    assert reponse.status_code == 200  # avant correction : 422 « PDF final illisible »
    rapport = _rapport(reponse)
    assert rapport["controles"]["structure"] == "REPAIRED"
    assert any("réparée" in a for a in rapport["avertissements"])
    (tmp_path / "sortie.pdf").write_bytes(reponse.content)
    with pikepdf.open(tmp_path / "sortie.pdf", attempt_recovery=False) as pdf:
        assert len(pdf.pages) == 1


def test_pdf_signe_abime_livre_intact(pdf_signe, tmp_path):
    casse = _xref_cassee(pdf_signe, tmp_path / "signe_casse.pdf")
    reponse = client.post("/v1/normaliser", files={"fichier": ("s.pdf", casse)})
    assert reponse.status_code == 200
    assert reponse.content == casse  # jamais réécrit : la signature primerait
    rapport = _rapport(reponse)
    assert rapport["controles"]["structure"] == "RECOVERABLE_SIGNED"
    assert rapport["decision"] == "REVIEW_REQUIRED"


def test_pdf_irrecuperable_toujours_refuse(fichier_non_pdf):
    reponse = client.post("/compresser", files={"fichier": ("x.pdf", fichier_non_pdf.read_bytes())})
    assert reponse.status_code == 422


# --- 3. disponibilité : prouvée, pas supposée ----------------------------------

def test_autotest_refuse_hors_spool(tmp_path):
    assert "Landlock exige" in isolation.autotest(tmp_path)
    assert isolation.autotest(None)


def test_ready_refuse_si_landlock_exige_mais_inoperant(monkeypatch):
    monkeypatch.setenv("OPTIDOC_LANDLOCK", "1")
    monkeypatch.setattr(transport, "_SOCKET", None)
    monkeypatch.setattr(transport, "_isolation_locale", lambda: "autotest Landlock en échec")
    assert client.get("/health/ready").status_code == 503
    monkeypatch.setattr(transport, "_isolation_locale", lambda: None)
    assert client.get("/health/ready").json()["isolation"] == "landlock"


def test_superviseur_refuse_de_demarrer_sans_isolation(monkeypatch, tmp_path):
    monkeypatch.setenv("OPTIDOC_WORKER_SOCKET", str(tmp_path / "w.sock"))
    monkeypatch.setenv("OPTIDOC_LANDLOCK", "1")
    monkeypatch.setattr(worker_server.isolation, "autotest", lambda racine: "noyau sans Landlock")
    monkeypatch.setattr(worker_server, "servir", lambda chemin: pytest.fail("ne doit pas servir"))
    assert worker_server.main() == 3


# --- 6. /GoTo à l'ouverture = navigation, conservée ---------------------------

def _avec_ouverture(source, cible, action) -> None:
    with pikepdf.open(source) as pdf:
        pdf.Root.OpenAction = pikepdf.Dictionary(action) if isinstance(action, dict) else action
        if isinstance(action, dict) and action.get("/S") == pikepdf.Name.GoTo:
            pdf.Root.OpenAction.D = pikepdf.Array([pdf.pages[0].obj, pikepdf.Name.Fit])
        pdf.save(cible)


@pytest.mark.parametrize("action,retiree", [
    ({"/S": pikepdf.Name.GoTo}, False),
    ({"/S": pikepdf.Name.JavaScript, "/JS": pikepdf.String("app.alert(1)")}, True),
    ({"/S": pikepdf.Name.URI, "/URI": pikepdf.String("https://exemple.invalid")}, True),
    ({"/S": pikepdf.Name.GoTo,
      "/Next": pikepdf.Dictionary(S=pikepdf.Name.JavaScript, JS=pikepdf.String("x"))}, True),
])
def test_ouverture_goto_conservee(scan_200dpi, tmp_path, action, retiree):
    cible = tmp_path / "ouverture.pdf"
    _avec_ouverture(scan_200dpi, cible, action)
    infos = desarmement.desarmer_fichier(cible)
    with pikepdf.open(cible) as pdf:
        assert ("/OpenAction" in pdf.Root) is not retiree
    assert infos["verdict"] == ("SANITIZED" if retiree else "CLEAN")
