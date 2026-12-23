"""Unités et comportements du moteur de compression.

Couvre le contrat produit : analyse, plancher/paliers, garde-fou de gain,
signatures, PDF/A entrant, invariants — sur documents synthétiques.
"""

from __future__ import annotations

import hashlib
import subprocess
import time
from dataclasses import dataclass

import pytest
from hypothesis import assume, given, settings, strategies as st

from app.moteur.compression import (
    DELAI_ESSAI_S,
    DELAI_MAX_S,
    GAIN_MINIMAL,
    PLANCHER_LISIBILITE_DPI,
    classer,
    compresser,
)
from app.moteur.analyse import _dpi_image, analyser
from app.moteur.archivage import pdfa_declaree

# ------------------------------------------------------------------- unités


def test_dpi_image_nominal():
    # 1000×2000 px sur 5×10 pouces → 200 dpi sur chaque axe
    assert _dpi_image(1000, 2000, 5.0, 10.0) == pytest.approx(200.0)


def test_dpi_image_page_tournee():
    # page en paysage : l'appariement croisé doit retrouver ~200 dpi
    assert _dpi_image(1000, 2000, 10.0, 5.0) == pytest.approx(200.0)


def test_analyser_scan(scan_200dpi):
    pages, dpi, avertissements, signe = analyser(scan_200dpi)
    assert pages == 1
    assert dpi == pytest.approx(200, abs=5)
    assert not signe


def test_analyser_page_sans_image(pdf_page_blanche):
    pages, dpi, avertissements, signe = analyser(pdf_page_blanche)
    assert pages == 1
    assert dpi is None
    assert any("sans image" in a for a in avertissements)


def test_analyser_chiffre_refuse(pdf_chiffre):
    with pytest.raises(ValueError, match="chiffré"):
        analyser(pdf_chiffre)


def test_analyser_non_pdf_refuse(fichier_non_pdf):
    with pytest.raises(ValueError, match="illisible"):
        analyser(fichier_non_pdf)


def test_analyser_detecte_signature(pdf_signe):
    *_, signe = analyser(pdf_signe)
    assert signe


# ------------------------------------------------- comportements du moteur


def test_compression_scan_au_plancher(scan_200dpi, tmp_path):
    rapport = compresser(scan_200dpi, tmp_path / "sortie.pdf")
    assert rapport.dpi_final == PLANCHER_LISIBILITE_DPI
    assert rapport.gain > GAIN_MINIMAL
    assert "sous-échantillonnage" in rapport.action
    # la sortie doit rester un PDF lisible d'une page
    pages, *_ = analyser(tmp_path / "sortie.pdf")
    assert pages == 1


def test_jamais_de_degradation_sans_gain(pdf_deja_optimise, tmp_path):
    rapport = compresser(pdf_deja_optimise, tmp_path / "sortie.pdf")
    assert "intact" in rapport.action
    assert rapport.taille_apres == rapport.taille_avant


def test_cible_atteignable_sans_palier(scan_200dpi, tmp_path):
    rapport = compresser(scan_200dpi, tmp_path / "sortie.pdf", taille_cible_mo=50)
    assert rapport.dpi_final == PLANCHER_LISIBILITE_DPI
    assert not any("qualité réduite" in a for a in rapport.avertissements)


def test_cible_inatteignable_garde_la_version_lisible(scan_200dpi, tmp_path):
    rapport = compresser(scan_200dpi, tmp_path / "sortie.pdf", taille_cible_mo=0.01)
    # dégrader ne ferait pas tenir la cible : on ne dégrade pas
    assert rapport.dpi_final == PLANCHER_LISIBILITE_DPI
    assert not any("qualité réduite" in a for a in rapport.avertissements)
    assert any("inatteignable" in a for a in rapport.avertissements)
    assert 0 < rapport.taille_apres < rapport.taille_avant


def _tailles(monkeypatch, tailles: dict[int, int], refuses: tuple[int, ...] = ()):
    """Passe images simulée : le fichier produit à N dpi pèse `tailles[N]`."""
    def passe(entree, sortie, dpi, placements=None):
        octets = entree.read_bytes()
        sortie.write_bytes(octets[:tailles[dpi]].ljust(tailles[dpi], b" "))
        return {"remplacees": 1, "dpi": dpi}

    def controle(_ctx, tentative):
        if tentative.dpi_final in refuses:
            raise RuntimeError("refusé (simulé)")

    monkeypatch.setattr("app.moteur.compression._sous_echantillonner", passe)
    monkeypatch.setattr("app.moteur.compression._verifier_candidat", controle)


