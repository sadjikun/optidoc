"""Attaques, du point de vue de l'attaquant : une par test."""

from __future__ import annotations

import io
import json

import pikepdf
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.api.application import app

client = TestClient(app)
JS = b"<< /S /JavaScript /JS (CHARGE) >>"


def _pdf(racine: bytes = b"", page: bytes = b"", *objets: bytes) -> bytes:
    """PDF écrit à la main : une bibliothèque corrigerait les anomalies voulues."""
    tous = [b"<< /Type /Catalog /Pages 2 0 R " + racine + b" >>",
            b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 200] " + page + b" >>", *objets]
    sortie, positions = b"%PDF-1.7\n", []
    for numero, objet in enumerate(tous, 1):
        positions.append(len(sortie))
        sortie += b"%d 0 obj\n" % numero + objet + b"\nendobj\n"
    return _table(sortie, 0, positions, b"")


def _table(octets: bytes, premier: int, positions: list[int], suite: bytes) -> bytes:
    lignes = b"".join(b"%010d 00000 n \n" % p for p in positions)
    entete = b"0 %d\n0000000000 65535 f \n" % (len(positions) + 1) if not premier else b"%d 1\n" % premier
    return (octets + b"xref\n" + entete + lignes + b"trailer\n<< /Size 9 /Root 1 0 R " + suite
            + b">>\nstartxref\n%d\n%%%%EOF\n" % len(octets))


def _nouvelle_revision(octets: bytes, numero: int, objet: bytes) -> bytes:
    ancienne = int(octets[octets.rfind(b"startxref"):].split()[1])
    position = len(octets)
    octets += b"%d 0 obj\n" % numero + objet + b"\nendobj\n"
    return _table(octets, numero, [position], b"/Prev %d " % ancienne)


def _envoyer(octets: bytes, nom: str = "a.pdf", profil: str = "kyc", **options):
    return client.post("/v1/normaliser", params={"profil": profil},
                       files={"fichier": (nom, octets)}, **options)


def _rapport(reponse) -> dict:
    assert reponse.status_code == 200, reponse.text
    return json.loads(reponse.headers["X-OptiDoc-Rapport"])


def _codes(rapport) -> list[str]:
    return [m["code"] for m in rapport["motifs"]]


# --- 1. se faire passer pour un document signé ---------------------------------

@pytest.mark.parametrize("valeur", [
    b"<< >>", b"(x)", b"<< /Type /Sig /Filter /Adobe.PPKLite >>",
    b"<< /ByteRange [0 10 20 10] /Contents <0000> >>",            # signature à remplir
    b"<< /ByteRange [0 10 20 99999999] /Contents <3082> >>",      # hors du fichier
    b"<< /ByteRange [5 10 20 10] /Contents <3082> >>",            # début non couvert
])
def test_fausse_signature_n_empeche_pas_le_desarmement(valeur):
    reponse = _envoyer(_pdf(b"/OpenAction " + JS
                            + b" /AcroForm << /Fields [<< /FT /Sig /T (s) /V " + valeur + b" >>] >>"))
    rapport = _rapport(reponse)
    assert rapport["desarmement"]["verdict"] == "SANITIZED"
    assert b"CHARGE" not in reponse.content
    assert any("signature" in a for a in rapport["avertissements"])


def test_document_signe_arme_est_signale(pdf_signe, tmp_path):
    """Structure de signature plausible : livré intact, mais le relecteur est prévenu."""
    assert _codes(_rapport(_envoyer(pdf_signe.read_bytes()))) == ["DOCUMENT_SIGNE_NON_DESARME"]
    with pikepdf.open(pdf_signe) as pdf:
        pdf.Root.OpenAction = pikepdf.Dictionary(S=pikepdf.Name.JavaScript, JS=pikepdf.String("CHARGE"))
        pdf.save(tmp_path / "arme.pdf")
    rapport = _rapport(_envoyer((tmp_path / "arme.pdf").read_bytes()))
    assert rapport["decision"] == "REVIEW_REQUIRED"
    assert _codes(rapport) == ["DOCUMENT_SIGNE_NON_DESARME", "CONTENU_ACTIF_CONSERVE"]
    assert rapport["desarmement"]["restant"] == ["action /JavaScript"]


