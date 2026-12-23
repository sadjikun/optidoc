"""Erreurs HTTP au format RFC 9457 (`application/problem+json`), à codes stables."""

from __future__ import annotations

import errno
import logging
import uuid

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.responses import JSONResponse

from ..commun.erreurs import CODE_PAR_STATUT, ERREURS

journal_erreur = logging.getLogger("optidoc.erreur")


class ErreurApi(HTTPException):
    """HTTPException portant un code stable du catalogue `ERREURS`."""

    def __init__(self, code: str, detail: str | None = None, headers: dict | None = None):
        statut, titre = ERREURS[code]
        super().__init__(statut, detail or titre, headers)
        self.code = code


def probleme(code: str, detail: str | None, requete_id: str | None,
              headers: dict | None = None, **extensions) -> JSONResponse:
    statut, titre = ERREURS[code]
    corps = {"type": f"urn:optidoc:erreur:{code}", "title": titre, "status": statut,
             "detail": detail or titre, "code": code, "requete_id": requete_id or ""}
    corps.update(extensions)
    return JSONResponse(corps, statut, headers=headers, media_type="application/problem+json")


def disque_plein(erreur: BaseException | None) -> bool:
    return isinstance(erreur, OSError) and erreur.errno in (errno.ENOSPC, errno.EDQUOT)


async def _erreur_http(request: Request, exc: StarletteHTTPException):
    if disque_plein(exc.__cause__):
        # Trop d'envois en même temps pour `/tmp` : le framework en fait un 400
        # « corps illisible », alors que le fichier n'y est pour rien.
        requete_id = request.scope.get("optidoc.requete_id")
        journal_erreur.error("requete=%s espace de réception saturé", requete_id)
        return probleme("CAPACITE_ATTEINTE", None, requete_id, {"Retry-After": "2"})
    code = getattr(exc, "code", None) or CODE_PAR_STATUT.get(exc.status_code, "ERREUR_INTERNE")
    if ERREURS[code][0] != exc.status_code:  # statut sans code dédié : garder le statut réel
        corps = probleme(code, str(exc.detail), request.scope.get("optidoc.requete_id"), exc.headers)
        corps.status_code = exc.status_code
        return corps
    return probleme(code, str(exc.detail), request.scope.get("optidoc.requete_id"), exc.headers)


async def _erreur_validation(request: Request, exc: RequestValidationError):
    erreurs = [{"champ": ".".join(str(x) for x in e.get("loc", ())), "message": e.get("msg", "")}
               for e in exc.errors()]
    return probleme("PARAMETRE_INVALIDE", "paramètres de requête invalides",
                     request.scope.get("optidoc.requete_id"), erreurs=erreurs)


async def _erreur_imprevue(request: Request, exc: Exception):
    # Hors des middlewares utilisateur : poser nous-mêmes les en-têtes de sûreté.
    requete_id = request.scope.get("optidoc.requete_id") or uuid.uuid4().hex
    journal_erreur.error("requete=%s exception non rattrapée : %r", requete_id, exc)
    return probleme("ERREUR_INTERNE", f"Échec du traitement (référence {requete_id}).",
                     requete_id, {"X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY",
                                  "X-Request-ID": requete_id})


def installer(app: FastAPI) -> None:
    app.add_exception_handler(StarletteHTTPException, _erreur_http)
    app.add_exception_handler(RequestValidationError, _erreur_validation)
    app.add_exception_handler(Exception, _erreur_imprevue)