@pytest.mark.parametrize("tailles,refuses,attendu", [
    ({150: 9_000, 120: 7_000, 100: 6_000}, (), 120),        # le premier qui tient suffit
    ({150: 9_000, 120: 8_500, 100: 8_800}, (), 150),        # inversion : aucun ne tient
    ({150: 9_000, 120: 7_000, 100: 6_000}, (120,), 100),    # un palier refusé n'arrête rien
    ({150: 9_000, 120: 7_000, 100: 6_000}, (120, 100), 150),
])
def test_choix_du_palier(scan_200dpi, tmp_path, monkeypatch, tailles, refuses, attendu):
    _tailles(monkeypatch, tailles, refuses)
    rapport = compresser(scan_200dpi, tmp_path / "s.pdf", taille_cible_mo=0.008)
    assert rapport.dpi_final == attendu
    assert rapport.taille_apres == tailles[attendu]


def test_petit_gain_garde_s_il_fait_tenir_la_cible(scan_200dpi, tmp_path, monkeypatch):
    taille = scan_200dpi.stat().st_size
    _tailles(monkeypatch, dict.fromkeys((150, 120, 100), int(taille * 0.98)))
    monkeypatch.setattr("app.moteur.compression._optimiser_sans_perte",
                        lambda e, s, *_: s.write_bytes(e.read_bytes()))
    sans = compresser(scan_200dpi, tmp_path / "a.pdf")
    assert sans.transformations[0]["raison"] == "INSUFFICIENT_GAIN"
    avec = compresser(scan_200dpi, tmp_path / "b.pdf", taille_cible_mo=taille * 0.99 / 1e6)
    assert avec.transformations[0]["statut"] == "APPLIED"
    assert avec.taille_apres < taille


def test_document_signe_rendu_intact(pdf_signe, tmp_path):
    sortie = tmp_path / "sortie.pdf"
    rapport = compresser(pdf_signe, sortie)
    assert rapport.action == "document signé — rendu intact"
    assert any("signature" in a for a in rapport.avertissements)
    # intact = à l'octet près, la signature reste vérifiable
    assert hashlib.sha256(sortie.read_bytes()).digest() == hashlib.sha256(
        pdf_signe.read_bytes()
    ).digest()


def test_page_blanche_ne_plante_pas(pdf_page_blanche, tmp_path):
    rapport = compresser(pdf_page_blanche, tmp_path / "sortie.pdf")
    assert rapport.pages == 1
    assert (tmp_path / "sortie.pdf").exists()


# --------------------------------------------------------- PDF/A en entrée


def test_pdfa_marqueur_retire_si_recompresse(pdf_marque_pdfa, tmp_path):
    sortie = tmp_path / "sortie.pdf"
    rapport = compresser(pdf_marque_pdfa, sortie)
    assert rapport.gain > GAIN_MINIMAL
    assert any("marqueur d'archivage retiré" in a for a in rapport.avertissements)
    assert pdfa_declaree(sortie) is None


def test_pdfa_marqueur_conserve_si_intact(pdf_deja_optimise, dossier_fixtures, tmp_path):
    import pikepdf

    entree = dossier_fixtures / "deja_optimise_marque.pdf"
    with pikepdf.open(pdf_deja_optimise) as pdf:
        with pdf.open_metadata() as meta:
            meta["pdfaid:part"] = "2"
            meta["pdfaid:conformance"] = "B"
        pdf.save(entree)

    sortie = tmp_path / "sortie.pdf"
    rapport = compresser(entree, sortie)
    assert "intact" in rapport.action
    assert pdfa_declaree(sortie) == "2B"
    assert not any("PDF/A" in a for a in rapport.avertissements)


def test_palier_refuse_ne_laisse_pas_de_trace(scan_200dpi, tmp_path, monkeypatch):
    """Version dégradée rejetée à la vérification : le rapport décrit le
    fichier livré, pas celui qu'on a jeté."""
    def rendu_detruit(*_args):
        raise ValueError("rendu détruit (simulé)")

    monkeypatch.setattr("app.moteur.compression.verifier_rendu", rendu_detruit)
    rapport = compresser(scan_200dpi, tmp_path / "s.pdf", taille_cible_mo=0.001)
    assert rapport.dpi_final == rapport.dpi_effectif
    assert not any("qualité réduite" in a for a in rapport.avertissements)
    assert any("vérification d'intégrité échouée" in a for a in rapport.avertissements)


# ------------------------------------------- aucune meilleure version écartée


@given(st.lists(st.tuples(st.integers(1, 6), st.sampled_from((None, 100, 120, 150)), st.booleans()),
                max_size=6))
