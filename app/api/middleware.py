"""Ce qui entoure CHAQUE requête : identifiant, clé, en-têtes de sûreté, mesure, purge."""

from __future__ import annotations

import hmac
import logging
import os
import re
import time
import uuid
from urllib.parse import urlsplit

from anyio import fail_after, move_on_after
from starlette.datastructures import Headers, MutableHeaders

from ..commun import limites, spool
from . import metriques
from .reponses import ErreurApi, probleme

journal_erreur = logging.getLogger("optidoc.erreur")

#: CSP de l'UI servie. `'unsafe-inline'` reste nécessaire (index.html embarque
#: un <style> et un <script> inline) : la protection tient donc surtout à
#: `default-src 'self'` (aucune ressource/exfiltration externe), `object-src
#: 'none'`, `base-uri 'none'` et l'anti-framing. Durcir en nonces = chantier
#: séparé (il faut injecter le nonce à la volée dans le fichier statique).
_CSP_UI = (
    "default-src 'self'; "
    "script-src 'self' 'unsafe-inline'; "
    "style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob:; "
    "connect-src 'self'; "
    "object-src 'none'; base-uri 'none'; frame-ancestors 'none'"
)


#: Routes antérieures au contrat v1 -> route qui les remplace. Servies, mais
#: signalées dépréciées sur chaque réponse.
_DEPRECIEES = {"/compresser": "/v1/normaliser", "/convertir": "/v1/normaliser",
               "/sante": "/health/ready"}


_DEPRECATION = "@1797206400"

_ID_VALIDE = re.compile(r"[A-Za-z0-9._:-]{1,128}")


#: Servis sans clé : les sondes (orchestrateur) et les pages statiques, qui ne
#: contiennent aucune donnée. Ces pages demandent la clé à l'utilisateur et
#: l'envoient sur chaque appel d'API ; `/openapi.json` reste protégé.
_SANS_CLE = frozenset({
    "/", "/health/live", "/health/ready",
    "/docs", "/docs/swagger-ui-bundle.js", "/docs/swagger-ui.css",
})


def attribuer_id(fourni: str | None) -> str:
    """Reprend l'identifiant de l'appelant s'il est sûr à journaliser et à
    renvoyer en en-tête ; sinon en génère un (jamais de refus pour ça)."""
    if fourni and _ID_VALIDE.fullmatch(fourni):
        return fourni
    return uuid.uuid4().hex


def _autre_site(entetes: Headers) -> bool:
    """Envoi déclenché dans un navigateur par la page d'un AUTRE site.

    Un navigateur annonce toujours l'origine d'un envoi inter-sites, et la page
    ne peut pas la falsifier. Un client serveur (curl, Java…) n'en envoie pas."""
    origine = entetes.get("origin")
    if origine is None or entetes.get("sec-fetch-site") == "same-origin":
        return False  # « same-origin » : jugé par le navigateur, juste derrière un proxy
    hote = urlsplit(origine).netloc.lower()
    return not hote or hote not in (entetes.get("host", "").lower(),
                                    entetes.get("x-forwarded-host", "").lower())


#: Silence toléré au milieu d'un envoi ou d'une réponse : au-delà, l'appelant
#: garderait sa place pour rien.
_DELAI_SILENCE_S = 60


class LectureAbandonnee(Exception):
    """L'appelant ne lit plus la réponse, ou trop lentement."""


