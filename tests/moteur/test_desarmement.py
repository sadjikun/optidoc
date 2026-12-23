"""Désarmement en sortie.

Deux niveaux : le module `app.moteur.desarmement` en direct (unités) et le contrat de
l'API via le drapeau `?desarmer=true` (le désarmement s'exécute alors dans le
worker sous-processus — ces tests exercent donc la chaîne complète).

Tous les documents sont fabriqués ici.
"""

from __future__ import annotations

import io
import json
import shutil
import subprocess
from pathlib import Path

import pikepdf
import pytest
from fastapi.testclient import TestClient

from fabrique import armer

from app.moteur import desarmement
from app.api.application import app

client = TestClient(app)

VERAPDF = shutil.which("verapdf")


def _rapport(reponse) -> dict:
    return json.loads(reponse.headers["x-optidoc-rapport"])


def _pdf(reponse) -> io.BytesIO:
    """Corps de réponse PDF → objet lisible par pikepdf."""
    return io.BytesIO(reponse.content)


@pytest.fixture(scope="session")
def pdf_arme(scan_200dpi, dossier_fixtures) -> Path:
    """Scan compressible PORTANT du contenu actif (le contenu survit à la
    compression : qpdf/pikepdf optimisent, ne désarment pas — d'où ce geste)."""
    chemin = dossier_fixtures / "arme.pdf"
    shutil.copyfile(scan_200dpi, chemin)
    return armer(chemin)


# ------------------------------------------------------------- unités module


def test_desarme_retire_tout_le_contenu_actif(pdf_arme, tmp_path):
    cible = tmp_path / "a.pdf"
    shutil.copyfile(pdf_arme, cible)

    infos = desarmement.desarmer_fichier(cible)

    assert infos["applique"] is True
    assert infos["retire"]  # non vide
    with pikepdf.open(cible) as pdf:
        root = pdf.Root
        assert "/OpenAction" not in root
        assert "/AA" not in root
        assert "/JavaScript" not in root.Names
        assert "/EmbeddedFiles" not in root.Names
        sous_types = [str(a.get("/Subtype")) for a in pdf.pages[0].Annots]
        assert "/Screen" not in sous_types  # annotation média retirée


def test_desarme_conserve_les_liens_uri(pdf_arme, tmp_path):
    """Un hyperlien n'est pas du contenu actif."""
    cible = tmp_path / "a.pdf"
    shutil.copyfile(pdf_arme, cible)

    desarmement.desarmer_fichier(cible)

    with pikepdf.open(cible) as pdf:
        actions = [
            str(a.A.S) for a in pdf.pages[0].Annots if "/A" in a and "/S" in a.A
        ]
    assert "/URI" in actions  # le lien survit
    assert "/Launch" not in actions  # l'action dangereuse a disparu


def test_desarme_preserve_la_pagination(pdf_arme, tmp_path):
    cible = tmp_path / "a.pdf"
    shutil.copyfile(pdf_arme, cible)
    with pikepdf.open(cible) as pdf:
        pages_avant = len(pdf.pages)

    desarmement.desarmer_fichier(cible)

    with pikepdf.open(cible) as pdf:
        assert len(pdf.pages) == pages_avant


def test_desarme_document_signe_rendu_intact(pdf_signe, tmp_path):
    """Garde-fou B : un document signé n'est PAS touché (le retrait
    invaliderait la signature) — signalé, octets inchangés."""
    cible = tmp_path / "s.pdf"
    shutil.copyfile(pdf_signe, cible)
    avant = cible.read_bytes()

    infos = desarmement.desarmer_fichier(cible)

    assert infos["applique"] is False
    assert infos["verdict"] == "SKIPPED_SIGNED"
    assert "signé" in infos["motif"]
    assert cible.read_bytes() == avant  # aucune modification


def test_desarme_sans_contenu_actif_rien_a_retirer(scan_200dpi, tmp_path):
    cible = tmp_path / "propre.pdf"
    shutil.copyfile(scan_200dpi, cible)

    infos = desarmement.desarmer_fichier(cible)

    assert infos["applique"] is True
    assert infos["retire"] == []
    assert infos["verdict"] == "CLEAN"


def test_inspection_incomplete_refusee(tmp_path):
    cible = tmp_path / "incomplet.pdf"
    with pikepdf.Pdf.new() as pdf:
        pdf.add_blank_page().obj["/Annots"] = pikepdf.Array([42])
        pdf.save(cible)
    avant = cible.read_bytes()
    with pytest.raises(ValueError, match="PARTIAL"):
        desarmement.desarmer_fichier(cible)
    assert cible.read_bytes() == avant


def test_desarme_fichier_illisible_leve_fail_closed(fichier_non_pdf):
    """Fail-closed : un fichier qu'on ne sait pas ouvrir → ValueError, jamais
    un livrable qui se prétend désarmé à tort (l'API le traduit en 422)."""
    with pytest.raises(ValueError):
        desarmement.desarmer_fichier(fichier_non_pdf)


