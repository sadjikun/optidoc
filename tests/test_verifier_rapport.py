"""L'outil accepte les vrais rapports, et voit chaque affirmation fausse."""

from __future__ import annotations

import copy
import json
import subprocess
import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.api.application import app
from app.commun import contrat
from app.outils import verifier_rapport

client = TestClient(app)


@pytest.fixture(scope="module")
def traiter(tmp_path_factory):
    def faire(source: Path, profil: str = "kyc"):
        dossier = tmp_path_factory.mktemp("piece")
        reponse = client.post("/v1/normaliser", params={"profil": profil},
                              files={"fichier": (source.name, source.read_bytes())})
        assert reponse.status_code == 200, reponse.text
        (dossier / "recu.pdf").write_bytes(reponse.content)
        return source, dossier / "recu.pdf", json.loads(reponse.headers["X-OptiDoc-Rapport"])
    return faire


@pytest.fixture(scope="module")
def pdf_abime(scan_200dpi, dossier_fixtures):
    chemin = dossier_fixtures / "abime.pdf"
    octets = scan_200dpi.read_bytes()
    chemin.write_bytes(octets[:octets.rindex(b"startxref")] + b"startxref\n7\n%%EOF\n")
    return chemin


@pytest.mark.parametrize("profil", contrat.PROFILS)
@pytest.mark.parametrize("piece", ["scan_200dpi", "pdf_deja_optimise", "pdf_signe", "pdf_marque_pdfa",
                                   "pdf_avec_polices", "pdf_abime", "image_jpeg", "image_png_alpha"])
def test_vrai_rapport_accepte(piece, profil, traiter, request, sans_fork):
    assert verifier_rapport.ecarts(*traiter(request.getfixturevalue(piece), profil)) == []


def test_image_verifiee_plus_tard(traiter, tmp_path, sans_fork):
    """Photo déjà légère, livrée telle que convertie : la conversion porte sa date,
    la refaire une seconde après donne d'autres octets."""
    from PIL import Image

    photo = tmp_path / "legere.jpg"
    Image.effect_noise((400, 600), 60).convert("RGB").save(photo, quality=15)
    piece = traiter(photo, "optimisation")
    assert piece[2]["controles"]["rendu"] == "IDENTICAL"
    time.sleep(1.1)
    assert verifier_rapport.ecarts(*piece) == []


@pytest.mark.parametrize("piece", ["scan_200dpi", "pdf_signe"])
def test_chaque_affirmation_fausse_est_vue(piece, traiter, request, sans_fork):
    original, recu, vrai = traiter(request.getfixturevalue(piece))
    faussetes = [("identique_original",), ("document_signe",), ("taille_avant",), ("taille_apres",),
                 ("gain_pct",), ("pages",), ("decision",), ("motifs",), ("empreintes", "entree_sha256"),
                 ("empreintes", "sortie_sha256"), ("desarmement", "applique")]
    faussetes += [("controles", c) for c, v in vrai["controles"].items() if v is not None]
    for chemin in faussetes:
        faux = copy.deepcopy(vrai)
        cible = faux
        for cle in chemin[:-1]:
            cible = cible[cle]
        valeur = cible[chemin[-1]]
        cible[chemin[-1]] = (not valeur if isinstance(valeur, bool)
                             else valeur + 1 if isinstance(valeur, (int, float))
                             else ([] if valeur else [{"code": "RENDU_DIFFERENT"}])
                             if isinstance(valeur, list) else "AUTRE")
        assert verifier_rapport.ecarts(original, recu, faux), chemin


def test_autre_fichier_ou_contenu_actif_vus(traiter, scan_200dpi, pdf_deja_optimise, tmp_path):
    import pikepdf

    original, recu, rapport = traiter(scan_200dpi)
    assert verifier_rapport.ecarts(pdf_deja_optimise, recu, rapport)
    piege = tmp_path / "piege.pdf"
    with pikepdf.open(recu) as pdf:
        pdf.Root.OpenAction = pikepdf.Dictionary(S=pikepdf.Name.JavaScript, JS=pikepdf.String("x"))
        pdf.save(piege)
    assert "désarmement" in verifier_rapport.ecarts(original, piege, rapport)[0]


def test_codes_de_sortie(traiter, scan_200dpi, tmp_path):
    original, recu, rapport = traiter(scan_200dpi)
    fichier = tmp_path / "rapport.json"

    def lancer(contenu):
        fichier.write_text(contenu)
        return subprocess.run([sys.executable, "-m", "app.outils.verifier_rapport", original, recu, fichier],
                              cwd=Path(__file__).parents[1], capture_output=True).returncode

    assert lancer(json.dumps(rapport)) == 0
    assert lancer(json.dumps({**rapport, "pages": 9})) == 1
    assert lancer("{}") == lancer("pas du json") == verifier_rapport.main([]) == 2
