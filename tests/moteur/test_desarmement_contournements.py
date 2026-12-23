"""Contournements du désarmement : du contenu actif caché hors des endroits connus.

Chaque cas vérifie trois choses : le contrôle indépendant VOIT la
charge avant, l'API la retire et le dit, et les octets n'y sont plus après.
"""

from __future__ import annotations

import io
import json

import pikepdf
import pytest
from fastapi.testclient import TestClient
from pikepdf import Array as A
from pikepdf import Dictionary as D
from pikepdf import Name as N
from pikepdf import String as S

from app.moteur import controle_actif
from app.moteur import desarmement
from app.api.application import app

client = TestClient(app)
MARQUEUR = b"CHARGE-TEMOIN"


def _js():
    return D(S=N.JavaScript, JS=S("app.alert('CHARGE-TEMOIN')"))


def _joint(pdf):
    flux = pdf.make_stream(b"MZ CHARGE-TEMOIN")
    return pdf.make_indirect(D(Type=N.Filespec, F=S("x.exe"), EF=D(F=flux)))


def _lien(pdf, action):
    pdf.pages[0].Annots = A([pdf.make_indirect(
        D(Type=N.Annot, Subtype=N.Link, Rect=A([0, 0, 99, 99]), A=action))])


def _signet(pdf, action):
    racine = pdf.make_indirect(D(Type=N.Outlines))
    signet = pdf.make_indirect(D(Title=S("Ouvrir"), Parent=racine, A=action))
    racine.First = racine.Last = signet
    racine.Count = 1
    pdf.Root.Outlines = racine


def _champ_parent(pdf):
    champ = pdf.make_indirect(D(FT=N.Tx, T=S("champ"), AA=D(K=_js())))
    widget = pdf.make_indirect(D(Type=N.Annot, Subtype=N.Widget, Rect=A([0, 0, 9, 9]), Parent=champ))
    champ.Kids = A([widget])
    pdf.pages[0].Annots = A([widget])
    pdf.Root.AcroForm = D(Fields=A([champ]))


def _chaine_indirecte(pdf):
    _lien(pdf, D(S=N.URI, URI=S("https://exemple.test"),
                 Next=pdf.make_indirect(A([D(S=N.GoTo, D=A([0, N.Fit])), pdf.make_indirect(_js())]))))


def _image_externe(pdf):
    image = pdf.make_stream(b"\0")
    image.Type, image.Subtype, image.Width, image.Height = N.XObject, N.Image, 1, 1
    image.BitsPerComponent, image.ColorSpace = 8, N.DeviceGray
    image.F = S("\\\\CHARGE-TEMOIN\\x")
    pdf.pages[0].Resources = D(XObject=D(I=image))


def _base(pdf):
    pdf.Root.URI = D(Base=S("file://CHARGE-TEMOIN/"))
    _lien(pdf, D(S=N.URI, URI=S("x.pdf")))


CAS = {
    "lien puis /Next": lambda p: _lien(p, D(S=N.URI, URI=S("https://exemple.test"), Next=_js())),
    "/Next en liste indirecte": _chaine_indirecte,
    "signet": lambda p: _signet(p, _js()),
    "champ parent": _champ_parent,
    "/AF document": lambda p: setattr(p.Root, "AF", A([_joint(p)])),
    "/AF page": lambda p: setattr(p.pages[0].obj, "AF", A([_joint(p)])),
    "/AF indirect": lambda p: setattr(p.Root, "AF", p.make_indirect(A([_joint(p)]))),
    "fichier joint déguisé en police": lambda p: setattr(p.Root, "Truc", D(
        EF=D(Type=N.Font, F=p.make_stream(MARQUEUR)))),
    "/GoToR partage réseau": lambda p: _lien(p, D(S=N.GoToR, F=S("\\\\CHARGE-TEMOIN\\x.pdf"))),
    "file://": lambda p: _lien(p, D(S=N.URI, URI=S("file://CHARGE-TEMOIN/x"))),
    "FILE avec espace": lambda p: _lien(p, D(S=N.URI, URI=S(" FiLe://CHARGE-TEMOIN/x"))),
    "chemin réseau nu": lambda p: _lien(p, D(S=N.URI, URI=S("\\\\CHARGE-TEMOIN\\x"))),
    "javascript: en lien": lambda p: _lien(p, D(S=N.URI, URI=S("javascript:CHARGE-TEMOIN"))),
    "signet vers file://": lambda p: _signet(p, D(S=N.URI, URI=S("file://CHARGE-TEMOIN/x"))),
    "base de liens file://": _base,
    "action inconnue": lambda p: _lien(p, D(S=N.Inconnue, X=S("CHARGE-TEMOIN"))),
    "image externe": _image_externe,
}


