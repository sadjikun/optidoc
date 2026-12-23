"""Contrôle indépendant du désarmement : reste-t-il du contenu actif atteignable ?

Rejouer les fonctions de `desarmement` donnerait au contrôle les mêmes angles
morts, et certifierait `CLEAN` un PDF encore armé. Ici rien n'est partagé avec elles : autre bibliothèque (pypdf, pas pikepdf), et
parcours du graphe depuis le catalogue, comme le ferait un lecteur, au lieu
d'une énumération des objets. Les règles sont réécrites volontairement — ne pas
les factoriser avec `desarmement`, ce serait recréer l'angle mort commun.

Ne modifie rien. Une erreur de lecture remonte : l'appelant doit refuser.
"""

from __future__ import annotations

from pathlib import Path

from pypdf import PdfReader
from pypdf.generic import ArrayObject, DictionaryObject, IndirectObject, StreamObject

from ..commun.erreurs import Refus

_INOFFENSIVES = {"/GoTo", "/GoToDp", "/Named", "/Hide", "/SetOCGState", "/ResetForm", "/Trans"}
_INTERDITES_PARTOUT = {
    "/JavaScript", "/Launch", "/SubmitForm", "/ImportData", "/GoToR", "/GoToE",
    "/Rendition", "/Movie", "/Sound", "/RichMediaExecute", "/GoTo3DView",
}
_ANNOTATIONS_MEDIA = {"/Screen", "/Movie", "/Sound", "/RichMedia", "/3D", "/FileAttachment"}
_RESSOURCES = {"/Font", "/XObject", "/ExtGState", "/Pattern", "/OCG", "/OCMD"}


def _adresse_web(valeur) -> bool:
    if isinstance(valeur, bytes):
        valeur = valeur.decode("latin-1")
    if not isinstance(valeur, str):
        return False
    adresse = "".join(valeur.split()).lstrip("\0").lower()
    if adresse.startswith(("http:", "https:", "mailto:", "tel:")):
        return True
    return adresse[:1] not in ("/", "\\") and ":" not in adresse.split("/", 1)[0]


def _action(dico) -> str | None:
    """`dico` est à une place où un lecteur exécute une action."""
    genre = dico.get("/S")
    if genre is None or genre in _INOFFENSIVES:
        return None
    if genre == "/URI":
        return None if _adresse_web(dico.get("/URI")) else "lien non web"
    if genre == "/Thread":
        return "lien externe" if "/F" in dico else None
    return f"action {genre}"


def _dico(dico: DictionaryObject, cle_parente: str) -> str | None:
    """Motif si ce dictionnaire porte du contenu actif."""
    if dico.get("/S") in _INTERDITES_PARTOUT:
        return f"action {dico['/S']}"
    if cle_parente in ("/A", "/PA", "/Next", "/OpenAction") and (motif := _action(dico)):
        return motif
    if "/JS" in dico and "/S" in dico:
        return "script"
    aa = dico.get("/AA")
    if (isinstance(aa, DictionaryObject) and not isinstance(aa, StreamObject)
            and aa.get("/Type") not in _RESSOURCES):
        return "actions automatiques"
    ef = dico.get("/EF")
    if isinstance(ef, DictionaryObject) and any(
            isinstance(v.get_object(), StreamObject) for v in ef.values()):
        return "fichier joint"
    if cle_parente == "/Annots" and dico.get("/Subtype") in _ANNOTATIONS_MEDIA:
        return f"annotation {dico['/Subtype']}"
    if isinstance(dico, StreamObject):
        if "/F" in dico or "/Ref" in dico or "/OPI" in dico:
            return "contenu externe"
        if dico.get("/Subtype") == "/PS" or dico.get("/Subtype2") == "/PS":
            return "code PostScript"
    return None


def _autre_que_pdf(chemin: Path) -> bool:
    octets = chemin.read_bytes()
    return not octets.startswith(b"%PDF-") or bool(octets.rpartition(b"%%EOF")[2].strip(b"\0\t\n\f\r "))


def _xml_piege(flux: StreamObject) -> bool:
    xml = flux.get_data().replace(b"\0", b"").upper()
    return any(marque in xml for marque in (b"<!DOCTYPE", b"<!ENTITY"))


def inspecter(chemin: Path) -> list[str]:
    """Motifs distincts de contenu actif restant ; vide = rien trouvé."""
    try:
        racine = PdfReader(chemin).trailer["/Root"].get_object()
        motifs: set[str] = set()
        if _autre_que_pdf(chemin):
            motifs.add("contenu étranger autour du PDF")
        noms = racine.get("/Names")
        for cle in ("/JavaScript", "/EmbeddedFiles", "/Renditions"):
            if isinstance(noms, DictionaryObject) and cle in noms:
                motifs.add(f"arbre de noms {cle}")
        formulaire = racine.get("/AcroForm")
        if isinstance(formulaire, DictionaryObject) and "/XFA" in formulaire:
            motifs.add("formulaire XFA")
        if "/Requirements" in racine:
            motifs.add("exigences du document")
        base = racine.get("/URI")
        if isinstance(base, DictionaryObject) and not _adresse_web(base.get("/Base")):
            motifs.add("base de liens non web")

        # La clé parente fait partie de l'état : un même objet peut être anodin
        # par un chemin et exécuté par un autre.
        vus: set[tuple] = set()
        pile = [(racine, "/Root")]
        while pile:
            objet, cle = pile.pop()
            if isinstance(objet, IndirectObject):
                contexte = cle if cle in ("/A", "/PA", "/Next", "/OpenAction", "/Annots", "/Metadata") else ""
                if (objet.idnum, contexte) in vus:
                    continue
                vus.add((objet.idnum, contexte))
                objet = objet.get_object()
            if isinstance(objet, DictionaryObject):
                if motif := _dico(objet, cle):
                    motifs.add(motif)
                if cle == "/Metadata" and isinstance(objet, StreamObject) and _xml_piege(objet):
                    motifs.add("métadonnées XML avec DTD")
                pile.extend((objet.raw_get(k), k) for k in objet)
            elif isinstance(objet, ArrayObject):
                pile.extend((v, cle) for v in list.__iter__(objet)
                            if isinstance(v, (IndirectObject, DictionaryObject, ArrayObject)))
        return sorted(motifs)
    except Exception as erreur:
        raise Refus("contrôle du désarmement impossible", "CONTROLE_SORTIE_ECHOUE") from erreur
