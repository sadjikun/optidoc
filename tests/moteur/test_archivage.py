"""Conformisation PDF/A-2b : frontière « sans police » et pose des marqueurs.

La conformité réelle est jugée par veraPDF quand le binaire est présent
(dev/CI locale) ; sans lui, on vérifie au moins la structure posée.
"""

from __future__ import annotations

import shutil
import subprocess

import pikepdf
import pytest

from app.moteur.archivage import conformiser_pdfa2b, motif_non_conformisable, pdfa_declaree
from app.moteur.compression import compresser

VERAPDF = shutil.which("verapdf")


def _verapdf_passe(chemin, profil: str) -> bool:
    resultat = subprocess.run(
        [VERAPDF, "-f", profil, "--format", "text", str(chemin)],
        capture_output=True, text=True, timeout=120,
    )
    return resultat.stdout.strip().startswith("PASS")


def test_scan_est_conformisable(scan_200dpi):
    assert motif_non_conformisable(scan_200dpi) is None


def test_polices_hors_perimetre(pdf_avec_polices):
    motif = motif_non_conformisable(pdf_avec_polices)
    assert motif is not None and "polices" in motif


def test_conformiser_pose_marqueur_et_output_intent(scan_200dpi, tmp_path):
    sortie = tmp_path / "a2b.pdf"
    conformiser_pdfa2b(scan_200dpi, sortie)
    assert pdfa_declaree(sortie) == "2B"
    with pikepdf.open(sortie) as pdf:
        intentions = pdf.Root.OutputIntents
        assert len(intentions) == 1
        assert intentions[0].S == pikepdf.Name("/GTS_PDFA1")
        assert intentions[0].DestOutputProfile.N == 3


def test_compresser_pdfa_conformise(scan_200dpi, tmp_path):
    sortie = tmp_path / "sortie.pdf"
    rapport = compresser(scan_200dpi, sortie, pdfa=True)
    assert rapport.action.endswith("+ conformisation PDF/A-2b")
    assert pdfa_declaree(sortie) == "2B"


def test_compresser_pdfa_refus_motive_sur_polices(pdf_avec_polices, tmp_path):
    sortie = tmp_path / "sortie.pdf"
    rapport = compresser(pdf_avec_polices, sortie, pdfa=True)
    assert any("non archivable" in a and "polices" in a for a in rapport.avertissements)
    assert pdfa_declaree(sortie) is None


def test_compresser_pdfa_jamais_sur_signe(pdf_signe, tmp_path):
    sortie = tmp_path / "sortie.pdf"
    rapport = compresser(pdf_signe, sortie, pdfa=True)
    assert rapport.action == "document signé — rendu intact"
    assert any("sans invalider la signature" in a for a in rapport.avertissements)
    assert pdfa_declaree(sortie) is None


def test_compresser_pdfa_intact_conformise_quand_meme(pdf_deja_optimise, tmp_path):
    sortie = tmp_path / "sortie.pdf"
    rapport = compresser(pdf_deja_optimise, sortie, pdfa=True)
    assert "intact" not in rapport.action  # la conformisation l'a réécrit
    assert rapport.action.endswith("+ conformisation PDF/A-2b")
    assert pdfa_declaree(sortie) == "2B"


@pytest.mark.skipif(VERAPDF is None, reason="binaire verapdf absent")
def test_verapdf_valide_la_conformisation(scan_200dpi, tmp_path):
    sortie = tmp_path / "sortie.pdf"
    compresser(scan_200dpi, sortie, pdfa=True)
    assert _verapdf_passe(sortie, "2b")


def _panne(*_args, **_kwargs):
    raise RuntimeError("panne simulée")


def test_conformisation_echouee_ne_laisse_pas_l_ancien_marqueur(
    pdf_marque_pdfa, tmp_path, monkeypatch
):
    """Entrée déjà PDF/A, recompressée, puis conformisation en échec : la copie
    n'est plus conforme et ne doit plus se déclarer PDF/A."""
    monkeypatch.setattr("app.moteur.compression.conformiser_pdfa2b", _panne)
    sortie = tmp_path / "sortie.pdf"
    rapport = compresser(pdf_marque_pdfa, sortie, pdfa=True)
    assert rapport.taille_apres < rapport.taille_avant  # bien une copie modifiée
    assert pdfa_declaree(sortie) is None
    assert any("conformisation PDF/A-2b échouée" in a for a in rapport.avertissements)
    assert any("marqueur d'archivage retiré" in a for a in rapport.avertissements)
