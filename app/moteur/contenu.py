"""Le fichier livré dit-il la même chose que le fichier reçu ?

Un montant changé, « 500 000 » devenu « 800 000 », garde le même nombre de
pages, de champs et de caractères, et l'image des deux pages est presque la
même : ni les comptes ni la comparaison visuelle ne le voient. On compare donc
le texte lui-même, page par page, les valeurs du formulaire et les signets.

Lu avec pdfium et pypdf, alors que le moteur écrit avec pikepdf et qpdf.
Limite : le texte d'un scan ou d'une photo est fait de pixels, donc absent ici."""

from __future__ import annotations

from pathlib import Path

from .a_part import executer

_DELAI_S = 30
_PROFONDEUR_MAX = 30


def _textes(chemin: Path) -> list[str]:
    import pypdfium2

    pdf = pypdfium2.PdfDocument(str(chemin))
    try:
        textes = []
        for page in pdf:
            texte = page.get_textpage()
            textes.append(texte.get_text_range())
            texte.close()
            page.close()
        return textes
    finally:
        pdf.close()


def _valeur(objet) -> str:
    objet = objet.get_object() if hasattr(objet, "get_object") else objet
    return repr([_valeur(o) for o in objet]) if isinstance(objet, list) else str(objet)


def _champs(noeuds, prefixe: str = "", profondeur: int = 0):
    """(nom complet, type, valeur, choix affiché) de chaque champ, dans l'ordre."""
    if profondeur > _PROFONDEUR_MAX:
        raise ValueError("formulaire trop profond")
    for noeud in noeuds or []:
        noeud = noeud.get_object()
        nom = f"{prefixe}.{noeud.get('/T', '')}"
        yield (nom, *(_valeur(noeud.get(cle)) for cle in ("/FT", "/V", "/AS")))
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
