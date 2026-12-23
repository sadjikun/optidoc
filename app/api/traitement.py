"""Déroulé d'une pièce : dépôt borné, worker, rapport, audit, réponse.

Le journal d'audit ne contient que des métadonnées : ni contenu, ni nom de fichier."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import time
from contextlib import asynccontextmanager
from pathlib import Path

from anyio import fail_after, to_thread
from fastapi import HTTPException, Request, UploadFile
from fastapi.responses import FileResponse

from ..commun import contrat, limites, spool
from . import antivirus, entete, metriques, transport
from .decision import motifs_revue
from .middleware import attribuer_id
from .reponses import ErreurApi, disque_plein

journal_audit = logging.getLogger("optidoc.audit")
journal_erreur = logging.getLogger("optidoc.erreur")

#: Borne le nombre de workers de parsing simultanés (le modèle sous-processus
#: rend le décodage réellement parallèle) — évite N décodages lourds concurrents.
_SEMAPHORE = asyncio.Semaphore(limites.CONCURRENCE_MAX)


@asynccontextmanager
async def _place_de_traitement():
    """Attend un traitement libre, un temps borné et parmi un nombre borné de pièces."""
    def refuser():
        raise ErreurApi("CAPACITE_ATTEINTE", "trop de pièces en attente, réessayer",
                        {"Retry-After": "5"})

    if _SEMAPHORE.locked() and metriques.compteurs["attente"] >= limites.ATTENTE_MAX_PIECES:
        refuser()
    with metriques.suivre("attente"):
        try:
            with fail_after(limites.ATTENTE_MAX_S):
                await _SEMAPHORE.acquire()
        except TimeoutError:
            refuser()
    try:
        yield
    finally:
        _SEMAPHORE.release()


def _sha256(chemin: Path) -> str:
    empreinte = hashlib.sha256()
    with open(chemin, "rb") as flux:
        for bloc in iter(lambda: flux.read(1 << 20), b""):
            empreinte.update(bloc)
    return empreinte.hexdigest()


def nom_client(nom: str | None) -> str:
    """Nom de fichier tel que l'appelant l'a envoyé, sans chemin ni caractère de
    contrôle, borné — renvoyé à l'appelant seulement (jamais journalisé : un nom
    de pièce KYC porte souvent le nom du client)."""
    nom = re.split(r"[\\/]", nom or "")[-1]
    nom = "".join(c for c in nom if c.isprintable())
    return entete.borner_nom(nom) or "document"


async def traiter_fichier(
    request: Request, fichier: UploadFile, extension: str, operation: str, *,
    pdfa: bool = False, taille_cible=None, desarmer: bool = False, profil=None,
) -> FileResponse:
    """Cycle de vie commun à tous les gestes : dépôt borné → parsing dans le
    worker confiné → purge de l'original → réponse fichier + rapport → purge."""
    requete_id = request.scope.get("optidoc.requete_id") or attribuer_id(None)
    request.scope["optidoc.job"] = job = spool.creer(transport.RACINE_SPOOL)
    dossier, _ = job
    entree = dossier / f"entree{extension}"
    sortie = dossier / "sortie.pdf"
    try:
        # Lecture bornée en flux : refuse un upload démesuré sans le charger en
        # mémoire ni le parser (413).
        await limites.ecrire_sous_plafond(fichier, entree)
        empreinte_entree = await to_thread.run_sync(_sha256, entree)
        # Parsing natif isolé : conteneur worker sans réseau via UDS (production) ou
        # sous-processus local (dev/test) — dans les deux cas en groupe de
        # processus, tué net au délai, qpdf compris.
        attente = time.monotonic()
        async with _place_de_traitement():
            if antivirus.actif():
                try:
                    await to_thread.run_sync(antivirus.scanner, entree)
                except antivirus.VirusDetecte:
                    raise ErreurApi("ANTIVIRUS_REFUS")
                except antivirus.AntivirusIndisponible:
                    raise ErreurApi("ANTIVIRUS_INDISPONIBLE")
            lancement = time.monotonic()
            verdict = await to_thread.run_sync(
                transport.executer, operation, entree, sortie, pdfa, taille_cible, desarmer
            )
        entree.unlink(missing_ok=True)  # purge de l'original dès le traitement terminé
        rapport = transport.verdict_vers_http(verdict, requete_id)  # rend le rapport ou lève l'erreur
        empreinte_sortie = await to_thread.run_sync(_sha256, sortie)
    except limites.LimiteDepassee as erreur:  # plafond franchi à la lecture de l'upload
        raise ErreurApi("LIMITE_DEPASSEE", str(erreur))
    except HTTPException:
        raise
    except Exception as erreur:  # imprévu côté dispatch (jamais l'exception au client)
        journal_erreur.error("requete=%s dispatch en échec : %s", requete_id, erreur)
        if disque_plein(erreur):
            raise ErreurApi("CAPACITE_ATTEINTE", headers={"Retry-After": "2"})
        raise ErreurApi("ERREUR_INTERNE", f"Échec du traitement (référence {requete_id}).")

    if rapport.get("document_signe") and empreinte_entree != empreinte_sortie:
        journal_erreur.error("requete=%s document signé modifié : non livré", requete_id)
        raise ErreurApi("CONTROLE_SORTIE_ECHOUE", "document signé modifié par le traitement")

    rapport = {
        "schema_version": contrat.VERSION_SCHEMA_RAPPORT,
        "requete_id": requete_id,
        **rapport,
        "fichier": nom_client(fichier.filename),  # pas le nom interne du spool
        "empreintes": {"entree_sha256": empreinte_entree, "sortie_sha256": empreinte_sortie},
        "identique_original": empreinte_entree == empreinte_sortie,
    }
    rapport.setdefault("timings_ms", {}).update(
        attente=round((lancement - attente) * 1000, 2),
        dispatch=round((time.monotonic() - lancement) * 1000, 2),
    )
    if profil:
        rapport["profil"] = profil
        rapport["motifs"] = motifs = motifs_revue(rapport, pdfa, desarmer, taille_cible)
        rapport["decision"] = "REVIEW_REQUIRED" if motifs else "PROCESSED"

    # Audit : métadonnées seulement. Ni contenu ni nom de fichier (PII) ; la
    # pièce est identifiable par son empreinte et la requête par son id.
    journal_audit.info(
        "requete=%s entree_sha256=%s sortie_sha256=%s pages=%s avant=%s apres=%s "
        "gain=%s%% duree=%ss decision=%s action=%s",
        requete_id, empreinte_entree, empreinte_sortie, rapport["pages"],
        rapport["taille_avant"], rapport["taille_apres"], rapport["gain_pct"],
        rapport["duree_s"], rapport.get("decision", "-"), rapport["action"],
    )

    # Traçabilité du désarmement : on journalise ce
    # qui a été neutralisé — métadonnées uniquement, jamais le contenu.
    desarmement = rapport.get("desarmement")
    if desarmement is not None:
        if not desarmement.get("applique"):
            journal_audit.info(
                "requete=%s desarmement=ignore motif=%s restant=%s", requete_id,
                desarmement.get("motif"), "; ".join(desarmement.get("restant") or []) or "aucun",
            )
        else:
            retire = desarmement.get("retire") or []
            journal_audit.info(
                "requete=%s desarmement=%s",
                requete_id, "; ".join(retire) if retire else "aucun contenu actif",
            )

    nom_sortie = f"{Path(rapport['fichier']).stem}_optidoc.pdf"
    return FileResponse(
        sortie,
        media_type="application/pdf",
        filename=nom_sortie,
        headers={"X-OptiDoc-Rapport": entete.encoder(rapport)},
    )
