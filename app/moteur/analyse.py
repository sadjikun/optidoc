"""Inspection d'un PDF avant d'agir : pages, résolution effective, signature."""

from __future__ import annotations

import statistics
from pathlib import Path

import pikepdf
from pypdf import PdfReader

from ..commun import limites
from ..commun.erreurs import Refus
from . import signature


def _dpi_image(largeur_px: int, hauteur_px: int, boite_l_pouces: float, boite_h_pouces: float) -> float:
    """Résolution effective d'une image posée sur une page.

    La page peut être tournée : on essaie les deux appariements largeur/hauteur
    et on garde le plus cohérent (celui où dpi horizontal ≈ dpi vertical).
    """
    normal = (largeur_px / boite_l_pouces, hauteur_px / boite_h_pouces)
    tourne = (largeur_px / boite_h_pouces, hauteur_px / boite_l_pouces)
    dx, dy = min(normal, tourne, key=lambda p: abs(p[0] - p[1]))
    return (dx + dy) / 2


def analyser(chemin: Path, *, placements=None) -> tuple[int, int | None, list[str], bool]:
    """Inspecte le PDF : (pages, dpi effectif médian, avertissements, signé ?).

    Le dpi retenu par page est celui de l'image dominante À SON PLACEMENT RÉEL
    (parcours des flux de contenu par le backend pikepdf : matrice de
    transformation suivie, Form XObjects inclus).
    L'heuristique pypdf (plus grande image rapportée à la page
    entière, Forms invisibles) ne sert plus que de repli.
    """
    try:
        lecteur = PdfReader(chemin)
        if lecteur.is_encrypted:
            raise Refus("PDF chiffré ou protégé par mot de passe : traitement refusé", "PDF_CHIFFRE")
        nombre_pages = len(lecteur.pages)
    except ValueError:
        raise
    except Exception as erreur:
        raise Refus(f"fichier illisible en tant que PDF : {erreur}", "DOCUMENT_ILLISIBLE") from erreur

    if nombre_pages > limites.MAX_PAGES:
        # Plafond de pages : borne les boucles par page (empreinte, vérification)
        # contre une pagination pathologique — refus motivé plutôt que DoS.
        raise Refus(
            f"PDF à {nombre_pages} pages : au-delà du plafond de traitement "
            f"({limites.MAX_PAGES} pages)", "PLAFOND_PAGES"
        )

    avertissements: list[str] = []
    try:
        from . import images

        dpi, pages_sans_image = images.estimer_dpi(chemin, placements)
    except Exception:
        dpi, pages_sans_image = _estimer_dpi_pypdf(lecteur)

    if pages_sans_image:
        avertissements.append(
            f"{pages_sans_image} page(s) sans image (texte/vectoriel) : "
            "non concernées par le sous-échantillonnage"
        )

    try:
        with pikepdf.open(chemin) as pdf:
            etat_signature = signature.etat(pdf, chemin)
    except pikepdf.PdfError:  # la suite du traitement dira pourquoi
        etat_signature = "absente"
    if etat_signature == "inexploitable":
        avertissements.append(
            "champ de signature rempli, mais sans signature exploitable : "
            "document traité comme non signé"
        )
    return nombre_pages, dpi, avertissements, etat_signature == "signe"


def _estimer_dpi_pypdf(lecteur: PdfReader) -> tuple[int | None, int]:
    """Repli : heuristique pleine page sur les ressources directes des pages."""
    dpi_pages: list[float] = []
    pages_sans_image = 0

    for page in lecteur.pages:
        try:
            boite = page.mediabox
            l_pouces = float(boite.width) / 72
            h_pouces = float(boite.height) / 72
            if l_pouces <= 0 or h_pouces <= 0:
                continue

            ressources = page.get("/Resources")
            if ressources is not None:
                ressources = ressources.get_object()
            xobjets = (ressources or {}).get("/XObject")
            if xobjets is not None:
                xobjets = xobjets.get_object()

            images = []
            for ref in (xobjets or {}).values():
                objet = ref.get_object()
                if objet.get("/Subtype") == "/Image":
                    images.append((int(objet["/Width"]), int(objet["/Height"])))
        except Exception:
            continue  # page malformée : ne pas condamner tout le document

        if not images:
            pages_sans_image += 1
            continue

        largeur, hauteur = max(images, key=lambda i: i[0] * i[1])
        dpi_pages.append(_dpi_image(largeur, hauteur, l_pouces, h_pouces))

    dpi = round(statistics.median(dpi_pages)) if dpi_pages else None
    return dpi, pages_sans_image