@pytest.mark.skipif(VERAPDF is None, reason="binaire verapdf absent")
def test_desarme_ne_ment_pas_sur_la_conformite_pdfa(scan_200dpi, tmp_path):
    """« Jamais de document menteur » : la re-sauvegarde du désarmement ne rompt
    pas la conformité PDF/A-2b. Mieux : un scan porteur de JavaScript,
    conformisé puis désarmé, PASSE veraPDF alors que la conformisation seule
    échouerait (PDF/A interdit le contenu actif — le désarmement rend le
    marqueur VRAI). Verrouille l'ordre worker conformiser → désarmer."""
    from app.moteur.compression import compresser

    arme = tmp_path / "arme.pdf"
    shutil.copyfile(scan_200dpi, arme)
    with pikepdf.open(arme, allow_overwriting_input=True) as pdf:
        pdf.Root.OpenAction = pikepdf.Dictionary(
            S=pikepdf.Name("/JavaScript"), JS=pikepdf.String("app.alert(1)")
        )
        pdf.save(arme)

    sortie = tmp_path / "out.pdf"
    compresser(arme, sortie, pdfa=True)
    infos = desarmement.desarmer_fichier(sortie)
    assert infos["retire"]  # le JS a bien été retiré → re-sauvegarde effectuée

    resultat = subprocess.run(
        [VERAPDF, "-f", "2b", "--format", "text", str(sortie)],
        capture_output=True, text=True, timeout=120,
    )
    assert resultat.stdout.strip().startswith("PASS")


# --------------------------------------------------------------- contrat API


def test_compresser_desarmer_rapporte_la_neutralisation(pdf_arme):
    """Chaîne complète : /compresser?desarmer=true → le worker compresse puis
    désarme, le rapport détaille ce qui a été retiré."""
    reponse = client.post(
        "/compresser?desarmer=true",
        files={"fichier": ("arme.pdf", pdf_arme.read_bytes(), "application/pdf")},
    )
    assert reponse.status_code == 200
    rapport = _rapport(reponse)
    assert rapport["taille_apres"] == len(reponse.content)
    assert rapport["gain_pct"] == round(100 * (1 - len(reponse.content) / pdf_arme.stat().st_size), 1)
    desarme = rapport["desarmement"]
    assert desarme["applique"] is True
    assert desarme["verdict"] == "SANITIZED"
    assert rapport["controles"]["contenu_cible"] == "PASSED"
    temps = rapport["timings_ms"]
    assert temps["dispatch"] >= temps["traitement"] > 0
    assert sum(temps[k] for k in ("transformation", "desarmement", "verification_finale",
                                    "comparaison_rendu")) == pytest.approx(temps["traitement"], abs=0.03)
    assert desarme["retire"]  # non vide
    # la sortie livrée est effectivement désarmée
    with pikepdf.open(_pdf(reponse)) as pdf:
        assert "/OpenAction" not in pdf.Root


def test_verification_finale_independante(pdf_arme):
    from app.moteur.rapport import Rapport
    from app.worker.enfant import _controler_sortie

    with pytest.raises(ValueError, match="pagination"):
        _controler_sortie(pdf_arme, Rapport("test", pages=2))
    with pytest.raises(ValueError, match="incomplet"):
        _controler_sortie(pdf_arme, Rapport("test", pages=1, desarmement={"applique": True}))


def test_compresser_sans_desarmer_ne_desarme_pas(pdf_arme):
    reponse = client.post(
        "/compresser",
        files={"fichier": ("arme.pdf", pdf_arme.read_bytes(), "application/pdf")},
    )
    assert reponse.status_code == 200
    assert _rapport(reponse)["desarmement"] is None
    # le contenu actif est toujours là (on n'a pas demandé le désarmement)
    with pikepdf.open(_pdf(reponse)) as pdf:
        assert "/OpenAction" in pdf.Root


def test_compresser_desarmer_document_signe_signale(pdf_signe):
    """Signé + desarmer=true : rendu intact, désarmement « ignoré » signalé,
    signature préservée."""
    reponse = client.post(
        "/compresser?desarmer=true",
        files={"fichier": ("signe.pdf", pdf_signe.read_bytes(), "application/pdf")},
    )
    assert reponse.status_code == 200
    desarme = _rapport(reponse)["desarmement"]
    assert desarme["applique"] is False
    assert "signé" in desarme["motif"]
    with pikepdf.open(_pdf(reponse)) as pdf:
        champs = pdf.Root.AcroForm.Fields
        assert any(str(c.get("/FT")) == "/Sig" and c.get("/V") is not None for c in champs)


def test_convertir_desarmer_aucun_contenu_actif(image_jpeg):
    """Cohérence : /convertir?desarmer=true reconstruit depuis l'image — rien à
    retirer (désarmement par construction)."""
    reponse = client.post(
        "/convertir?desarmer=true",
        files={"fichier": ("photo.jpg", image_jpeg.read_bytes(), "image/jpeg")},
    )
    assert reponse.status_code == 200
    desarme = _rapport(reponse)["desarmement"]
    assert desarme["applique"] is True
    assert desarme["retire"] == []
