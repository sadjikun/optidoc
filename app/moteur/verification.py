"""Le candidat vaut-il l'original ? Invariants de structure, puis rendu visuel.

Le gain ne vaut rien si le contenu souffre."""

from __future__ import annotations

import re
from pathlib import Path

from pypdf import PdfReader


ILLISIBLE = "illisible"

_NOMS = {"boites": "dimensions des pages", "annotations": "annotations",
         "champs_formulaire": "formulaire", "signets": "signets", "longueur_texte": "texte"}


def non_verifiables(empreinte: dict) -> list[str]:
    return [_NOMS[cle] for cle, valeur in empreinte.items() if valeur == ILLISIBLE]


def relever_empreinte(chemin: Path) -> dict:
    """Invariants du document qui doivent survivre à la compression.

    Un invariant illisible vaut ILLISIBLE, jamais None (« absent ») : illisible
    à l'arrivée, il est signalé ; devenu illisible à la sortie, le candidat est
    rejeté.
    """
    lecteur = PdfReader(chemin)
    empreinte: dict = {"pages": len(lecteur.pages)}

    try:
        empreinte["boites"] = [
            tuple(round(float(x)) for x in page.mediabox) for page in lecteur.pages
        ]
    except Exception:
        empreinte["boites"] = ILLISIBLE

    try:
        total = 0
        for page in lecteur.pages:
            annots = page.get("/Annots")
            total += len(annots.get_object()) if annots is not None else 0
        empreinte["annotations"] = total
    except Exception:
        empreinte["annotations"] = ILLISIBLE

    try:
        acroform = lecteur.trailer["/Root"].get_object().get("/AcroForm")
        if acroform is None:
            empreinte["champs_formulaire"] = None  # absent : rien à préserver
        else:
            champs = acroform.get_object().get("/Fields")
            empreinte["champs_formulaire"] = len(champs.get_object()) if champs is not None else 0
    except Exception:
        empreinte["champs_formulaire"] = ILLISIBLE

    try:
        empreinte["signets"] = sum(
            1 for element in (lecteur.outline or []) if not isinstance(element, list)
        )
    except Exception:
        empreinte["signets"] = ILLISIBLE

    try:
        morceaux = []
        for page in lecteur.pages[:10]:
            try:
                morceaux.append(page.extract_text() or "")
            except Exception:
                morceaux.append("")
        empreinte["longueur_texte"] = len(re.sub(r"\s+", "", "".join(morceaux)))
    except Exception:
        empreinte["longueur_texte"] = ILLISIBLE

    return empreinte


#: Le texte extrait peut varier marginalement selon la réécriture (ligatures,
#: espacement) sans que rien ne soit perdu ; en dessous de ce ratio, on
#: considère qu'il y a eu perte réelle.
_RATIO_TEXTE_MINIMAL = 0.95


def verifier(avant: dict, sortie: Path) -> None:
    """Le fichier produit doit préserver les invariants du fichier d'entrée.

    Le nombre de pages ne suffit pas — une compression
    peut détruire formulaires, signets, annotations ou couche texte sans
    toucher à la pagination. Lève RuntimeError avec le motif précis.
    """
    apres = relever_empreinte(sortie)

    if apres["pages"] != avant["pages"]:
        raise RuntimeError(
            f"{apres['pages']} pages produites au lieu de {avant['pages']}"
        )

    for cle, valeur in apres.items():
        if valeur == ILLISIBLE and avant.get(cle) != ILLISIBLE:
            raise RuntimeError(f"{_NOMS[cle]} : illisible après traitement")
    avant = {cle: None if valeur == ILLISIBLE else valeur for cle, valeur in avant.items()}

    def _comparer(cle: str, libelle: str) -> None:
        if avant.get(cle) is not None and apres[cle] != avant[cle]:
            raise RuntimeError(f"{libelle} : {avant[cle]} → {apres[cle]}")

    _comparer("boites", "dimensions de pages modifiées")
    _comparer("annotations", "annotations perdues ou ajoutées")
    _comparer("signets", "signets perdus ou ajoutés")

    if avant.get("champs_formulaire") is not None:
        if apres.get("champs_formulaire") != avant["champs_formulaire"]:
            raise RuntimeError(
                "formulaire interactif altéré "
                f"({avant['champs_formulaire']} champ(s) → {apres.get('champs_formulaire', 'absent')})"
            )

    if avant.get("longueur_texte") and apres.get("longueur_texte") is not None:
        if apres["longueur_texte"] < avant["longueur_texte"] * _RATIO_TEXTE_MINIMAL:
            raise RuntimeError(
                "couche texte appauvrie "
                f"({avant['longueur_texte']} → {apres['longueur_texte']} caractères normalisés)"
            )


def verifier_rendu(entree: Path, candidat: Path) -> None:
    """Filet perceptuel : le candidat doit RESSEMBLER à l'original.

    Attrape ce que les invariants structurels ne voient pas — une image
    visuellement détruite mais syntaxiquement valide (un pavé noir
    à la place d'une photo). Ne lève que sur un écart MESURÉ au-delà du seuil
    calibré, ou si l'original se rend et pas le candidat. Si l'original ne se
    rend pas non plus, on ne peut rien conclure ici : le contrôle du fichier
    livré le dira dans le rapport (`controles.rendu` = UNAVAILABLE).
    """
    from . import rendu

    try:
        ecarts = rendu.pire_ecart(entree, candidat)
    except Exception as erreur:
        try:
            rendu.pire_ecart(entree, entree)
        except Exception:
            return
        raise RuntimeError("l'original s'affiche, pas le fichier produit") from erreur
    if ecarts["ecart_tuile"] > rendu.SEUIL_ECART_TUILE:
        raise RuntimeError(
            f"rendu visuel anormal (écart {ecarts['ecart_tuile']:.0f}/255 "
            f"page {ecarts['page']}, seuil {rendu.SEUIL_ECART_TUILE})"
        )