class EntetesSurete:
    """Middleware ASGI pur : pose les en-têtes de sûreté sur CHAQUE réponse.
    Le finally couvre aussi les transferts interrompus, y compris par nous : une
    réponse que personne ne lit garderait la pièce sur le disque sans fin.

    - `X-Content-Type-Options: nosniff` : coupe le MIME-sniffing — un PDF/image
      polyglotte servi par l'API ne sera pas ré-interprété en HTML/JS ;
    - `X-Frame-Options: DENY` : anti-clickjacking de l'UI ;
    - CSP restrictive sur les seules réponses HTML.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        entetes_requete = Headers(scope=scope)
        scope["optidoc.requete_id"] = requete_id = attribuer_id(entetes_requete.get("x-request-id"))

        secret = os.environ.get("OPTIDOC_API_KEY", "")
        if secret and scope["path"] not in _SANS_CLE:
            fournie = entetes_requete.get("x-api-key", "")
            if not hmac.compare_digest(fournie.encode(), secret.encode()):
                await probleme("AUTHENTIFICATION_REQUISE", None, requete_id, {
                    "X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY",
                    "X-Request-ID": requete_id, "WWW-Authenticate": "ApiKey",
                })(scope, receive, send)
                return

        if not secret and scope["method"] == "POST" and _autre_site(entetes_requete):
            # Avec une clé, l'autre site ne peut pas la fournir : rien à ajouter.
            await probleme("ORIGINE_REFUSEE", None, requete_id, {
                "X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY",
                "X-Request-ID": requete_id,
            })(scope, receive, send)
            return

        mesurer = scope["method"] == "POST" and scope["path"] in {
            "/compresser", "/convertir", "/v1/normaliser"
        }
        debut = time.monotonic()
        statut = "interrupted"
        fin_reponse = None
        abandon = False
        if mesurer:
            with metriques.verrou:
                metriques.compteurs["active"] += 1

        async def _envoyer(message):
            nonlocal statut, fin_reponse, abandon
            if message["type"] == "http.response.start":
                statut = str(message["status"] // 100) + "xx"
                entetes = MutableHeaders(raw=message["headers"])
                entetes["X-Content-Type-Options"] = "nosniff"
                entetes["X-Frame-Options"] = "DENY"
                entetes["X-Request-ID"] = requete_id
                successeur = _DEPRECIEES.get(scope["path"])
                if successeur:  # RFC 9745 (Deprecation) + RFC 8288 (Link)
                    entetes["Deprecation"] = _DEPRECATION
                    entetes["Link"] = f'<{successeur}>; rel="successor-version"'
                if entetes.get("content-type", "").startswith("text/html"):
                    entetes["Content-Security-Policy"] = _CSP_UI
            fin_reponse = fin_reponse or time.monotonic() + limites.TRANSFERT_MAX_S
            try:
                with fail_after(min(_DELAI_SILENCE_S, max(0, fin_reponse - time.monotonic()))):
                    await send(message)
            except TimeoutError:
                abandon = True
                raise LectureAbandonnee from None

        try:
            await self.app(scope, receive, _envoyer)
        except BaseException as erreur:
            statut = "interrupted"
            # Le serveur ferme la connexion d'une réponse laissée incomplète.
            if not (abandon and isinstance(erreur, Exception)):
                raise
            journal_erreur.warning("requete=%s réponse abandonnée : lue trop lentement", requete_id)
        finally:
            if mesurer:
                with metriques.verrou:
                    metriques.compteurs["active"] -= 1
                    metriques.compteurs[statut] += 1
                    metriques.compteurs["seconds"] += time.monotonic() - debut
            job = scope.pop("optidoc.job", None)
            if job:
                spool.purger(*job)


#: Ce que le multipart ajoute autour du fichier (séparateurs, en-têtes de partie).
_MARGE_ENVOI = 100_000

#: Temps laissé à l'appelant pour finir son envoi après un refus.
_DELAI_VIDANGE_S = 30


def verifier_reglages() -> None:
    """Refuse de démarrer si aucun fichier de la taille permise ne tiendrait."""
    if limites.RECEPTION_MAX_OCTETS < limites.TAILLE_MAX_OCTETS + _MARGE_ENVOI:
        raise RuntimeError(
            f"OPTIDOC_RECEPTION_MAX_MO={limites.RECEPTION_MAX_OCTETS // 1_000_000} doit dépasser "
            f"OPTIDOC_TAILLE_MAX_MO={limites.TAILLE_MAX_OCTETS // 1_000_000} : un fichier de la "
            "taille permise serait toujours refusé")


class PlafondEnvoi:
    """Refuse un envoi trop gros PENDANT sa réception (413).

    Le framework écrit tout le multipart dans `/tmp` avant d'appeler la route :
    sans cette borne, un envoi de 600 Mo y était écrit en entier, puis refusé.
    La taille annoncée est vérifiée d'abord, puis les octets réellement reçus
    (l'annonce peut manquer). Le contrôle exact sur le fichier seul reste celui
    de `limites.ecrire_sous_plafond`.

    Après le refus, la suite de l'envoi est lue et jetée, un temps borné : si on
    fermait tout de suite, beaucoup de clients HTTP verraient une connexion
    coupée au lieu de l'erreur.

    Borne aussi l'ENSEMBLE des envois présents (reçus, en attente ou en cours de
    traitement) : au-delà du budget, 503 avant de remplir `/tmp`, qui est en
    mémoire. Seuls les octets reçus comptent, pas la taille annoncée : sinon
    quelques connexions muettes annonçant de gros fichiers fermeraient le
    service. Un envoi admis peut donc encore être refusé en route."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        entetes = Headers(scope=scope)
        annonce = entetes.get("content-length", "")
        annonce = int(annonce) if annonce.isdecimal() else 0
        plafond = limites.TAILLE_MAX_OCTETS + _MARGE_ENVOI
        budget = limites.RECEPTION_MAX_OCTETS  # contient au moins un envoi : `verifier_reglages`
        recu, refuse, complet = 0, False, False
        fin_envoi = time.monotonic() + limites.TRANSFERT_MAX_S

        def refuser(code="LIMITE_DEPASSEE", detail=None, headers=None):
            nonlocal refuse
            refuse = True
            raise ErreurApi(code, detail or "fichier trop volumineux — plafond "
                            f"{limites.TAILLE_MAX_OCTETS // 1_000_000} Mo dépassé", headers)

        def verifier_place(octets):
            if metriques.compteurs["reception"] + octets > budget:
                refuser("CAPACITE_ATTEINTE", "trop d'envois en même temps, réessayer",
                        {"Retry-After": "5"})

        async def recevoir():
            nonlocal recu, complet
            if complet:  # corps reçu : on n'attend plus que la déconnexion
                return await receive()
            if annonce > plafond:
                refuser()
            if not recu:
                verifier_place(annonce)
            try:
                with fail_after(min(_DELAI_SILENCE_S, max(0, fin_envoi - time.monotonic()))):
                    message = await receive()
            except TimeoutError:
                refuser("ENVOI_INTERROMPU", f"envoi abandonné : rien reçu depuis {_DELAI_SILENCE_S} s, "
                        f"ou plus de {limites.TRANSFERT_MAX_S} s au total", {"Connection": "close"})
            octets = len(message.get("body", b""))
            if recu + octets > plafond:
                refuser()
            verifier_place(octets)
            recu += octets
            with metriques.verrou:
                metriques.compteurs["reception"] += octets
            complet = message["type"] != "http.request" or not message.get("more_body")
            return message

        async def vider():
            # `Expect: 100-continue` : l'appelant attend notre accord, qui ne
            # viendra pas. Il n'enverra rien.
            if not recu and "expect" in entetes:
                return
            with move_on_after(_DELAI_VIDANGE_S):
                while True:
                    message = await receive()
                    if message["type"] != "http.request" or not message.get("more_body"):
                        return

        async def envoyer(message):
            if not refuse or message["type"] != "http.response.body" or message.get("more_body"):
                await send(message)
                return
            await send({**message, "more_body": True})  # la réponse part avant la vidange

        try:
            await self.app(scope, recevoir, envoyer)
        finally:  # le fichier de `/tmp` disparaît avec la requête
            with metriques.verrou:
                metriques.compteurs["reception"] -= recu
        if refuse:
            # Place déjà rendue : sinon, le temps de vider, un envoi refusé
            # ferait refuser tous les autres.
            await vider()
            await send({"type": "http.response.body", "body": b""})
