"""La décision rendue à l'intégrateur : intégrable, ou à faire revoir par un humain."""

from __future__ import annotations

from ..commun.erreurs import MOTIFS
from .coherence import contradictions


def _motif(code: str, libelle: str | None = None) -> dict:
    return {"code": code, "libelle": libelle or MOTIFS[code]}


def motifs_revue(rapport: dict, pdfa: bool, desarmer: bool, taille_cible) -> list[dict]:
    """Pourquoi un humain doit regarder la pièce — vide = traitement automatique.

    On exige les réussites, on ne cherche pas les échecs connus : un
    contrôle absent, ou au résultat inconnu, envoie en revue, comme un rapport qui
    se contredit. Vérifié sur tous les cas modélisés par `tests/api/test_invariants.py`."""
    motifs = []
    controles = rapport.get("controles") or {}
    if controles.get("pagination") != "PASSED":
        motifs.append(_motif("CONTROLE_NON_EFFECTUE",
                             "contrôle obligatoire non effectué : pagination"))
    if pdfa:
        if controles.get("pdfa") == "DECLARED":
            # Choix assumé : marqueur posé, mais conformité non validée par un
            # juge (veraPDF) fichier par fichier.
            motifs.append(_motif("PDFA_NON_CERTIFIE"))
        else:
            motifs.append(_motif("PDFA_NON_APPLIQUE"))
    if desarmer and controles.get("contenu_cible") != "PASSED":
        desarmement = rapport.get("desarmement") or {}
        if desarmement.get("verdict") == "SKIPPED_SIGNED":
            motifs.append(_motif("DOCUMENT_SIGNE_NON_DESARME"))
            restant = desarmement.get("restant")
            if restant is None:
                restant = ["contenu non inspecté"]
            if restant:
                motifs.append(_motif("CONTENU_ACTIF_CONSERVE",
                                     "document signé contenant du contenu actif, non retiré : "
                                     + ", ".join(restant)))
        else:
            motifs.append(_motif("DESARMEMENT_NON_VERIFIE"))
    rendu = controles.get("rendu")
    if rendu == "DIFFERENT":
        motifs.append(_motif("RENDU_DIFFERENT"))
    elif rendu == "PARTIAL":
        # Une pièce venue de l'extérieur doit être comparée en entier. Sans
        # désarmement (document de confiance), un échantillon suffit.
        if desarmer:
            motifs.append(_motif("RENDU_PARTIEL"))
    elif rendu not in ("IDENTICAL", "PASSED"):
        motifs.append(_motif("RENDU_NON_VERIFIE"))
    contenu = controles.get("contenu")
    if contenu == "DIFFERENT":
        motifs.append(_motif("CONTENU_DIFFERENT"))
    elif contenu not in ("IDENTICAL", "PASSED"):
        motifs.append(_motif("CONTENU_NON_VERIFIE"))
    if taille_cible and not rapport.get("taille_apres", float("inf")) <= taille_cible * 1_000_000:
        motifs.append(_motif("TAILLE_AU_DELA_CIBLE",
                             f"taille au-delà de la cible de {taille_cible:g} Mo"))
    if controles.get("structure") not in (None, "REPAIRED"):
        motifs.append(_motif("STRUCTURE_ABIMEE_SIGNE"))
    if conflits := contradictions(rapport):
        motifs.append(_motif("RAPPORT_INCOHERENT",
                             "rapport contradictoire : " + ", ".join(conflits)))
    return motifs