# --- 2. cacher du contenu là où aucun lecteur ne regarde -----------------------

@pytest.mark.parametrize("octets", [
    _pdf(b"", b"", JS),
    _nouvelle_revision(_pdf(b"/OpenAction " + JS), 1, b"<< /Type /Catalog /Pages 2 0 R >>"),
    _pdf().replace(b"%PDF-1.7\n", b"%PDF-1.7\n%<script>CHARGE</script>\n"),
], ids=["objet orphelin", "ancienne revision", "commentaire"])
@pytest.mark.parametrize("profil", ["kyc", "archivage"])
def test_contenu_cache_ne_ressort_pas(octets, profil):
    reponse = _envoyer(octets, profil=profil)
    _rapport(reponse)
    assert b"CHARGE" in octets and b"CHARGE" not in reponse.content


def test_action_ne_pretend_pas_que_le_fichier_est_intact(pdf_deja_optimise):
    reponse = _envoyer(pdf_deja_optimise.read_bytes())
    assert "rendu intact" not in _rapport(reponse)["action"]
    reponse = _envoyer(pdf_deja_optimise.read_bytes(), profil="optimisation")
    assert reponse.content == pdf_deja_optimise.read_bytes()


# --- 3. atteindre un décodeur non prévu ---------------------------------------

@pytest.mark.parametrize("format_reel", ["TIFF", "GIF", "BMP", "WEBP", "DDS", "PCX", "TGA", "PPM", "ICO"])
def test_format_deguise_en_jpg_refuse(format_reel):
    tampon = io.BytesIO()
    Image.effect_noise((64, 64), 50).convert("RGB").save(tampon, format_reel)
    reponse = _envoyer(tampon.getvalue(), "photo.jpg")
    assert reponse.status_code == 422
    assert reponse.json()["code"] == "DOCUMENT_ILLISIBLE"


@pytest.mark.parametrize("format_reel", ["JPEG", "MPO", "PNG"])
def test_formats_prevus_toujours_acceptes(format_reel):
    """MPO : ce que produisent beaucoup de téléphones sous le nom `.jpg`."""
    tampon = io.BytesIO()
    Image.effect_noise((64, 64), 50).convert("RGB").save(tampon, format_reel)
    _rapport(_envoyer(tampon.getvalue(), "photo.jpg"))


# --- 4. passer par le navigateur d'un employé ---------------------------------

def test_envoi_depuis_un_autre_site_refuse(monkeypatch):
    hostile = {"Origin": "https://attaquant.test"}
    reponse = _envoyer(_pdf(), headers=hostile)
    assert reponse.status_code == 403 and reponse.json()["code"] == "ORIGINE_REFUSEE"
    assert _envoyer(_pdf(), headers={"Origin": "null"}).status_code == 403
    assert _envoyer(_pdf(), headers={**hostile, "Sec-Fetch-Site": "cross-site"}).status_code == 403
    # Usages légitimes : serveur sans Origin, notre page, notre page derrière un proxy.
    for entetes in ({}, {"Origin": "http://testserver"},
                    {"Origin": "https://optidoc.banque.test", "Sec-Fetch-Site": "same-origin"},
                    {"Origin": "https://optidoc.banque.test", "X-Forwarded-Host": "optidoc.banque.test"}):
        assert _envoyer(_pdf(), headers=entetes).status_code == 200, entetes
    # Avec une clé, c'est elle qui protège : un portail peut appeler depuis sa page.
    monkeypatch.setenv("OPTIDOC_API_KEY", "test-local")
    assert _envoyer(_pdf(), headers=hostile).status_code == 401
    assert _envoyer(_pdf(), headers={**hostile, "X-API-Key": "test-local"}).status_code == 200


# --- 5. contenus actifs oubliés -----------------------------------------------