@settings(max_examples=3000, deadline=None)
def test_aucune_version_fidele_n_est_meilleure_que_la_retenue(versions):
    """(taille, résolution après perte ou None si sans perte, fidèle au document)."""
    @dataclass(frozen=True)
    class Version:
        taille: int
        dpi: int | None
        fidele: bool

        @property
        def images(self):
            return None if self.dpi is None else {}

        @property
        def qualite(self):
            return self.dpi or 10_000

    versions = [Version(*v) for v in versions]
    # Le moteur ne met jamais deux résolutions en concurrence dans un même classement.
    assume(len({v.dpi for v in versions if v.dpi}) <= 1)
    retenue = next((v for v in classer(versions) if v.fidele), None)
    fideles = [v for v in versions if v.fidele]
    assert (retenue is None) == (not fideles)
    for v in fideles:
        assert not (v.taille <= retenue.taille and v.qualite >= retenue.qualite
                    and (v.taille, v.qualite) != (retenue.taille, retenue.qualite))


@pytest.mark.parametrize("images,sans_perte,infidele,attendue", [
    (7_000, 8_000, None, "DOWNSAMPLED"),
    (8_000, 7_000, None, "LOSSLESS"),          # la passe images gagnait assez : jamais comparée avant
    (7_000, 7_000, None, "LOSSLESS"),          # même poids : garder les images d'origine
    (7_000, 8_000, "DOWNSAMPLED", "LOSSLESS"),
    (8_000, 7_000, "LOSSLESS", "DOWNSAMPLED"),  # avant : les deux versions étaient perdues
])
def test_la_plus_legere_des_versions_fideles(scan_200dpi, tmp_path, monkeypatch, images, sans_perte,
                                             infidele, attendue):
    _tailles(monkeypatch, {150: images})

    def controle(_ctx, tentative):
        if tentative.methode == infidele:
            raise RuntimeError("infidèle (simulé)")

    monkeypatch.setattr("app.moteur.compression._verifier_candidat", controle)
    monkeypatch.setattr("app.moteur.compression._optimiser_sans_perte",
                        lambda e, s, *_: s.write_bytes(b"x" * sans_perte))
    rapport = compresser(scan_200dpi, tmp_path / "s.pdf")
    assert rapport.transformations[0]["methode"] == attendue
    assert rapport.taille_apres == (sans_perte if attendue == "LOSSLESS" else images)


@pytest.mark.parametrize("images,infidele,attendue,delais", [
    (7_000, None, "DOWNSAMPLED", [DELAI_ESSAI_S]),                       # prête : on n'attend pas
    (7_000, "DOWNSAMPLED", "LOSSLESS", [DELAI_ESSAI_S, DELAI_MAX_S]),    # seule issue : on attend
    (10 ** 9, None, "LOSSLESS", [DELAI_MAX_S]),
])
def test_un_essai_lent_ne_retarde_pas_une_piece_prete(scan_200dpi, tmp_path, monkeypatch, images,
                                                      infidele, attendue, delais):
    """qpdf a besoin de 60 s : seulement si rien d'autre n'est livrable."""
    _tailles(monkeypatch, {150: images})
    demandes = []

    def lent(entree, sortie, delai_s=DELAI_MAX_S):
        demandes.append(delai_s)
        if delai_s < 60:
            raise subprocess.TimeoutExpired("qpdf", delai_s)
        sortie.write_bytes(b"x" * 6_000)

    def controle(_ctx, tentative):
        if tentative.methode == infidele:
            raise RuntimeError("infidèle (simulé)")

    monkeypatch.setattr("app.moteur.compression._optimiser_sans_perte", lent)
    monkeypatch.setattr("app.moteur.compression._verifier_candidat", controle)
    rapport = compresser(scan_200dpi, tmp_path / "s.pdf")
    assert rapport.transformations[0]["methode"] == attendue
    assert demandes == delais
    assert not any("sans perte" in a for a in rapport.avertissements)


def test_le_delai_de_l_essai_arrete_vraiment_qpdf(scan_200dpi, tmp_path, monkeypatch):
    faux = tmp_path / "qpdf"
    faux.write_text("#!/bin/sh\nexec sleep 30\n")
    faux.chmod(0o755)
    monkeypatch.setattr("app.moteur.compression.QPDF", str(faux))
    monkeypatch.setattr("app.moteur.compression.DELAI_ESSAI_S", 0.3)
    debut = time.monotonic()
    rapport = compresser(scan_200dpi, tmp_path / "s.pdf")
    assert rapport.transformations[0]["methode"] == "DOWNSAMPLED"
    assert time.monotonic() - debut < 10
