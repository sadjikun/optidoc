"""Un PDF livré n'est lisible que comme un PDF, et ne piège pas qui lit ses métadonnées."""

import http.server
import io
import threading
import zipfile

import pikepdf
import pytest

from app.moteur import controle_actif, desarmement
from app.moteur.compression import compresser


def _pdf(xmp: bytes | None = None) -> bytes:
    """Écrit à la main : pikepdf nettoierait le XMP piégé en l'enregistrant."""
    objets = [b"<< /Type /Catalog /Pages 2 0 R" + (b" /Metadata 4 0 R" if xmp else b"") + b" >>",
              b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
              b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 200] >>"]
    if xmp:
        objets.append(b"<< /Type /Metadata /Subtype /XML /Length %d >>\nstream\n" % len(xmp)
                      + xmp + b"\nendstream")
    sortie, positions = b"%PDF-1.7\n", []
    for numero, objet in enumerate(objets, 1):
        positions.append(len(sortie))
        sortie += b"%d 0 obj\n" % numero + objet + b"\nendobj\n"
    table = len(sortie)
    sortie += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objets) + 1)
    sortie += b"".join(b"%010d 00000 n \n" % p for p in positions)
    return sortie + b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objets) + 1, table)


def _xmp(entites: str) -> str:
    return ('<?xpacket begin="" id="W5M0MpCehiHzreSzNTczkc9d"?><!DOCTYPE x [' + entites + ']>'
            '<x:xmpmeta xmlns:x="adobe:ns:meta/">'
            '<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
            '<rdf:Description rdf:about="" xmlns:dc="http://purl.org/dc/elements/1.1/">'
            '<dc:format>&e;</dc:format></rdf:Description></rdf:RDF></x:xmpmeta><?xpacket end="w"?>')


def _zip() -> bytes:
    tampon = io.BytesIO()
    with zipfile.ZipFile(tampon, "w") as archive:
        archive.writestr("charge.html", "<script>alert(1)</script>")
    return tampon.getvalue()


@pytest.mark.parametrize("octets", [
    b"<html><script>alert(1)</script>\n" + _pdf(), _pdf() + _zip(), _pdf() + b"<script>alert(1)</script>",
], ids=["html devant", "zip derriere", "html derriere"])
def test_contenu_autour_du_pdf_retire(tmp_path, octets):
    fichier = tmp_path / "a.pdf"
    fichier.write_bytes(octets)
    assert controle_actif.inspecter(fichier) == ["contenu étranger autour du PDF"]
    rapport = desarmement.desarmer_fichier(fichier)
    assert rapport["verdict"] == "SANITIZED"
    livre = fichier.read_bytes()
    assert livre.startswith(b"%PDF-") and b"alert" not in livre and not zipfile.is_zipfile(fichier)
    assert controle_actif.inspecter(fichier) == []


@pytest.mark.parametrize("codage", ["utf-8", "utf-16"])
def test_metadonnees_avec_dtd_retirees(tmp_path, codage):
    fichier = tmp_path / "a.pdf"
    fichier.write_bytes(_pdf(_xmp('<!ENTITY e SYSTEM "file:///etc/passwd">').encode(codage)))
    assert controle_actif.inspecter(fichier) == ["métadonnées XML avec DTD"]
    assert desarmement.desarmer_fichier(fichier)["retire"] == ["1 métadonnées XML avec DTD"]
    assert controle_actif.inspecter(fichier) == []


def test_pdf_ordinaire_reecrit_sans_rien_perdre(tmp_path):
    fichier = tmp_path / "a.pdf"
    fichier.write_bytes(_pdf(_xmp("").replace("<!DOCTYPE x []>", "").replace("&e;", "x").encode()))
    assert desarmement.desarmer_fichier(fichier) == {"applique": True, "verdict": "CLEAN", "retire": []}
    with pikepdf.open(fichier) as pdf, pdf.open_metadata() as meta:
        assert len(pdf.pages) == 1
        assert meta["dc:format"] == "x"


def test_lire_un_xmp_piege_ne_va_rien_chercher(tmp_path):
    """Audit XXE : ni requête réseau, ni fichier local recopié dans la sortie."""
    demandes = []

    class Temoin(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            demandes.append(self.path)
            self.send_response(200)
            self.end_headers()

        def log_message(self, *_):
            pass

    serveur = http.server.HTTPServer(("127.0.0.1", 0), Temoin)
    threading.Thread(target=serveur.serve_forever, daemon=True).start()
    secret = tmp_path / "secret"
    secret.write_text("CANARI")
    try:
        adresse = f"http://127.0.0.1:{serveur.server_port}"
        for entites in (f'<!ENTITY e SYSTEM "{adresse}/e">', f'<!ENTITY e SYSTEM "file://{secret}">',
                        f'<!ENTITY % p SYSTEM "{adresse}/p"> %p; <!ENTITY e "x">'):
            entree, sortie = tmp_path / "e.pdf", tmp_path / "s.pdf"
            entree.write_bytes(_pdf(_xmp(entites).encode()))
            compresser(entree, sortie, pdfa=True)
            with pikepdf.open(sortie) as pdf:
                assert b"CANARI" not in pdf.Root.Metadata.read_bytes()
    finally:
        serveur.shutdown()
    assert demandes == []