@pytest.mark.parametrize("octets,motif", [
    (_pdf(b"/Requirements [<< /S /EnableJavaScripts /RH << /S /JS /Script (CHARGE) >> >>]"), "/Requirements"),
    (_pdf(b"", b"/Resources << /XObject << /P 4 0 R >> >>",
          b"<< /Type /XObject /Subtype /PS /Length 6 >>\nstream\nCHARGE\nendstream"), "PostScript"),
    (_pdf(b"", b"/Resources << /XObject << /P 4 0 R >> >>",
          b"<< /Type /XObject /Subtype /Form /BBox [0 0 9 9] /OPI << /2.0 << /F (CHARGE) >> >> /Length 1 >>"
          b"\nstream\n \nendstream"), "contenu externe"),
])
def test_contenu_actif_oublie_retire(octets, motif, tmp_path):
    from app.moteur import controle_actif

    source = tmp_path / "arme.pdf"
    source.write_bytes(octets)
    assert controle_actif.inspecter(source)  # le juge indépendant le voit aussi
    reponse = _envoyer(octets)
    assert any(motif in r for r in _rapport(reponse)["desarmement"]["retire"])
    with pikepdf.open(io.BytesIO(reponse.content)) as pdf:
        for objet in pdf.objects:
            assert b"CHARGE" not in repr(objet).encode()
            assert not isinstance(objet, pikepdf.Stream) or b"CHARGE" not in objet.read_bytes()


# --- ce que le rapport dit d'une signature -------------------------------------

def _signer(tmp_path, nom="Awa Test", ajout=b"", js=False) -> bytes:
    """PDF signé pour de vrai (PKCS#7 détaché), avec un certificat jetable."""
    import datetime

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.serialization import pkcs7

    cle = ec.generate_private_key(ec.SECP256R1())
    sujet = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, nom)])
    jour = datetime.datetime(2026, 1, 1)
    certificat = (x509.CertificateBuilder().subject_name(sujet).issuer_name(sujet)
                  .public_key(cle.public_key()).serial_number(1).not_valid_before(jour)
                  .not_valid_after(jour + datetime.timedelta(days=999)).sign(cle, hashes.SHA256()))
    zone = b"0" * 4000
    octets = _pdf((b"/OpenAction " + JS if js else b"")
                  + b"/AcroForm << /SigFlags 3 /Fields [<< /FT /Sig /T (s) /V << /Type /Sig "
                  b"/Filter /Adobe.PPKLite /SubFilter /adbe.pkcs7.detached /M (D:20260716161218+01'00') "
                  b"/Reason (Accord) /ByteRange [0 AAAAAAAA BBBBBBBB CCCCCCCC] /Contents <" + zone + b"> >> >>] >>")
    debut = octets.index(zone) - 1
    fin = debut + len(zone) + 2
    for repere, valeur in ((b"AAAAAAAA", debut), (b"BBBBBBBB", fin), (b"CCCCCCCC", len(octets) - fin)):
        octets = octets.replace(repere, b"%8d" % valeur)
    signature = (pkcs7.PKCS7SignatureBuilder().set_data(octets[:debut] + octets[fin:])
                 .add_signer(certificat, cle, hashes.SHA256())
                 .sign(serialization.Encoding.DER, [pkcs7.PKCS7Options.DetachedSignature]))
    return octets.replace(zone, signature.hex().encode().ljust(len(zone), b"0")) + ajout


def test_rapport_decrit_la_signature_sans_la_journaliser(tmp_path, caplog):
    octets = _signer(tmp_path)
    with caplog.at_level("INFO"):
        reponse = _envoyer(octets)
    rapport = _rapport(reponse)
    assert reponse.content == octets
    assert rapport["signatures"] == [{
        "signataire": "Awa Test", "emetteur": "Awa Test", "date": "2026-07-16T16:12:18+01:00",
        "raison": "Accord", "couvre_tout_le_fichier": True}]
    assert rapport["desarmement"]["restant"] == []
    assert "Awa" not in caplog.text  # donnée personnelle : pour l'appelant seulement


def test_signature_ajout_posterieur_et_contenu_actif(tmp_path):
    octets = _signer(tmp_path, js=True)
    octets = _nouvelle_revision(octets, 9, b"<< >>")
    rapport = _rapport(_envoyer(octets))
    assert rapport["signatures"][0]["couvre_tout_le_fichier"] is False
    assert "CONTENU_ACTIF_CONSERVE" in _codes(rapport)


def test_sans_signature_rien_a_decrire(image_jpeg):
    assert _rapport(_envoyer(_pdf()))["signatures"] == []
    assert _rapport(_envoyer(image_jpeg.read_bytes(), "a.jpg"))["signatures"] == []
