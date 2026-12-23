"""Routes antérieures à v1 : servies, mais dépréciées (voir `middleware._DEPRECIEES`)."""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, File, Query, Request, UploadFile
from fastapi.responses import FileResponse

from ... import __version__
from ...commun import contrat
from ...commun.formats import FORMATS_ACCEPTES
from ...commun.qpdf import QPDF
from ..reponses import ErreurApi
from ..traitement import nom_client, traiter_fichier
from .exploitation import version_outil

router = APIRouter()


@router.get("/sante", tags=["historique"], deprecated=True,
         summary="Déprécié : utiliser /health/ready et /v1/info")
def sante() -> dict:
    return {
        "statut": "ok",
        "version": __version__,
        "backend_images": "pikepdf",
        "qpdf": version_outil(QPDF),
    }


@router.post("/compresser", tags=["historique"], deprecated=True,
          summary="Déprécié : utiliser /v1/normaliser",
          response_class=FileResponse, responses=contrat.reponses_fichier())
async def compresser_pdf(
    request: Request,
    fichier: UploadFile = File(..., description="PDF à optimiser"),
    taille_cible_mo: float | None = Query(
        default=None,
        gt=0,
        description="Garde-fou optionnel (ex. 10 pour un mail) : n'autorise à "
        "réduire la qualité sous le plancher que si nécessaire pour passer sous "
        "cette taille. La compression maximale à qualité lisible est appliquée "
        "dans tous les cas.",
    ),
    pdfa: bool = Query(
        default=False,
        description="Sortie destinée à l'archivage SAE/GED : conformisation "
        "PDF/A-2b (ISO 19005-2) quand le document le permet — scans et images, "
        "sans police. Hors périmètre (polices, document signé), la sortie "
        "normale est livrée avec un avertissement motivé dans le rapport.",
    ),
    desarmer: bool = Query(
        default=False,
        description="Désarmement en sortie : retire le contenu actif du PDF "
        "(JavaScript, actions à l'ouverture, fichiers embarqués, annotations "
        "média, formulaire XFA). Le rapport (X-OptiDoc-Rapport) détaille ce qui "
        "a été neutralisé. Un document signé est rendu intact (le retrait "
        "invaliderait la signature), signalé dans le rapport.",
    ),
):
    if not nom_client(fichier.filename).lower().endswith(".pdf"):
        raise ErreurApi("FORMAT_NON_PRIS_EN_CHARGE", "Seuls les PDF sont acceptés par cette route.")
    return await traiter_fichier(
        request, fichier, ".pdf", "compresser", pdfa=pdfa, taille_cible=taille_cible_mo, desarmer=desarmer
    )


@router.post("/convertir", tags=["historique"], deprecated=True,
          summary="Déprécié : utiliser /v1/normaliser (conversion fidèle sans compression)",
          response_class=FileResponse, responses=contrat.reponses_fichier())
async def convertir_image(
    request: Request,
    fichier: UploadFile = File(..., description="Image (JPG, PNG, HEIC) à convertir en PDF"),
    pdfa: bool = Query(
        default=False,
        description="Produire un PDF/A-1b (ISO 19005-1) pour l'archivage "
        "SAE/GED : OutputIntent sRGB + marqueur XMP, conformité validée "
        "veraPDF. Une image portant un profil ICC est normalisée sRGB "
        "(signalé dans le rapport).",
    ),
    desarmer: bool = Query(
        default=False,
        description="Cohérence avec /compresser : le PDF est reconstruit depuis "
        "l'image (aucun contenu actif possible par construction). Le drapeau "
        "confirme la vérification dans le rapport ; il n'y a normalement rien à "
        "retirer.",
    ),
):
    """Image → PDF une page A4. Conversion FIDÈLE : JPEG/PNG enveloppés sans
    ré-encodage ; HEIC transcodé en JPEG q85 (le PDF ne connaît pas HEVC).
    Option pdfa=true pour une sortie d'archivage PDF/A-1b.
    La compression reste un geste séparé (/compresser)."""
    extension = Path(nom_client(fichier.filename)).suffix.lower()
    if extension not in FORMATS_ACCEPTES:
        raise ErreurApi(
            "FORMAT_NON_PRIS_EN_CHARGE",
            f"Formats acceptés : {', '.join(sorted(FORMATS_ACCEPTES))}.",
        )
    return await traiter_fichier(request, fichier, extension, "convertir", pdfa=pdfa, desarmer=desarmer)
