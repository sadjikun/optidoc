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

import io
from pathlib import Path

from .a_part import executer

_DELAI_S = 30
_PROFONDEUR_MAX = 30
#: Type, valeur, valeur mise en forme, valeur par défaut, case cochée, libellés d'une liste.
_CLES = ("/FT", "/V", "/RV", "/DV", "/AS", "/Opt")


def _isoler_pages(document, ajouter=None) -> bool:
    """Chaque page annotée porte ses ressources et son tableau de contenus, et
    aucune page ne sert deux fois : fondre l'une ne touche pas les autres.

    Sans `ajouter`, ne change rien : dit seulement s'il y aurait à faire."""
    from pypdf.generic import ArrayObject, DictionaryObject, NameObject

    a_faire = False
    vus = {}  # garde les objets en vie : un `id` libéré pourrait resservir
    a_voir = [(document["/Pages"].get_object(), None, None, 0)]
    while a_voir:
        noeud, ressources, freres, rang = a_voir.pop()
        if id(noeud) in vus:
            if "/Kids" in noeud:
                raise ValueError("arbre des pages cyclique")
            # La même page, présente plusieurs fois : valide, et sans cycle.
            a_faire = True
            if ajouter:
                noeud = DictionaryObject(noeud)
                freres[rang] = ajouter(noeud)
        vus[id(noeud)] = noeud
        if "/Resources" in noeud:
            ressources = noeud.raw_get("/Resources")
        elif ressources is not None and "/Annots" in noeud:
            a_faire = True
            if ajouter:
                noeud[NameObject("/Resources")] = ressources
        contenus = noeud["/Contents"] if {"/Annots", "/Contents"} <= noeud.keys() else None
        if isinstance(contenus, list):
            a_faire = a_faire or id(contenus) in vus
            vus[id(contenus)] = contenus
            if ajouter:
                noeud[NameObject("/Contents")] = ArrayObject(contenus)
        enfants = noeud["/Kids"] if "/Kids" in noeud else []  # `get` ne suit pas les références
        a_voir += [(enfant.get_object(), ressources, enfants, n) for n, enfant in enumerate(enfants)]
    return a_faire


def _sans_heritage(chemin: Path) -> bytes | Path:
    """Le PDF, prêt pour y fondre les annotations sans perdre ni répéter de texte.

    Fondre fait perdre à une page les ressources (polices, images) héritées du
    nœud /Pages : son texte disparaîtrait. Et le texte fondu dans une page
    apparaîtrait aussi dans celles qui partagent ses contenus. On corrige une copie, en mémoire, si le cas se présente."""
    from pypdf import PdfReader, PdfWriter

    lecteur = PdfReader(chemin)
    if not _isoler_pages(lecteur.trailer["/Root"]):
        return chemin
    copie, tampon = PdfWriter(clone_from=lecteur), io.BytesIO()
    _isoler_pages(copie.root_object, copie._add_object)
    copie.write(tampon)
    return tampon.getvalue()


def _textes(chemin: Path) -> list[tuple[str, str]]:
    """Pour chaque page, son texte, puis le même avec ce qu'affichent ses champs
    et annotations (vide s'il n'y en a pas).

    pdfium ne lit que le contenu de la page. On y fond donc les annotations
    visibles, en mémoire. Le premier texte est lu avant : un défaut de cette
    étape ne peut pas cacher un changement dans la page."""
    import pypdfium2
    from pypdfium2 import raw

    def lire(page) -> str:
        texte = page.get_textpage()
        try:
            return texte.get_text_range()
        finally:
            texte.close()

    source = _sans_heritage(chemin)
    pdf = pypdfium2.PdfDocument(source if isinstance(source, bytes) else str(source))
    try:
        textes = []
        for numero in range(len(pdf)):
            page = pdf[numero]
            seul, fondu = lire(page), ""
            etat = raw.FPDFPage_Flatten(page, raw.FLAT_NORMALDISPLAY)
            page.close()
            if etat == raw.FLATTEN_FAIL:
                raise ValueError("annotations illisibles")
            if etat != raw.FLATTEN_NOTHINGTODO:
                page = pdf[numero]  # le texte fondu n'apparaît qu'à la réouverture
                fondu = lire(page)
                page.close()
            textes.append((seul, fondu))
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
    return {"ecarts": trouves, "caracteres": sum(len(fondu or seul) for seul, fondu in textes[0])}


def comparer_livrable(avant: Path, apres: Path, delai_s: float = _DELAI_S) -> dict | None:
    """`comparer` sur le fichier livré, ou None si la comparaison n'a pas abouti."""
    return executer(comparer, (avant, apres), delai_s)
