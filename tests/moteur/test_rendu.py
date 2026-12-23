"""Vérification perceptuelle de rendu : mesure et filet moteur."""

from __future__ import annotations

import io
import shutil
from pathlib import Path

import pikepdf
import pytest
from PIL import Image

from app.moteur import compression as moteur
from app.moteur.compression import compresser
from app.moteur.rendu import SEUIL_ECART_TUILE, pire_ecart


def _noircir_plus_grosse_image(source: Path, cible: Path) -> None:
    """Corruption réaliste : la plus grosse image devient un pavé noir —
    structurellement valide, visuellement détruite."""
    with pikepdf.open(source) as pdf:
        images = []
        for page in pdf.pages:
            xobjets = page.get("/Resources", {}).get("/XObject", {})
            for cle in xobjets.keys():
                objet = xobjets[cle]
                if objet.get("/Subtype") == pikepdf.Name("/Image"):
                    images.append(objet)
        image = max(images, key=lambda o: int(o.Width) * int(o.Height))
        pave = Image.new("RGB", (int(image.Width), int(image.Height)), (0, 0, 0))
        tampon = io.BytesIO()
        pave.save(tampon, format="JPEG", quality=50)
        image.write(tampon.getvalue(), filter=pikepdf.Name("/DCTDecode"))
        image.ColorSpace = pikepdf.Name("/DeviceRGB")
        image.BitsPerComponent = 8
        pdf.save(cible)


def test_document_identique_ecart_nul(scan_200dpi):
    ecarts = pire_ecart(scan_200dpi, scan_200dpi)
    assert ecarts["ecart_tuile"] == 0.0
    assert ecarts["pages_verifiees"] == 1


def test_compression_legitime_sous_le_seuil(scan_200dpi, tmp_path):
    sortie = tmp_path / "sortie.pdf"
    compresser(scan_200dpi, sortie)
    ecarts = pire_ecart(scan_200dpi, sortie)
    assert ecarts["ecart_tuile"] < SEUIL_ECART_TUILE


def test_corruption_explose_le_seuil(scan_200dpi, tmp_path):
    corrompu = tmp_path / "corrompu.pdf"
    _noircir_plus_grosse_image(scan_200dpi, corrompu)
    ecarts = pire_ecart(scan_200dpi, corrompu)
    assert ecarts["ecart_tuile"] > SEUIL_ECART_TUILE * 3  # marge nette
    assert ecarts["page"] == 1


def test_moteur_refuse_un_candidat_visuellement_detruit(scan_200dpi, tmp_path, monkeypatch):
    """Si la passe images produisait un résultat corrompu (structurellement
    valide !), le filet perceptuel doit l'attraper → repli, jamais livré."""

    def passe_sabotee(entree: Path, sortie: Path, dpi: int, placements=None) -> dict:
        _noircir_plus_grosse_image(entree, sortie)
        return {"remplacees": 1}

    monkeypatch.setattr(moteur, "_sous_echantillonner", passe_sabotee)
    sortie = tmp_path / "sortie.pdf"
    rapport = compresser(scan_200dpi, sortie)

    assert any("rendu visuel anormal" in a for a in rapport.avertissements)
    # le livrable vient du repli (sans perte ou intact), pas de la passe sabotée
    assert "sous-échantillonnage" not in rapport.action
    ecarts = pire_ecart(scan_200dpi, sortie)
    assert ecarts["ecart_tuile"] < SEUIL_ECART_TUILE


def test_echantillonnage_des_gros_documents(scan_200dpi, tmp_path):
    """Au-delà du plafond, on échantillonne — première et dernière incluses."""
    gros = tmp_path / "gros.pdf"
    with pikepdf.open(scan_200dpi) as pdf:
        for _ in range(30):
            pdf.pages.append(pdf.pages[0])
        pdf.save(gros)
    copie = tmp_path / "copie.pdf"
    shutil.copyfile(gros, copie)
    ecarts = pire_ecart(gros, copie)
    assert ecarts["pages_total"] == 31
    assert ecarts["pages_verifiees"] <= 20


# ------------------------------------------------- contrôle du fichier livré


def _illisible(*_a, **_k):
    raise RuntimeError("affichage impossible (simulé)")