def _pdf(poser) -> bytes:
    tampon = io.BytesIO()
    with pikepdf.new() as pdf:
        pdf.add_blank_page(page_size=(595, 842))
        poser(pdf)
        pdf.save(tampon)
    return tampon.getvalue()


def _en_clair(octets: bytes) -> bytes:
    """Le PDF sans compression, pour y chercher la charge telle quelle."""
    tampon = io.BytesIO()
    with pikepdf.open(io.BytesIO(octets)) as pdf:
        pdf.save(tampon, compress_streams=False, object_stream_mode=pikepdf.ObjectStreamMode.disable,
                 stream_decode_level=pikepdf.StreamDecodeLevel.all)
    return tampon.getvalue()


@pytest.mark.parametrize("nom", CAS)
def test_contournement_ferme(nom, tmp_path):
    arme = _pdf(CAS[nom])
    assert MARQUEUR in _en_clair(arme)  # le cas porte bien sa charge
    (tmp_path / "arme.pdf").write_bytes(arme)
    assert controle_actif.inspecter(tmp_path / "arme.pdf"), "le juge doit voir la charge"

    reponse = client.post("/v1/normaliser?profil=kyc", files={"fichier": ("a.pdf", arme)})
    assert reponse.status_code == 200, reponse.text
    rapport = json.loads(reponse.headers["x-optidoc-rapport"])
    assert rapport["desarmement"]["verdict"] == "SANITIZED"
    assert rapport["desarmement"]["retire"]
    assert MARQUEUR not in _en_clair(reponse.content)


def test_contenu_legitime_conserve(tmp_path):
    """Liens web, navigation interne, et ressources aux noms trompeurs."""
    def poser(pdf):
        liens = ["https://exemple.test/a:b", "HTTP://exemple.test", "mailto:a@exemple.test",
                 "tel:+221", "www.exemple.test"]
        pdf.pages[0].Annots = A([
            D(Type=N.Annot, Subtype=N.Link, Rect=A([0, 0, 9, 9]), A=D(S=N.URI, URI=S(u))) for u in liens])
        _signet(pdf, D(S=N.GoTo, D=A([pdf.pages[0].obj, N.Fit])))
        police = D(Type=N.Font, Subtype=N.Type1, BaseFont=N.Helvetica)
        pdf.pages[0].Resources = D(Font=D(AA=police, EF=police, AF=police, A=police))
    source = tmp_path / "sain.pdf"
    source.write_bytes(_pdf(poser))

    assert desarmement.desarmer_fichier(source) == {"applique": True, "verdict": "CLEAN", "retire": []}
    assert controle_actif.inspecter(source) == []


def test_controle_final_independant_bloque_un_oubli(tmp_path):
    """Si le désarmement oublie quelque chose, le livrable est refusé."""
    from app.worker import enfant as worker
    from app.commun.erreurs import Refus
    from app.moteur.rapport import Rapport

    chemin = tmp_path / "oubli.pdf"
    chemin.write_bytes(_pdf(CAS["signet"]))
    rapport = Rapport(fichier="oubli.pdf", taille_avant=1, pages=1)
    rapport.desarmement = {"applique": True, "verdict": "CLEAN", "retire": []}
    with pytest.raises(Refus) as refus:
        worker._controler_sortie(chemin, rapport)
    assert refus.value.code == "CONTROLE_SORTIE_ECHOUE"
