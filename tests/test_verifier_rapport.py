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
    def faire(source: Path, profil: str = "kyc", route: str = "/v1/normaliser", **options):
        dossier = tmp_path_factory.mktemp("piece")
        reponse = client.post(route, params=options or {"profil": profil},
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


@pytest.mark.parametrize("options", [{}, {"pdfa": True}, {"desarmer": True},
                                     {"pdfa": True, "desarmer": True}])
@pytest.mark.parametrize("route,piece", [("/convertir", "image_jpeg"), ("/convertir", "image_png_alpha"),
                                         ("/compresser", "scan_200dpi"), ("/compresser", "pdf_signe")])
def test_routes_depreciees(route, piece, options, traiter, request, sans_fork):
    options = {"pdfa": False, **options}
    original, recu, rapport = traiter(request.getfixturevalue(piece), route=route, **options)
    assert verifier_rapport.ecarts(original, recu, rapport) == []
    assert verifier_rapport.ecarts(original, recu, {**rapport, "pages": 2})


@pytest.fixture
def long_document(tmp_path):
    import pikepdf

    chemin = tmp_path / "long.pdf"
    with pikepdf.new() as pdf:
        for n in range(60):
            pdf.add_blank_page(page_size=(200, 200))
            pdf.pages[-1].Contents = pdf.make_stream(b"0 0 %d 50 re f" % (n + 5))
        pdf.save(chemin, compress_streams=False)
    return chemin


@pytest.mark.parametrize("budget_service,budget_outil", [(15, 1e-9), (1e-9, 15)])
def test_vitesse_de_la_machine_sans_effet(budget_service, budget_outil, traiter, long_document,
                                          monkeypatch, sans_fork):
    """Service rapide et poste lent, puis l'inverse : même réponse."""
    from app.moteur import rendu

    monkeypatch.setattr(rendu, "BUDGET_FINAL_S", budget_service)
    original, recu, rapport = traiter(long_document)
    assert rapport["controles"]["rendu"] == ("PASSED" if budget_service == 15 else "PARTIAL")
    monkeypatch.setattr(rendu, "BUDGET_FINAL_S", budget_outil)
    assert verifier_rapport.ecarts(original, recu, rapport) == []
    # Se vanter d'avoir tout comparé, ou le contraire, reste vu.
    autre = "PARTIAL" if budget_service == 15 else "PASSED"
    faux = {**rapport, "controles": {**rapport["controles"], "rendu": autre}}
    assert verifier_rapport.ecarts(original, recu, faux)


@pytest.mark.parametrize("module", ["rendu", "contenu"])
def test_comparaison_non_aboutie(module, traiter, scan_200dpi, monkeypatch, sans_fork):
    """Ici : on ne sait pas. Chez le service, qui l'a dit : conforme."""
    from app.moteur import contenu, rendu

    cible = {"rendu": rendu, "contenu": contenu}[module]
    original, recu, rapport = traiter(scan_200dpi)
    with monkeypatch.context() as panne:
        panne.setattr(cible, "executer", lambda *_: None)
        with pytest.raises(verifier_rapport.Impossible, match=module):
            verifier_rapport.ecarts(original, recu, rapport)
        # Un écart certain reste un écart.
        assert verifier_rapport.ecarts(original, recu, {**rapport, "pages": 2})
        incomplet = traiter(scan_200dpi)
    assert incomplet[2]["controles"][module] == "UNAVAILABLE"
    assert incomplet[2]["decision"] == "REVIEW_REQUIRED"
    assert verifier_rapport.ecarts(*incomplet) == []
    assert verifier_rapport.ecarts(*incomplet[:2], {**incomplet[2], "decision": "PROCESSED", "motifs": []})


def test_rapport_mal_forme_jamais_accuse(traiter, scan_200dpi, sans_fork):
    """Quoi qu'on mette dans un champ : un écart, ou Impossible, jamais une trace."""
    original, recu, vrai = traiter(scan_200dpi)
    for champ in vrai:
        for valeur in (None, 0, "x", [], ["x"], [1], {}, {"x": 1}):
            try:
                verifier_rapport.ecarts(original, recu, {**vrai, champ: valeur})
            except verifier_rapport.Impossible:
                pass
    for profil in ("futur", ["kyc"]):
        with pytest.raises(verifier_rapport.Impossible):
            verifier_rapport.ecarts(original, recu, {**vrai, "profil": profil})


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
    assert lancer(json.dumps({**rapport, "profil": "futur"})) == 2
    assert lancer("{}") == lancer("[]") == lancer("pas du json") == verifier_rapport.main([]) == 2
