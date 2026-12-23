"""Fabrique de documents piégés, partagée par les tests."""

from __future__ import annotations

from pathlib import Path

import pikepdf


def armer(chemin: Path) -> Path:
    """Ajoute du contenu actif à un PDF existant : action à l'ouverture,
    actions automatiques, arbre JavaScript, fichier embarqué, lien /Launch,
    annotation média /Screen, et un lien /URI (qui doit SURVIVRE)."""
    with pikepdf.open(chemin, allow_overwriting_input=True) as pdf:
        root = pdf.Root
        root.OpenAction = pikepdf.Dictionary(
            S=pikepdf.Name("/JavaScript"), JS=pikepdf.String("app.alert(1)")
        )
        root.AA = pikepdf.Dictionary(
            WC=pikepdf.Dictionary(S=pikepdf.Name("/JavaScript"), JS=pikepdf.String("x"))
        )
        noms = pdf.make_indirect(pikepdf.Dictionary())
        noms.JavaScript = pikepdf.Dictionary(
            Names=pikepdf.Array(
                [pikepdf.String("s"), pikepdf.Dictionary(S=pikepdf.Name("/JavaScript"), JS=pikepdf.String("y"))]
            )
        )
        noms.EmbeddedFiles = pikepdf.Dictionary(
            Names=pikepdf.Array(
                [pikepdf.String("f"), pikepdf.Dictionary(Type=pikepdf.Name("/Filespec"), F=pikepdf.String("evil.exe"))]
            )
        )
        root.Names = noms
        page = pdf.pages[0]
        lien_launch = pdf.make_indirect(
            pikepdf.Dictionary(
                Subtype=pikepdf.Name("/Link"), Rect=pikepdf.Array([0, 0, 10, 10]),
                A=pikepdf.Dictionary(S=pikepdf.Name("/Launch"), F=pikepdf.String("evil.exe")),
            )
        )
        annot_media = pdf.make_indirect(
            pikepdf.Dictionary(Subtype=pikepdf.Name("/Screen"), Rect=pikepdf.Array([0, 0, 10, 10]))
        )
        lien_uri = pdf.make_indirect(
            pikepdf.Dictionary(
                Subtype=pikepdf.Name("/Link"), Rect=pikepdf.Array([0, 0, 10, 10]),
                A=pikepdf.Dictionary(S=pikepdf.Name("/URI"), URI=pikepdf.String("https://exemple.test")),
            )
        )
        page.Annots = pikepdf.Array([lien_launch, annot_media, lien_uri])
        pdf.save(chemin)
    return chemin
