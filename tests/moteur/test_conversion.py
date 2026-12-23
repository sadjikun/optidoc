"""Conversion images → PDF : fidélité, formats, mode PDF/A-1b."""

from __future__ import annotations

import shutil
import subprocess

import pytest
from pypdf import PdfReader

from app.moteur.conversion import convertir_en_pdf
from app.moteur.archivage import pdfa_declaree

VERAPDF = shutil.which("verapdf")


def test_jpeg_enveloppe_fidele(image_jpeg, tmp_path):
    sortie = tmp_path / "sortie.pdf"
    rapport = convertir_en_pdf(image_jpeg, sortie)
    assert rapport.action == "conversion jpg → PDF (A4)"
    assert rapport.pages == 1
    # enveloppe sans ré-encodage : le PDF ne pèse guère plus que le JPEG
    assert rapport.taille_apres < rapport.taille_avant * 1.1
    assert not rapport.avertissements
    assert len(PdfReader(sortie).pages) == 1


def test_orientation_page_suit_l_image(image_jpeg, tmp_path):
    # image portrait (1200×1600) → page A4 portrait
    sortie = tmp_path / "sortie.pdf"
    convertir_en_pdf(image_jpeg, sortie)
    boite = PdfReader(sortie).pages[0].mediabox
    assert float(boite.height) > float(boite.width)


def test_png_alpha_aplati(image_png_alpha, tmp_path):
    rapport = convertir_en_pdf(image_png_alpha, tmp_path / "sortie.pdf")
    assert any("aplatie" in a for a in rapport.avertissements)


def test_format_inconnu_refuse(tmp_path):
    document = tmp_path / "document.docx"
    document.write_bytes(b"peu importe")
    with pytest.raises(ValueError, match="non pris en charge"):
        convertir_en_pdf(document, tmp_path / "sortie.pdf")


def test_image_illisible_refusee(tmp_path):
    image = tmp_path / "cassee.jpg"
    image.write_bytes(b"pas un jpeg")
    with pytest.raises(ValueError, match="illisible"):
        convertir_en_pdf(image, tmp_path / "sortie.pdf")


# ----------------------------------------------------------------- PDF/A-1b


def test_pdfa_pose_le_marqueur(image_jpeg, tmp_path):
    sortie = tmp_path / "sortie.pdf"
    rapport = convertir_en_pdf(image_jpeg, sortie, pdfa=True)
    assert rapport.action == "conversion jpg → PDF/A-1b (A4)"
    assert pdfa_declaree(sortie) == "1B"


def test_pdfa_normalise_le_profil_icc(image_jpeg_icc, tmp_path):
    rapport = convertir_en_pdf(image_jpeg_icc, tmp_path / "sortie.pdf", pdfa=True)
    assert any("sRGB" in a for a in rapport.avertissements)
    assert any("ré-encodé" in a for a in rapport.avertissements)


def test_mode_normal_ne_reencode_pas_malgre_l_icc(image_jpeg_icc, tmp_path):
    rapport = convertir_en_pdf(image_jpeg_icc, tmp_path / "sortie.pdf")
    assert not rapport.avertissements  # fidélité : profil laissé tel quel


@pytest.mark.skipif(VERAPDF is None, reason="binaire verapdf absent")
@pytest.mark.parametrize("fixture", ["image_jpeg", "image_jpeg_icc", "image_png_alpha"])
def test_verapdf_valide_1b(fixture, request, tmp_path):
    sortie = tmp_path / "sortie.pdf"
    convertir_en_pdf(request.getfixturevalue(fixture), sortie, pdfa=True)
    resultat = subprocess.run(
        [VERAPDF, "-f", "1b", "--format", "text", str(sortie)],
        capture_output=True, text=True, timeout=120,
    )
    assert resultat.stdout.strip().startswith("PASS")