def test_candidat_qui_ne_s_affiche_pas_est_rejete(scan_200dpi, tmp_path, monkeypatch):
    from app.moteur import rendu, verification

    candidat = tmp_path / "c.pdf"
    shutil.copyfile(scan_200dpi, candidat)
    vrai = rendu.pire_ecart

    def echoue_sur_candidat(avant, apres, *a, **k):
        return _illisible() if apres == candidat else vrai(avant, apres, *a, **k)

    monkeypatch.setattr(rendu, "pire_ecart", echoue_sur_candidat)
    with pytest.raises(RuntimeError, match="pas le fichier produit"):
        verification.verifier_rendu(scan_200dpi, candidat)
    monkeypatch.setattr(rendu, "pire_ecart", _illisible)  # l'original non plus
    verification.verifier_rendu(scan_200dpi, candidat)


def _livrer(entree, tmp_path, *, desarmer=True, operation="compresser"):
    from app.worker.enfant import _traiter

    return _traiter(operation, entree, tmp_path / "livre.pdf", False, None, desarmer)


def test_alteration_apres_la_compression_est_vue(scan_200dpi, tmp_path, monkeypatch):
    """Le désarmement réécrit après la vérification du moteur : si LUI abîme
    l'image, le rapport doit le dire (l'ancien code livrait sans un mot)."""
    from app.api.decision import motifs_revue
    from app.moteur import desarmement

    vrai = desarmement.desarmer_fichier

    def abime(chemin):
        verdict = vrai(chemin)
        _noircir_plus_grosse_image(chemin, chemin.with_name("noir.pdf"))
        chemin.with_name("noir.pdf").replace(chemin)
        return verdict

    assert _livrer(scan_200dpi, tmp_path).controles["rendu"] == "PASSED"
    monkeypatch.setattr(desarmement, "desarmer_fichier", abime)
    rapport = _livrer(scan_200dpi, tmp_path)
    assert rapport.controles["rendu"] == "DIFFERENT"
    codes = [m["code"] for m in motifs_revue(rapport.resume(), False, True, None)]
    assert codes == ["RENDU_DIFFERENT"]


def _se_tue(*_a, **_k):
    import os
    os.kill(os.getpid(), 9)


@pytest.mark.parametrize("panne", [_illisible, _se_tue, lambda *a, **k: __import__("time").sleep(60)],
                         ids=["erreur", "plantage", "blocage"])
def test_comparaison_impossible_est_dite(scan_200dpi, tmp_path, monkeypatch, panne):
    from app.api.decision import motifs_revue
    from app.moteur import rendu

    monkeypatch.setattr("app.moteur.compression.verifier_rendu", lambda *_: None)
    monkeypatch.setattr(rendu, "pire_ecart", panne)
    monkeypatch.setattr(rendu, "_DELAI_FINAL_S", 1)
    rapport = _livrer(scan_200dpi, tmp_path)
    assert rapport.controles["rendu"] == "UNAVAILABLE"
    assert (tmp_path / "livre.pdf").stat().st_size  # le document sort quand même
    codes = [m["code"] for m in motifs_revue(rapport.resume(), False, True, None)]
    assert codes == ["RENDU_NON_VERIFIE"]


def test_couverture_finale_bornee_par_le_temps():
    from app.moteur.rendu import _ordre

    assert _ordre(7, 200) == list(range(7))
    assert sorted(_ordre(190, 200)) == list(range(190))
    longue = _ordre(3000, 200)
    assert len(longue) == 200 and {0, 2999} <= set(longue[:20])


# --------------------------------------------- ce que le rapport dit avoir fait


def test_rapport_sans_contradiction(pdf_deja_optimise, image_jpeg, tmp_path):
    intact = _livrer(pdf_deja_optimise, tmp_path, desarmer=False)
    assert intact.controles["rendu"] == "IDENTICAL"
    assert intact.action.endswith("fichier rendu intact")
    # Table des références abîmée, sans désarmement : réparé, donc pas « intact ».
    casse = tmp_path / "casse.pdf"
    octets = pdf_deja_optimise.read_bytes()
    debut = octets.rindex(b"startxref")
    casse.write_bytes(octets[:debut] + b"startxref\n7\n%%EOF\n")
    repare = _livrer(casse, tmp_path, desarmer=False)
    assert [(t["nom"], t["statut"]) for t in repare.transformations] == [
        ("COMPRESSION", "NOT_RETAINED"), ("REPARATION", "APPLIED")]
    assert "intact" not in repare.action
    image = _livrer(image_jpeg, tmp_path, operation="normaliser_image")
    assert [t["nom"] for t in image.transformations] == ["CONVERSION", "COMPRESSION", "DESARMEMENT"]
    assert image.controles["rendu"] == "PASSED" and image.controles["rendu_pages_comparees"] == 1
    assert not (tmp_path / "converti.pdf").exists()
