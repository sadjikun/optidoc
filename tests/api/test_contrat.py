"""Contrat d'intégration v1 : ce sur quoi un intégrateur branche son code.

Juge : les modèles stricts de app/contrat.py (extra="forbid") et le fichier
figé integration/openapi.json. Un champ ajouté/renommé, un code d'erreur
inconnu ou une route modifiée sans mise à jour délibérée du contrat échoue ici.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import shutil
from pathlib import Path
from urllib.parse import unquote

import pytest
from fastapi.testclient import TestClient

from app.api import application as api, transport
from app.commun import limites
from app.commun import contrat
from app.commun import erreurs

from fabrique import armer
from test_normalisation import _xref_cassee

client = TestClient(api.app)
RACINE = Path(__file__).resolve().parents[2]
OPENAPI_FIGE = RACINE / "integration" / "openapi.json"


def _envoyer(chemin_ou_octets, nom, route="/v1/normaliser", **params):
    octets = chemin_ou_octets if isinstance(chemin_ou_octets, bytes) else chemin_ou_octets.read_bytes()
    return client.post(route, params=params, files={"fichier": (nom, octets)})


def _rapport_valide(reponse) -> dict:
    assert reponse.status_code == 200, reponse.text
    assert reponse.headers["content-type"] == "application/pdf"
    rapport = json.loads(reponse.headers["X-OptiDoc-Rapport"])
    contrat.RapportV1.model_validate(rapport)  # strict : aucun champ hors contrat
    assert rapport["requete_id"] == reponse.headers["X-Request-ID"]
    assert rapport["empreintes"]["sortie_sha256"] == hashlib.sha256(reponse.content).hexdigest()
    return rapport


def _probleme_valide(reponse, statut: int, code: str) -> dict:
    assert reponse.status_code == statut, reponse.text
    assert reponse.headers["content-type"] == "application/problem+json"
    corps = reponse.json()
    contrat.Probleme.model_validate(corps)
    assert corps["code"] == code
    assert corps["type"] == f"urn:optidoc:erreur:{code}"
    assert corps["requete_id"] == reponse.headers["X-Request-ID"]
    return corps


@pytest.fixture(scope="module")
def pdf_arme(scan_200dpi, tmp_path_factory) -> Path:
    copie = tmp_path_factory.mktemp("contrat") / "arme.pdf"
    shutil.copyfile(scan_200dpi, copie)  # _armer modifie le fichier en place
    return armer(copie)


# --- le rapport respecte le schéma, sur tous les chemins ----------------------

@pytest.mark.parametrize("profil", ["kyc", "archivage", "optimisation", "messagerie"])
def test_rapport_conforme_pdf(scan_200dpi, profil):
    rapport = _rapport_valide(_envoyer(scan_200dpi, "scan.pdf", profil=profil))
    assert rapport["profil"] == profil
    assert rapport["decision"] in ("PROCESSED", "REVIEW_REQUIRED")
    assert (rapport["decision"] == "PROCESSED") == (rapport["motifs"] == [])


@pytest.mark.parametrize("profil", ["kyc", "archivage"])
def test_rapport_conforme_image(image_jpeg, profil):
    _rapport_valide(_envoyer(image_jpeg, "photo.jpg", profil=profil))


def test_rapport_conforme_cas_limites(pdf_arme, pdf_signe, pdf_avec_polices, pdf_page_blanche, tmp_path):
    desarme = _rapport_valide(_envoyer(pdf_arme, "arme.pdf", profil="kyc"))
    assert desarme["desarmement"]["verdict"] == "SANITIZED"
    signe = _rapport_valide(_envoyer(pdf_signe, "signe.pdf", profil="kyc"))
    assert [m["code"] for m in signe["motifs"]] == ["DOCUMENT_SIGNE_NON_DESARME"]
    polices = _rapport_valide(_envoyer(pdf_avec_polices, "bureautique.pdf", profil="archivage"))
    assert [m["code"] for m in polices["motifs"]] == ["PDFA_NON_APPLIQUE"]
    casse = _xref_cassee(pdf_page_blanche, tmp_path / "casse.pdf")
    assert _rapport_valide(_envoyer(casse, "casse.pdf"))["controles"]["structure"] == "REPAIRED"


def test_routes_historiques_rapport_conforme(scan_200dpi, image_jpeg):
    rapport = _rapport_valide(_envoyer(scan_200dpi, "a.pdf", route="/compresser", desarmer="true"))
    assert "decision" not in rapport  # la décision est propre à /v1/normaliser
    reponse = _envoyer(scan_200dpi, "a.pdf", route="/compresser")
    assert reponse.headers["Deprecation"].startswith("@")
    assert reponse.headers["Link"] == '</v1/normaliser>; rel="successor-version"'
    assert "Deprecation" not in _envoyer(scan_200dpi, "a.pdf").headers
    _rapport_valide(_envoyer(image_jpeg, "b.jpg", route="/convertir", pdfa="true"))


# --- traçabilité : nom du client, empreintes, identifiant ---------------------

def test_empreintes_et_nom_du_client(scan_200dpi):
    octets = scan_200dpi.read_bytes()
    reponse = _envoyer(octets, "C:\\Users\\agent\\piece client 42.pdf")
    rapport = _rapport_valide(reponse)
    assert rapport["fichier"] == "piece client 42.pdf"  # sans chemin, pas « entree.pdf »
    assert rapport["empreintes"]["entree_sha256"] == hashlib.sha256(octets).hexdigest()
    # RFC 6266 : filename* (UTF-8, encodé) dès que le nom sort de l'ASCII simple
    assert unquote(reponse.headers["content-disposition"]).endswith("piece client 42_optidoc.pdf")


def test_identifiant_de_requete_repris_ou_genere(scan_200dpi):
    fourni = client.post("/v1/normaliser", headers={"X-Request-ID": "dossier-881:piece.3"},
                         files={"fichier": ("a.pdf", scan_200dpi.read_bytes())})
    assert _rapport_valide(fourni)["requete_id"] == "dossier-881:piece.3"
    douteux = client.get("/v1/info", headers={"X-Request-ID": "a\tb<script>"})
    assert re.fullmatch(r"[0-9a-f]{32}", douteux.headers["X-Request-ID"])  # remplacé, pas refusé


def test_audit_sans_nom_de_fichier(scan_200dpi, caplog):
    with caplog.at_level(logging.INFO, logger="optidoc.audit"):
        rapport = _rapport_valide(_envoyer(scan_200dpi, "diallo_aminata_cni.pdf"))
    journal = "\n".join(r.getMessage() for r in caplog.records if r.name == "optidoc.audit")
    assert "diallo" not in journal  # le nom d'une pièce KYC est une donnée personnelle
    assert f"requete={rapport['requete_id']}" in journal
    assert rapport["empreintes"]["entree_sha256"] in journal


# --- erreurs : RFC 9457 + code stable -----------------------------------------

def test_erreurs_codees(pdf_chiffre, fichier_non_pdf):
    _probleme_valide(_envoyer(b"x", "note.docx"), 400, "FORMAT_NON_PRIS_EN_CHARGE")
    _probleme_valide(_envoyer(pdf_chiffre, "c.pdf"), 422, "PDF_CHIFFRE")
    _probleme_valide(_envoyer(b"%PDF-1.4 tronque", "t.pdf"), 422, "DOCUMENT_ILLISIBLE")
    _probleme_valide(_envoyer(b"pas une image", "i.png"), 422, "DOCUMENT_ILLISIBLE")
    _probleme_valide(client.post("/v1/normaliser"), 422, "PARAMETRE_INVALIDE")
    mauvais_profil = _probleme_valide(_envoyer(b"x", "a.pdf", profil="inconnu"), 422, "PARAMETRE_INVALIDE")
    assert mauvais_profil["erreurs"][0]["champ"] == "query.profil"
    _probleme_valide(client.get("/n-existe-pas"), 404, "RESSOURCE_INTROUVABLE")
    _probleme_valide(client.get("/v1/normaliser"), 405, "METHODE_NON_AUTORISEE")


def test_limite_et_capacite_codees(monkeypatch, scan_200dpi):
    monkeypatch.setattr(limites, "TAILLE_MAX_OCTETS", 10)
    _probleme_valide(_envoyer(scan_200dpi, "gros.pdf"), 413, "LIMITE_DEPASSEE")
    monkeypatch.undo()
    monkeypatch.setattr(transport, "_dispatch_local", lambda *a: {"statut": "sature"})
    reponse = _envoyer(scan_200dpi, "a.pdf")
    _probleme_valide(reponse, 503, "CAPACITE_ATTEINTE")
    assert reponse.headers["Retry-After"] == "2"
    monkeypatch.setattr(transport, "_dispatch_local", lambda *a: {"statut": "erreur", "detail": "boom"})
    interne = _probleme_valide(_envoyer(scan_200dpi, "a.pdf"), 500, "ERREUR_INTERNE")
    assert "boom" not in interne["detail"] and interne["requete_id"] in interne["detail"]


def test_authentification_codee(monkeypatch):
    monkeypatch.setenv("OPTIDOC_API_KEY", "secret-de-test")
    reponse = client.get("/v1/info")
    _probleme_valide(reponse, 401, "AUTHENTIFICATION_REQUISE")
    assert client.get("/v1/info", headers={"X-API-Key": "secret-de-test"}).status_code == 200
    assert client.get("/health/live").status_code == 200  # sondes exemptées
    assert client.get("/").status_code == 200  # page statique de l'UI (elle demande la clé)


def test_codes_leves_sont_au_catalogue():
    """Tout code écrit dans le code source existe au catalogue (pas de code
    orphelin qu'un intégrateur ne trouverait pas dans la doc)."""
    source = "\n".join(p.read_text() for p in (RACINE / "app").rglob("*.py"))
    leves = set(re.findall(r'(?:Refus\(.*?|ErreurApi\(\s*)"([A-Z_]{4,})"', source, re.S))
    leves |= set(re.findall(r'_motif\("([A-Z_]+)"', source))
    assert leves, "motif de recherche cassé"
    assert leves <= set(erreurs.ERREURS) | set(erreurs.MOTIFS), leves - set(erreurs.ERREURS) - set(erreurs.MOTIFS)


# --- /v1/info et contrat figé -------------------------------------------------

def test_info():
    corps = client.get("/v1/info").json()
    contrat.Info.model_validate(corps)
    assert set(corps["profils"]) == {"kyc", "archivage", "optimisation", "messagerie"}
    assert ".pdf" in corps["formats"] and ".heic" in corps["formats"]


def test_openapi_fige():
    """Le contrat publié ne change que délibérément. Après un changement voulu :
    .venv/bin/python -m app.outils.contrat_export > integration/openapi.json"""
    actuel = api.app.openapi()
    assert OPENAPI_FIGE.exists(), "integration/openapi.json manquant"
    fige = json.loads(OPENAPI_FIGE.read_text())
    assert actuel == fige, "contrat OpenAPI modifié : régénérer integration/openapi.json si c'est voulu"


def test_guide_documente_tous_les_codes():
    """La doc d'intégration ne peut pas oublier un code : tout code du catalogue
    (erreur ou motif) figure dans docs/integration.md."""
    guide = (RACINE / "docs/integration.md").read_text()
    absents = [c for c in (*erreurs.ERREURS, *erreurs.MOTIFS) if f"`{c}`" not in guide]
    assert not absents, f"codes absents du guide : {absents}"


def test_messages_sans_chemin_interne():
    """Un refus ne divulgue pas la topologie du serveur (chemin du spool)."""
    corps = _probleme_valide(_envoyer(b"pas une image", "i.jpg"), 422, "DOCUMENT_ILLISIBLE")
    assert "optidoc-req-" not in corps["detail"] and "/" not in corps["detail"], corps["detail"]


def test_profil_archivage_annonce_le_niveau_pdfa_produit(image_jpeg, tmp_path):
    """La description publique du profil (contrat, guide d'intégration) doit dire le niveau
    PDF/A réellement produit. Pour une image aussi, c'est du PDF/A-2b (l'image est
    convertie sans PDF/A puis conformisée par le moteur de compression)."""
    import pikepdf

    reponse = _envoyer(image_jpeg, "photo.jpg", profil="archivage")
    rapport = _rapport_valide(reponse)
    assert rapport["controles"]["pdfa"] == "DECLARED"
    sortie = tmp_path / "sortie.pdf"
    sortie.write_bytes(reponse.content)
    with pikepdf.open(sortie) as pdf, pdf.open_metadata() as meta:
        niveau = f"PDF/A-{meta.get('pdfaid:part')}{meta.get('pdfaid:conformance', '').lower()}"
    assert niveau == "PDF/A-2b"
    assert niveau in contrat.PROFILS["archivage"]
    assert "PDF/A-1b" not in contrat.PROFILS["archivage"]
    ligne_guide = next(l for l in (RACINE / "docs/integration.md").read_text().splitlines()
                        if l.startswith("| `archivage`"))
    assert niveau in ligne_guide and "PDF/A-1b" not in ligne_guide
