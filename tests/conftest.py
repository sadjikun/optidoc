"""Fixtures synthétiques de la suite pytest.

Règle absolue : aucun document réel. Tout document de test est fabriqué ici,
à la volée, avec les bibliothèques du produit.
"""

from __future__ import annotations

import io
from pathlib import Path

import img2pdf
import pikepdf
import pytest
from PIL import Image

_A4_PT = (img2pdf.mm_to_pt(210), img2pdf.mm_to_pt(297))


def _jpeg_bruite(largeur: int, hauteur: int, qualite: int) -> bytes:
    """JPEG « façon scan » : bruit gaussien, incompressible sans perte —
    le sous-échantillonnage et le ré-encodage q40 y gagnent de façon fiable."""
    image = Image.effect_noise((largeur, hauteur), 60).convert("RGB")
    tampon = io.BytesIO()
    image.save(tampon, format="JPEG", quality=qualite)
    return tampon.getvalue()


def _pdf_pleine_page(octets_jpeg: bytes, chemin: Path) -> Path:
    chemin.write_bytes(
        img2pdf.convert(octets_jpeg, layout_fun=img2pdf.get_layout_fun(_A4_PT))
    )
    return chemin


@pytest.fixture(scope="session")
def dossier_fixtures(tmp_path_factory) -> Path:
    return tmp_path_factory.mktemp("documents")


@pytest.fixture(scope="session")
def scan_200dpi(dossier_fixtures) -> Path:
    """Scan synthétique : image bruitée 1654×2339 posée pleine page A4
    → ~200 dpi effectifs, le moteur doit sous-échantillonner à 150."""
    return _pdf_pleine_page(
        _jpeg_bruite(1654, 2339, qualite=95), dossier_fixtures / "scan_200dpi.pdf"
    )


@pytest.fixture(scope="session")
def pdf_deja_optimise(dossier_fixtures) -> Path:
    """Document sans gain possible : image déjà à 150 dpi ET plus compressée
    (q30) que ce que produit le moteur (q40) → doit ressortir intact."""
    return _pdf_pleine_page(
        _jpeg_bruite(1240, 1754, qualite=30), dossier_fixtures / "deja_optimise.pdf"
    )


@pytest.fixture(scope="session")
def pdf_chiffre(scan_200dpi, dossier_fixtures) -> Path:
    chemin = dossier_fixtures / "chiffre.pdf"
    with pikepdf.open(scan_200dpi) as pdf:
        pdf.save(chemin, encryption=pikepdf.Encryption(owner="secret", user="secret"))
    return chemin


@pytest.fixture(scope="session")
def pdf_signe(scan_200dpi, dossier_fixtures) -> Path:
    """Champ /Sig REMPLI (structure que détecte le moteur, sans
    validité cryptographique)."""
    chemin = dossier_fixtures / "signe.pdf"
    with pikepdf.open(scan_200dpi) as pdf:
        valeur = pdf.make_indirect(
            pikepdf.Dictionary(Type=pikepdf.Name("/Sig"), Filter=pikepdf.Name("/Adobe.PPKLite"),
                               ByteRange=pikepdf.Array([0, 100, 200, 100]),
                               Contents=pikepdf.String(b"\x30\x82signature"))
        )
        champ = pdf.make_indirect(
            pikepdf.Dictionary(FT=pikepdf.Name("/Sig"), T=pikepdf.String("Signature1"), V=valeur)
        )
        pdf.Root.AcroForm = pdf.make_indirect(
            pikepdf.Dictionary(Fields=pikepdf.Array([champ]), SigFlags=3)
        )
        pdf.save(chemin)
    return chemin


@pytest.fixture(scope="session")
def pdf_marque_pdfa(scan_200dpi, dossier_fixtures) -> Path:
    """Scan déclaré PDF/A-2B (marqueur XMP seul — c'est la déclaration que
    lit la détection, pas la conformité réelle)."""
    chemin = dossier_fixtures / "marque_pdfa.pdf"
    with pikepdf.open(scan_200dpi) as pdf:
        with pdf.open_metadata() as meta:
            meta["pdfaid:part"] = "2"
            meta["pdfaid:conformance"] = "B"
        pdf.save(chemin)
    return chemin


@pytest.fixture(scope="session")
def pdf_avec_polices(dossier_fixtures) -> Path:
    """Page blanche portant une ressource /Font : hors périmètre de la
    conformisation PDF/A (frontière « sans police »)."""
    chemin = dossier_fixtures / "avec_polices.pdf"
    pdf = pikepdf.Pdf.new()
    page = pdf.add_blank_page(page_size=(595, 842))
    police = pdf.make_indirect(
        pikepdf.Dictionary(
            Type=pikepdf.Name("/Font"),
            Subtype=pikepdf.Name("/Type1"),
            BaseFont=pikepdf.Name("/Helvetica"),
        )
    )
    page.Resources = pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=police))
    pdf.save(chemin)
    return chemin


@pytest.fixture(scope="session")
def pdf_page_blanche(dossier_fixtures) -> Path:
    chemin = dossier_fixtures / "page_blanche.pdf"
    pdf = pikepdf.Pdf.new()
    pdf.add_blank_page(page_size=(595, 842))
    pdf.save(chemin)
    return chemin


@pytest.fixture(scope="session")
def fichier_non_pdf(dossier_fixtures) -> Path:
    chemin = dossier_fixtures / "pas_un.pdf"
    chemin.write_bytes(b"ceci n'est pas un PDF")
    return chemin


# ------------------------------------------------------------------- images


@pytest.fixture(scope="session")
def image_jpeg(dossier_fixtures) -> Path:
    chemin = dossier_fixtures / "photo.jpg"
    chemin.write_bytes(_jpeg_bruite(1200, 1600, qualite=85))
    return chemin


@pytest.fixture(scope="session")
def image_jpeg_icc(dossier_fixtures) -> Path:
    """JPEG portant un profil ICC v4 (littleCMS), comme une photo de
    smartphone — le mode PDF/A doit le normaliser sRGB."""
    from PIL import ImageCms

    chemin = dossier_fixtures / "photo_icc.jpg"
    image = Image.effect_noise((800, 1100), 60).convert("RGB")
    profil = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
    image.save(chemin, format="JPEG", quality=85, icc_profile=profil)
    return chemin


@pytest.fixture(scope="session")
def image_png_alpha(dossier_fixtures) -> Path:
    chemin = dossier_fixtures / "logo.png"
    image = Image.new("RGBA", (400, 300), (200, 30, 30, 128))
    image.save(chemin, format="PNG")
    return chemin


def _dans_ce_processus(operation, entree, sortie, pdfa, taille_cible, desarmer):
    from app.worker import enfant

    rapport = enfant._traiter(operation, entree, sortie, pdfa, taille_cible, desarmer)
    return {"statut": "ok", "rapport": rapport.resume()}


@pytest.fixture
def sans_fork(monkeypatch):
    """Le worker n'a qu'un fil d'exécution, pytest plusieurs : macOS y interdit
    de charger pdfium après un `fork`. Ici, tout se passe dans ce processus."""
    from app.api import transport
    from app.moteur import a_part, contenu, rendu

    for module in (a_part, contenu, rendu):
        monkeypatch.setattr(module, "executer", lambda mesure, arguments, _: mesure(*arguments))
    monkeypatch.setattr(transport, "executer", _dans_ce_processus)
