"""Contrat d'intégration v1, stable (figé dans `integration/openapi.json`)."""

from __future__ import annotations

import os
from pathlib import Path

from fastapi import APIRouter, File, Query, Request, UploadFile
from fastapi.responses import FileResponse

from ... import __version__
from ...commun import contrat, limites
from ...commun.formats import FORMATS_ACCEPTES
from ..reponses import ErreurApi
from ..traitement import nom_client, traiter_fichier

router = APIRouter()


@router.post(
    "/v1/normaliser", tags=["intégration"], summary="Normaliser une pièce en PDF",
    response_class=FileResponse, responses=contrat.reponses_fichier(),
)
async def normaliser(
    request: Request,
    fichier: UploadFile = File(..., description="PDF ou image (JPG, PNG, HEIC/HEIF)."),
    profil: contrat.Profil = Query(
        default="kyc",
        description="; ".join(f"`{nom}` : {texte}" for nom, texte in contrat.PROFILS.items()),
    ),
):
    """Une pièce (PDF ou image) → un PDF optimisé, désarmé et/ou PDF/A selon le
    profil. La réponse est le PDF ; le rapport (`RapportV1`) est dans l'en-tête
    `X-OptiDoc-Rapport`. Brancher l'intégration sur `decision` :
    `PROCESSED` = intégrable tel quel, `REVIEW_REQUIRED` = à faire revoir
    par un humain (raisons dans `motifs`, codes stables)."""
    extension = Path(nom_client(fichier.filename)).suffix.lower()
    if extension not in FORMATS_ACCEPTES | {".pdf"}:
        raise ErreurApi(
            "FORMAT_NON_PRIS_EN_CHARGE",
            f"extension {extension or 'absente'} : formats acceptés "
            f"{', '.join(sorted(FORMATS_ACCEPTES | {'.pdf'}))}",
        )
    # Une image est convertie PUIS optimisée : la passerelle promet un PDF
    # optimisé quelle que soit l'entrée (/convertir reste le geste fidèle seul).
    return await traiter_fichier(
        request, fichier, extension,
        "compresser" if extension == ".pdf" else "normaliser_image",
        desarmer=profil in ("kyc", "archivage"), pdfa=profil == "archivage",
        taille_cible=10 if profil == "messagerie" else None,
        profil=profil,
    )


@router.get("/v1/info", tags=["intégration"], summary="Capacités et limites du service",
         response_model=contrat.Info)
def info() -> dict:
    """Ce qu'un client doit savoir avant d'envoyer : profils, formats, plafonds."""
    return {
        "version": __version__,
        "schema_rapport": contrat.VERSION_SCHEMA_RAPPORT,
        "profils": contrat.PROFILS,
        "formats": sorted(FORMATS_ACCEPTES | {".pdf"}),
        "limites": {
            "taille_max_octets": limites.TAILLE_MAX_OCTETS,
            "pages_max": limites.MAX_PAGES,
            "pixels_max": limites.LIMITE_PIXELS,
            "delai_max_s": limites.DELAI_WORKER_S,
        },
        "authentification": bool(os.environ.get("OPTIDOC_API_KEY")),
    }
