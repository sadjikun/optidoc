"""Conformisation PDF/A-2b — sortie d'archivage pour SAE/GED.

Un SAE à valeur probante attend des formats pérennes (ISO 19005), pas « un
PDF compressé quelconque ». Ce module rend conformes PDF/A-2b les documents
que le moteur produit, quand c'est SÛR :

- cible A-2b (pas A-1b) : PDF/A-1 interdit les flux d'objets et de xref que
  qpdf/pikepdf génèrent ; A-2 (base PDF 1.7) les accepte, JPEG compris ;
- périmètre : documents SANS POLICE (scans, images converties) . Les PDF
  bureautiques échouent souvent sur leurs polices (non embarquées,
  CIDSet/CIDToGIDMap invalides), irréparable sans le fichier de police → refus motivé, jamais de marqueur
  posé sans conformité plausible ;
- la conformisation ajoute l'OutputIntent sRGB (profil ICC v2 sRGB2014 du
  consortium, embarqué dans app/data/) et le marqueur XMP pdfaid ;
- veraPDF (GPL-3.0 OU MPL-2.0) reste l'outil de validation en dev/CI — la
  conformité de chaque famille est prouvée là, pas affirmée en production.
"""

from __future__ import annotations

from pathlib import Path

import pikepdf

PROFIL_SRGB = Path(__file__).parent / "data" / "sRGB2014.icc"

#: Profondeur max de descente dans les Form XObjects (cohérent avec le moteur).
_PROFONDEUR_MAX = 8


def _polices_presentes(ressources, profondeur: int = 0, vus: set | None = None) -> bool:
    """Cherche des polices dans les ressources d'une page, Form XObjects inclus
    (une couche OCR ou un tampon numérique peut nicher son texte dans un Form)."""
    if ressources is None or profondeur > _PROFONDEUR_MAX:
        return False
    vus = vus if vus is not None else set()
    polices = ressources.get("/Font")
    if polices is not None and len(polices.keys()) > 0:
        return True
    xobjets = ressources.get("/XObject")
    if xobjets is None:
        return False
    for cle in xobjets.keys():
        xo = xobjets[cle]
        if xo.get("/Subtype") != pikepdf.Name("/Form"):
            continue
        ident = (xo.objgen if xo.is_indirect else None)
        if ident is not None:
            if ident in vus:
                continue
            vus.add(ident)
        if _polices_presentes(xo.get("/Resources"), profondeur + 1, vus):
            return True
    return False


def motif_non_conformisable(chemin: Path) -> str | None:
    """None si le document est dans le périmètre sûr de la conformisation,
    sinon le motif du refus (destiné à l'avertissement du rapport)."""
    try:
        with pikepdf.open(chemin) as pdf:
            for page in pdf.pages:
                if _polices_presentes(page.get("/Resources")):
                    return (
                        "le document contient des polices de caractères — "
                        "leur conformité (embarquement, tables) ne peut pas être "
                        "garantie automatiquement"
                    )
        return None
    except Exception as erreur:
        return f"analyse impossible ({str(erreur)[:120]})"


def conformiser_pdfa2b(entree: Path, sortie: Path) -> None:
    """Pose l'OutputIntent sRGB et le marqueur XMP PDF/A-2b.

    À n'appeler QUE si `motif_non_conformisable` a rendu None — cette
    fonction exécute, elle ne juge pas.
    """
    with pikepdf.open(entree) as pdf:
        flux = pdf.make_stream(PROFIL_SRGB.read_bytes())
        flux.N = 3  # profil RGB à 3 composantes
        intention = pikepdf.Dictionary(
            Type=pikepdf.Name("/OutputIntent"),
            S=pikepdf.Name("/GTS_PDFA1"),
            OutputConditionIdentifier=pikepdf.String("sRGB"),
            Info=pikepdf.String("sRGB2014 (IEC 61966-2-1)"),
            DestOutputProfile=pdf.make_indirect(flux),
        )
        pdf.Root.OutputIntents = pikepdf.Array([pdf.make_indirect(intention)])
        with pdf.open_metadata() as meta:
            meta["pdfaid:part"] = "2"
            meta["pdfaid:conformance"] = "B"
        pdf.save(sortie)


def pdfa_declaree(chemin: Path) -> str | None:
    """Niveau PDF/A déclaré dans les métadonnées XMP (ex. « 2B »), sinon None.

    On lit la DÉCLARATION (marqueur pdfaid), on ne valide pas la conformité
    réelle : c'est la déclaration qui rendrait la sortie menteuse si elle
    survivait à une recompression. Ne bloque jamais le traitement.
    """
    try:
        with pikepdf.open(chemin) as pdf:
            with pdf.open_metadata() as meta:
                part = meta.get("pdfaid:part")
                if part is None:
                    return None
                return f"{part}{meta.get('pdfaid:conformance') or ''}"
    except Exception:
        return None


def retirer_marqueur_pdfa(chemin: Path) -> None:
    """Retire la déclaration PDF/A d'un fichier que la compression vient de
    rendre non conforme — jamais de « document menteur » en sortie."""
    with pikepdf.open(chemin, allow_overwriting_input=True) as pdf:
        with pdf.open_metadata() as meta:
            for cle in ("pdfaid:part", "pdfaid:conformance", "pdfaid:amd", "pdfaid:corr"):
                if cle in meta:
                    del meta[cle]
        pdf.save(chemin, object_stream_mode=pikepdf.ObjectStreamMode.preserve)
