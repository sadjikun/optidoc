"""API REST stateless d'OptiDoc.

Contrat d'intégration : POST /v1/normaliser (une pièce → un PDF + rapport),
GET /v1/info, sondes /health/*. Contrat figé dans `integration/openapi.json`
(app/commun/contrat.py, codes stables dans app/commun/erreurs.py). Les routes historiques
/compresser, /convertir et /sante restent servies mais sont dépréciées.
Fichier entrant → transformation → purge immédiate ; le journal d'audit ne
contient que des métadonnées (jamais le contenu, ni le nom du fichier).
"""

from __future__ import annotations

import logging
import os
import shutil
import tempfile
from contextlib import asynccontextmanager

from anyio import move_on_after, sleep
from fastapi import FastAPI
from fastapi.openapi.utils import get_openapi

from .. import __version__
from ..commun import contrat, limites, spool
from . import metriques, reponses, transport
from .middleware import EntetesSurete, PlafondEnvoi, verifier_reglages
from .routes import exploitation, historique, v1

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
journal_erreur = logging.getLogger("optidoc.erreur")


@asynccontextmanager
async def _vie(app):
    verifier_reglages()
    spool.recuperer(transport.RACINE_SPOOL)
    if shutil.disk_usage(tempfile.gettempdir()).total < limites.RECEPTION_MAX_OCTETS:
        journal_erreur.warning(
            "dossier temporaire plus petit que OPTIDOC_RECEPTION_MAX_MO : il sera plein "
            "avant que le budget de réception ne joue")
    if (os.environ.get("WEB_CONCURRENCY") or "1") != "1":
        journal_erreur.warning(
            "WEB_CONCURRENCY > 1 : OPTIDOC_RECEPTION_MAX_MO et OPTIDOC_CONCURRENCE_MAX "
            "valent pour CHAQUE processus, pas pour l'ensemble")
    if not os.environ.get("OPTIDOC_API_KEY"):
        # Pas d'échec silencieux : sans clé, l'API est ouverte à quiconque
        # atteint le port (acceptable seulement en écoute locale / UI de démo).
        journal_erreur.warning(
            "OPTIDOC_API_KEY vide : API SANS authentification — réservé à une "
            "écoute locale (OPTIDOC_BIND=127.0.0.1)"
        )
    if not transport._SOCKET:
        # `docker run` de l'image seule : pratique en développement, mais les
        # fichiers sont ouverts dans le conteneur qui a le réseau.
        journal_erreur.warning(
            "OPTIDOC_WORKER_SOCKET vide : fichiers traités SANS conteneur isolé — "
            "réservé au développement ; en production, utiliser docker-compose.yml"
        )
    yield
    # Arrêt : le serveur vient d'annuler les requêtes restantes et va se tuer.
    # Leur laisser le temps d'effacer leurs fichiers.
    with move_on_after(2):
        while metriques.compteurs["active"]:
            await sleep(0.02)


app = FastAPI(
    lifespan=_vie,
    # Les pages de FastAPI chargent leurs scripts depuis un CDN : refusé par notre
    # CSP, et injoignable sans internet. `/docs` est servie par nos soins
    # (routes/exploitation.py), à partir de fichiers embarqués.
    docs_url=None, redoc_url=None,
    title="OptiDoc",
    version=__version__,
    summary="Préparer un justificatif et savoir s’il peut être classé ou doit être examiné.",
    description=(
        "Pour une pièce externe, choisissez **kyc**. Lisez **decision** avant de classer le PDF : **REVIEW_REQUIRED** demande un examen humain, même après un succès HTTP. Le service supprime les fichiers temporaires et journalise des informations techniques.\n\n"
        "**Intégration** : `POST /v1/normaliser` (multipart, champ `fichier`, "
        "paramètre `profil`). La réponse est le PDF ; le rapport JSON est dans "
        "l'en-tête `X-OptiDoc-Rapport` (schéma `RapportV1`). Les erreurs sont au "
        "format RFC 9457 (`application/problem+json`) avec un `code` stable.\n\n"
        "**Corrélation** : envoyez `X-Request-ID` (1-128 caractères `A-Za-z0-9._:-`) ; "
        "il est renvoyé dans la réponse, le rapport et le journal d'audit. Sinon "
        "OptiDoc en génère un.\n\n"
        "**Authentification** : si le serveur définit `OPTIDOC_API_KEY`, chaque "
        "appel doit porter l'en-tête `X-API-Key`, sauf les sondes `/health/*` et les pages web."
    ),
    openapi_tags=[
        {"name": "intégration", "description": "Contrat v1, stable."},
        {"name": "exploitation", "description": "Sondes pour l'orchestrateur."},
        {"name": "historique", "description": "Routes antérieures à v1, dépréciées."},
    ],
)

app.add_middleware(PlafondEnvoi)
app.add_middleware(EntetesSurete)  # le dernier ajouté enveloppe les autres
reponses.installer(app)
for routes in (v1, exploitation, historique):
    app.include_router(routes.router)


def _openapi():
    if app.openapi_schema:
        return app.openapi_schema
    schema = get_openapi(title=app.title, version=app.version, summary=app.summary,
                         description=app.description, routes=app.routes, tags=app.openapi_tags)
    composants = schema.setdefault("components", {})
    composants.setdefault("schemas", {}).update(contrat.composants())
    composants["securitySchemes"] = {"ApiKey": {
        "type": "apiKey", "in": "header", "name": "X-API-Key",
        "description": "Exigée seulement si le serveur définit OPTIDOC_API_KEY."}}
    # Clé optionnelle (selon la configuration du serveur), jamais sur les sondes.
    for chemin, operations in schema["paths"].items():
        for operation in operations.values():
            operation["security"] = [] if chemin.startswith("/health/") else [{}, {"ApiKey": []}]
    app.openapi_schema = schema
    return schema


app.openapi = _openapi
