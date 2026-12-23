"""Le fichier livré dit-il la même chose que le fichier reçu ?

Un montant changé, « 500 000 » devenu « 800 000 », garde le même nombre de
pages, de champs et de caractères, et l'image des deux pages est presque la
même : ni les comptes ni la comparaison visuelle ne le voient. On compare donc
le texte affiché, page par page, les valeurs du formulaire et les signets.
« Affiché » compte : un champ montre son apparence, un dessin à part que le PDF
peut faire mentir sur la valeur. On lit donc les deux.

Lu avec pdfium et pypdf, alors que le moteur écrit avec pikepdf et qpdf.
Limite : le texte d'un scan ou d'une photo est fait de pixels, donc absent ici."""

from __future__ import annotations

from pathlib import Path

from .a_part import executer

_DELAI_S = 30
_PROFONDEUR_MAX = 30
#: Type, valeur, valeur mise en forme, valeur par défaut, case cochée, libellés d'une liste.
_CLES = ("/FT", "/V", "/RV", "/DV", "/AS", "/Opt")


def _textes(chemin: Path) -> list[str]:
    """Le texte de chaque page, avec ce qu'affichent ses champs et annotations.

    pdfium ne lit que le contenu de la page. On y fond d'abord les annotations
    visibles, en mémoire : le fichier n'est pas modifié."""
    import pypdfium2
    from pypdfium2 import raw

    pdf = pypdfium2.PdfDocument(str(chemin))
    try:
        textes = []
        for numero in range(len(pdf)):
            page = pdf[numero]
            if raw.FPDFPage_Flatten(page, raw.FLAT_NORMALDISPLAY) == raw.FLATTEN_FAIL:
                raise ValueError("annotations illisibles")
            page.close()  # le texte fondu n'apparaît qu'à la réouverture de la page
            page = pdf[numero]
            texte = page.get_textpage()
            textes.append(texte.get_text_range())
            texte.close()
            page.close()
        return textes
    finally:
        pdf.close()


def _valeur(objet, profondeur: int = 0) -> str:
    """La valeur elle-même : sans numéro d'objet (il change à chaque réécriture),
    et avec les octets d'un flux, que `str` remplacerait par sa description."""
    if profondeur > _PROFONDEUR_MAX:
        raise ValueError("valeur de champ trop profonde")
    objet = objet.get_object() if hasattr(objet, "get_object") else objet
    if hasattr(objet, "get_data"):
        return repr(objet.get_data())
    if isinstance(objet, dict):
        return repr(sorted((str(c), _valeur(v, profondeur + 1)) for c, v in objet.items()))
    if isinstance(objet, list):
        return repr([_valeur(o, profondeur + 1) for o in objet])
    return str(objet)


def _champs(noeuds, prefixe: str = "", profondeur: int = 0):
    """(nom complet, puis `_CLES`) de chaque champ, dans l'ordre."""
    if profondeur > _PROFONDEUR_MAX:
        raise ValueError("formulaire trop profond")
    for noeud in noeuds or []:
        noeud = noeud.get_object()
        nom = f"{prefixe}.{noeud.get('/T', '')}"
        yield (nom, *(_valeur(noeud.get(cle)) for cle in _CLES))
        yield from _champs(noeud.get("/Kids"), nom, profondeur + 1)


def _signets(elements, niveau: int = 0):
    for element in elements:
        if isinstance(element, list):
            yield from _signets(element, niveau + 1)
        else:
            yield niveau, str(element.title)


def _structure(chemin: Path) -> dict[str, list]:
    from pypdf import PdfReader

    lecteur = PdfReader(chemin)
    formulaire = lecteur.trailer["/Root"].get_object().get("/AcroForm")
    formulaire = formulaire.get_object() if formulaire is not None else {}
    return {"formulaire": list(_champs(formulaire.get("/Fields"))),
            "signets": list(_signets(lecteur.outline))}


def comparer(avant: Path, apres: Path) -> dict:
    """Ce qui diffère (en clair, sans citer le contenu) et combien a été comparé."""
    textes = _textes(avant), _textes(apres)
    pages = [n for n, (a, b) in enumerate(zip(*textes), 1) if a != b]
    trouves = [f"texte page {n}" for n in pages[:5]]
    if len(pages) > 5:
        trouves.append(f"texte de {len(pages) - 5} autre(s) page(s)")
    if len(textes[0]) != len(textes[1]):
        trouves.append("nombre de pages")
    structures = _structure(avant), _structure(apres)
    trouves += [nom for nom in structures[0] if structures[0][nom] != structures[1][nom]]
    return {"ecarts": trouves, "caracteres": sum(map(len, textes[0]))}


def comparer_livrable(avant: Path, apres: Path) -> dict | None:
    """`comparer` sur le fichier livré, ou None si la comparaison n'a pas abouti."""
    return executer(comparer, (avant, apres), _DELAI_S)
